"""Runs the nodes of a graph (see graph.py): what is up to date, what has to run and in which order, one process per node and several at once.

Every node has a folder interim/<id>/ with its results and node.json, the record of what they were made from. Stopping is safe at any moment: a
node that didn't finish counts as not up to date, and its files are not taken for ones edited by hand."""
import argparse
import hashlib
import json
import multiprocessing
import multiprocessing.connection
import os
import signal
import sys
import threading
import time
import traceback
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from tiler.core import fetch, prep_tools
from tiler.core.common import utf8_output
from tiler.core.graph import Graph, GraphError, split
from tiler.core.prep_tools import ByHand, Download, content_id, info, need_files

AT_ONCE = 3                        # nodes side by side
STOPPED = "stopped"                # why a node didn't finish, when it was told to stop


# ---------------------------------------------------------------- one node
class Job:
    """A node with all it gets, looked at on its own: its signature, and whether its result still fits it."""

    def __init__(self, graph, node_id):
        self.graph, self.id, self.kind, self.ctx = graph, node_id, graph.kind(node_id), graph.ctx(node_id)
        self.record = self.ctx.record
        self.outs = [self.ctx.out(o.file) for o in self.kind.outputs]
        self.others = [self.ctx.out(f) for f in self.kind.others]

    def content(self, link):
        """Fingerprint of an input; of one that wasn't kept on disk, what its record says."""
        path = self.graph.path(link)
        if path.exists():
            return content_id(path)
        return Job(self.graph, split(link)[0]).record.read()["results"][path.name]["content"]

    def signature(self):
        """Fingerprint of everything the result depends on. Raises Download or ByHand if there are sources missing."""
        kind, ctx = self.kind, self.ctx
        paths = kind.sources(ctx)
        need_files(ctx.base, self.graph.label(self.id), paths)
        inputs = {}
        for i in kind.inputs:
            if i.name not in kind.read_in_params:
                found = [self.content(x) for x in self.graph.feeding(self.id, i.name)]
                inputs[kind.was.get(i.name, i.name)] = found if i.ordered else sorted(found)
        frame = [content_id(ctx.frame.path), ctx.frame.crs.to_wkt(), ctx.frame.scale, ctx.frame.cell_m] if kind.needs_frame else None
        changed = {s.key: v for s in kind.settings if s.key not in kind.for_others and (v := getattr(ctx.s, s.key)) != s.default}
        blob = json.dumps({"node": kind.type, "version": kind.version, "settings": changed, "params": kind.params(ctx), "inputs": inputs, "frame": frame,
                           "sources": [s for p in prep_tools.raw_files(ctx.base, paths) for s in prep_tools._file_stamp(p)]}, sort_keys=True, default=str)
        return hashlib.sha256(blob.encode()).hexdigest()

    def edited(self):
        return any(self.record.edited(p) for p in self.outs)

    @property
    def dropped(self):
        """Its result was right, but wasn't kept on disk."""
        return bool(self.record.read().get("dropped"))

    def is_current(self, sig):
        rec = self.record.read()
        return rec.get("sig") == sig and (all(p.exists() for p in self.outs + self.others) or bool(rec.get("dropped")))

    def to_bring(self):
        """What is missing of the files the result names. Raises Download or ByHand, like signature()."""
        need_files(self.ctx.base, self.graph.label(self.id), self.kind.brings(self.ctx))

    def run(self, force=False, overwrite=False, bring=True, wish=None):
        """Make the result, if it isn't up to date. force: also if it is; overwrite: also over one edited by hand; bring=False: without
        downloading the files it names; wish: see Ctx."""
        label, kind = self.graph.label(self.id), self.kind
        sig = self.signature()
        self.ctx.wish = {**(wish or {}), "again": force}
        if force or (wish or {}).get("tiles") is not None or not self.is_current(sig) or kind.left_to_do(self.ctx) or not all(p.exists() for p in self.outs):       # the last: not kept on disk, needed again
            if self.edited() and not overwrite:
                if kind.editable:
                    info(f"{label}: out of date, but edited by hand: kept as it is")
                    return
                raise SystemExit(f"{label}: its result was edited by hand, and would be replaced. Copy it elsewhere if you need it, then run with "
                                 f"--overwrite-edits-of {self.id}")
            self.ctx.folder.mkdir(parents=True, exist_ok=True)
            wrong = kind.run(self.ctx)
            self.record.done(sig, self.outs)
            if wrong:
                raise SystemExit(wrong)
        if bring:
            self.to_bring()

    def droppable(self):
        """Whether its files go once they were used: `keep` is off."""
        return not self.graph.raw(self.id).get("keep", self.kind.keep) and self.kind.may_drop

    def drop(self):
        rec = self.record.read()
        if rec.get("sig") and not self.edited():
            self.record.write({**rec, "dropped": True})
            for p in self.outs + self.others:
                try:
                    p.unlink(missing_ok=True)
                except PermissionError:                    # open in another program: next time
                    pass


# ---------------------------------------------------------------- what is up to date
def look(graph, node_id, stale=()):
    """One node, nothing changed: {state, text, edited, sig, by_hand}. stale: ids of nodes whose results may still change.
    state: off (muted), problem (can't run, the text says why), waiting (for another node), new (never finished), outdated, current."""
    def says(state, text, edited=False, sig=None, by_hand=()):
        return {"state": state, "text": text, "edited": edited, "sig": sig, "by_hand": list(by_hand)}
    if graph.muted(node_id):
        return says("off", "muted")
    if wrong := graph.problems(node_id):
        return says("problem", "; ".join(wrong))
    job = Job(graph, node_id)
    deps = graph.deps(node_id)
    for d in deps:
        other = Job(graph, d) if graph.kind(d) else None
        if other is None or not other.record.read().get("results") or not (other.dropped or all(p.exists() for p in other.outs)):
            return says("waiting", f"waiting for {graph.label(d)}")
    edited, before = job.edited(), "outdated" if job.record.read().get("results") else "new"
    texts, sig = {"outdated": "out of date", "new": "not run yet"}, None
    try:
        sig = job.signature()
        if job.is_current(sig):
            job.to_bring()
            state, text = "current", "up to date" + (", not kept on disk" if job.dropped else "")
            if left := job.kind.left_to_do(job.ctx):
                state, text = "outdated", left
            if any(d in stale for d in deps):                  # matches inputs that are about to change: a run may still skip it
                state, text = "outdated", texts["outdated"]
        else:
            state, text = before, texts[before]
    except Download as e:
        if first := next((d for d in deps if d in stale), None):
            return says("waiting", f"waiting for {graph.label(first)}", edited)
        if sig and job.is_current(sig):                        # the files are found (Find only), but not all there
            return says("outdated", f"found, {e}", edited, sig)
        return says(before, f"{texts[before]}, {e}", edited)
    except ByHand as e:
        return says("problem", str(e), edited, by_hand=e.files)
    except SystemExit as e:
        return says("problem", str(e), edited)
    return says(state, text + (", edited by hand" if edited else ""), edited, sig)


class known_content:
    """with known_content(): fingerprints of files are worked out once. forget(folder): those of a node that has run."""

    def __enter__(self):
        prep_tools._KNOWN_CONTENT = {}
        return self

    def __exit__(self, *_):
        prep_tools._KNOWN_CONTENT = None

    def forget(self, folder):
        for path in [p for p in prep_tools._KNOWN_CONTENT if Path(p).parent == folder]:
            del prep_tools._KNOWN_CONTENT[path]


def status(graph):
    """What a run would do, without changing anything: look() for every node, with its id, type, label and `after` (whose results it reads)."""
    out, stale = [], set()
    with known_content():
        for i in graph.order():
            seen = look(graph, i, stale)
            kept = seen["edited"] and graph.kind(i).editable                         # a run leaves it as it is
            if seen["state"] not in ("current", "off") and not kept or stale & set(graph.deps(i)):
                stale.add(i)
            out.append({"node": i, "type": graph.raw(i).get("type"), "label": graph.label(i), "after": graph.deps(i)} | seen)
    return out


def tiles_status(graph, node_id):
    """How each tile of a node that builds them stands, and what vertical exaggeration would suit the map; changes nothing."""
    kind, tiles, problem, heights = graph.kind(node_id), [], "", None
    try:
        with known_content():
            if wrong := graph.problems(node_id):
                raise SystemExit("; ".join(wrong))
            def needed(i):                                      # an output's tiles are known before its Build Tiles has run: from what that reads
                return [x for d in graph.deps(i) for x in (needed(d) if getattr(graph.kind(d), "builds_tiles", False) else [d])]
            if first := next((d for d in needed(node_id) if not all(p.exists() for p in Job(graph, d).outs)), None):
                raise SystemExit(f"waiting for {graph.label(first)}")
            tiles, problem, heights = kind.tiles(graph.ctx(node_id))
    except SystemExit as e:
        problem = str(e)
    prep_tools.event(event="tiles", node=node_id, tiles=tiles, problem=problem, heights=heights)
    if not prep_tools.EVENTS:
        for t in tiles:
            info(f"{t['tag']}: {t['text']}")
        if heights:
            info(f"suggested vertical exaggeration: {heights['text']}")
        if problem:
            raise SystemExit(problem)


# ---------------------------------------------------------------- a run
class Run:
    """All nodes (or `to` and what goes into it), as far as they aren't up to date. start(id): runs one node and returns what went wrong, ""
    if nothing; it is called in a thread. force: ids that run even if they are up to date, True = all. stop(): ends those that are running. A node that can't run is left out with all that depends on it; the others still run. cancel(id), from any thread: the same for one node,
    whose process its caller ends."""

    def __init__(self, graph, to=None, start=None, at_once=AT_ONCE, force=(), say=info, event=prep_tools.event, stop=lambda: None, pace=0.0):
        """pace: seconds between a node that ran and the start of those that need it (the app shows a ping going along the noodles)."""
        if to is not None and to not in graph.ids:
            raise GraphError(f"there is no node {to!r}; there are: {', '.join(graph.ids)}")
        self.graph, self.to, self.start, self.at_once, self.say, self.event = graph, to, start, at_once, say, event
        self.pace, self.landed = pace, {}                  # {id: when the nodes after it may start}
        self.force = set(graph.ids if force is True else force or ())
        wanted = graph.ids if to is None else {to} | graph.before(to)
        self.todo = [i for i in graph.order() if i in wanted and not graph.muted(i)]
        self.wanted = list(self.todo)
        self.again = set()                                 # up to date, but the file is needed and wasn't kept
        self.made, self.left = [], {}                      # ids that ran; {id: why not} of those that couldn't
        self.stop = stop
        self.cancelled = set()                             # ids that are to stop, or not to start

    def cancel(self, i):
        if i in self.wanted:
            self.cancelled.add(i)

    def run(self):
        """{id: why} of the nodes that didn't run or failed."""
        for i in [i for i in self.todo if i in self.graph.before(i)]:                          # a loop: their turn would never come
            self.todo.remove(i)
            self._leave(i, "; ".join(self.graph.problems(i)))
        running = {}                                       # {future: id}
        with known_content() as known, ThreadPoolExecutor(self.at_once) as pool:
            try:
                while True:
                    for i in [i for i in self.todo if i in self.cancelled and i not in running.values()]:
                        self.todo.remove(i)
                        self._leave(i, STOPPED, STOPPED)
                    for i in list(self.todo) if len(running) < self.at_once else ():
                        if len(running) < self.at_once and self._has_to_run(i, running.values()):
                            self.event(event="node", node=i, state="running", text="")
                            running[pool.submit(self.start, i)] = i
                    self._drop(running.values())
                    due = self._due()
                    if not running:
                        if self.todo:                      # nodes put on the list again for the ones after them, or waiting for the pace
                            time.sleep(max(0.0, due - time.monotonic()) if due else 0.0)
                            continue
                        return self.left
                    done, known_of = (), len(self.cancelled)
                    while not done and len(self.cancelled) == known_of and not (due and time.monotonic() >= due):   # in short waits: Ctrl+C gets through on Windows, too
                        done, _ = wait(running, timeout=min(0.3, max(0.01, due - time.monotonic())) if due else 0.3, return_when=FIRST_COMPLETED)
                    for future in done:
                        i = running.pop(future)
                        self.todo.remove(i)
                        self.again.discard(i)
                        known.forget(self.graph.interim / i)
                        if error := future.result():
                            self._leave(i, error, STOPPED if error == STOPPED else "error")
                        else:
                            self.made.append(i)
                            if self.pace:
                                self.landed[i] = time.monotonic() + self.pace
                            self.event(event="node", node=i, state="current", text="up to date", ran=True)
            except BaseException:
                self.stop()                                # before the pool is left, which waits for them
                raise

    def _due(self):
        """When the next node held back by the pace may start; None if none is."""
        now = time.monotonic()
        return min((t for i in self.todo for d in self.graph.deps(i) if (t := self.landed.get(d, 0)) > now), default=None)

    def _leave(self, i, why, state="skipped"):
        self.left[i] = why
        self.say(f"{self.graph.label(i)}: {why}")
        self.event(event="node", node=i, state=state, text=why)

    def _has_to_run(self, i, running):
        """True if its turn has come and there is something to do. What is done already, or can't be, is taken off the list."""
        g, deps = self.graph, self.graph.deps(i)
        if i in running or i not in self.todo or any(d in self.todo for d in deps if d != i):
            return False
        if any(self.landed.get(d, 0) > time.monotonic() for d in deps):     # the ping from it is still on its way
            return False
        if first := next((d for d in deps if d in self.left), None):
            self.todo.remove(i)
            self._leave(i, f"left out: it needs {g.label(first)}")
            return False
        seen = look(g, i)
        if seen["state"] in ("problem", "waiting", "off"):
            self.todo.remove(i)
            self._leave(i, seen["text"])
            return False
        if seen["state"] == "current" and i not in self.again and (i not in self.force or i in self.made):
            self.todo.remove(i)
            self.event(event="node", node=i, state="current", text=seen["text"])
            return False
        gone = [d for d in deps if not all(p.exists() for p in Job(g, d).outs)]
        if gone:                                           # not kept on disk: once more, and then this one
            self.again.update(gone)
            self.todo = [x for x in g.order() if x in self.todo or x in gone]
            return False
        return True

    def _drop(self, running):
        """Take away the files that aren't to be kept and that nothing needs any more."""
        for i in self.wanted:
            job = Job(self.graph, i) if i != self.to and self.graph.kind(i) else None
            if job is None or i in self.todo or i in running or i in self.left or not job.droppable() or not job.outs[0].exists():
                continue
            users = [u for u in self.graph.ids if not self.graph.muted(u) and i in self.graph.deps(u)]
            if users and not any(u in self.todo or u in running or u in self.left for u in users):
                job.drop()


# ---------------------------------------------------------------- a process per node
class _Pipe:
    """Stands in for a child's stdout: every line goes to the main process, which knows whose it is."""
    encoding = "utf-8"

    def __init__(self, connection):
        self.connection, self.rest, self.lock = connection, "", threading.Lock()

    def write(self, text):
        with self.lock:
            *lines, self.rest = (self.rest + text).split("\n")
            for line in lines:
                self.connection.send(line)
        return len(text)

    def flush(self):
        pass

    def isatty(self):
        return False


def _end_with_parent(parts=None):
    """A child doesn't notice by itself that the main process was stopped: it would go on, for minutes. parts: the folder of the user's that it
    writes tiles into, where it leaves no half file (its own workers are ended first: they hold them)."""
    multiprocessing.connection.wait([multiprocessing.parent_process().sentinel])
    if parts is not None and parts.is_dir():
        for p in multiprocessing.active_children():
            p.kill()
        end = time.time() + 5
        while time.time() < end and (left := list(parts.glob("*.part"))):
            for part in left:
                try:
                    part.unlink()
                except OSError:                                # still held for a moment (Windows)
                    time.sleep(0.1)
    os._exit(1)


def _tile_folder(graph, node_id):
    """The folder a node that builds tiles writes into; None for the others."""
    kind = graph.kind(node_id)
    try:
        return kind.folder(graph.ctx(node_id)) if getattr(kind, "builds_tiles", False) else None
    except (OSError, SystemExit, KeyError, ValueError):
        return None


def _child(connection, folder, text, node_id, force, overwrite, bring, events, downloads_at_once, wish):
    try:
        graph = Graph(folder, text)
        parts = _tile_folder(graph, node_id)
    except Exception:                                      # said below, by the run
        graph = parts = None
    threading.Thread(target=_end_with_parent, args=(parts,), daemon=True).start()
    sys.stdout = sys.stderr = _Pipe(connection)
    prep_tools.EVENTS, prep_tools.DOWNLOAD, prep_tools.DOWNLOADS_AT_ONCE = events, True, downloads_at_once
    error = ""
    try:
        Job(graph or Graph(folder, text), node_id).run(force, overwrite, bring, wish)
    except SystemExit as e:
        error = str(e) or "failed"
    except BaseException as e:
        traceback.print_exc()
        error = f"{type(e).__name__}: {e}"
    if sys.stdout.rest:
        print(flush=True)
    connection.send({"error": error})
    connection.close()


class Processes:
    """start() for a Run: every node in a process of its own, whose lines are passed on with the node's id. They work on the graph as it was when
    the run started: the file may be changed meanwhile. find: ids of nodes that only find their files, and don't download them. tiles: {id of a
    node that builds tiles: names of the only ones to build}; workers: tiles built side by side."""

    def __init__(self, graph, force=(), overwrite=(), find=(), downloads_at_once=fetch.AT_ONCE, events=False, tiles=None,
                 workers=None):
        self.folder, self.text, self.force = str(graph.folder), graph.text, set(graph.ids if force is True else force or ())
        self.overwrite, self.find, self.downloads_at_once, self.events = overwrite, find, downloads_at_once, events
        self.alive, self.lock, self.stopped = {}, threading.Lock(), False          # alive: {node id: its process}
        self.cancelled = set()
        self.tiles, self.workers = tiles or {}, workers
        self.helpers = {}                                  # {node id: the processes it started itself}
        self.graph = graph

    def __call__(self, node_id):
        spawn = multiprocessing.get_context("spawn")
        reader, writer = spawn.Pipe(duplex=False)
        process = spawn.Process(target=_child, args=(writer, self.folder, self.text, node_id, node_id in self.force, node_id in self.overwrite,
                                                      node_id not in self.find, self.events, self.downloads_at_once,
                                                      {"tiles": self.tiles.get(node_id), "workers": self.workers}))
        with self.lock:
            if self.stopped or node_id in self.cancelled:
                return STOPPED
            process.start()
            self.alive[node_id] = process
        writer.close()                                     # the child's end: without this, its death would go unnoticed
        error = None
        try:
            while True:
                # the process, too: one killed while it starts leaves its end of the pipe open on Windows, and recv() would wait for ever
                if reader not in multiprocessing.connection.wait([reader, process.sentinel]) and not reader.poll():
                    break
                got = reader.recv()
                if isinstance(got, dict):
                    error = got["error"]
                else:
                    self.pass_on(node_id, got)
        except (EOFError, OSError):
            pass
        process.join()
        with self.lock:
            self.alive.pop(node_id, None)
            if error is None:
                self._end_helpers(node_id)
            self.helpers.pop(node_id, None)                # all gone by now, and their numbers may go to other programs
        if error is None and node_id in self.cancelled:
            return STOPPED
        return f"ended without a word (exit code {process.exitcode})" if error is None else error

    def pass_on(self, node_id, line):
        if line.startswith("\x1e"):
            said = json.loads(line[1:])
            if said["event"] == "worker":
                with self.lock:
                    self.helpers.setdefault(node_id, []).append(said["pid"])
            elif said["event"] == "workers_gone":
                with self.lock:
                    self.helpers.pop(node_id, None)
            else:
                prep_tools.event(**(said | {"node": node_id}))
        elif self.events:
            prep_tools.event(event="text", node=node_id, text=line)
        elif line.strip():
            print(f"[{node_id}] {line}", flush=True)

    def _end_helpers(self, node_id):
        """The workers of a build end by themselves when their node does, but that can take a while, and they hold the files they read."""
        for pid in self.helpers.pop(node_id, ()):
            try:
                os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
            except OSError:
                pass                                       # gone already, as after every build that wasn't stopped

    def _drop_parts(self, node_id, process):
        """A node that writes tiles into a folder of the user's leaves no half file there when it is stopped (the next run would remove it, too)."""
        kind = self.graph.kind(node_id)
        if not getattr(kind, "builds_tiles", False):
            return
        process.join(5)                                    # Windows: its files are let go once it has ended
        try:
            folder = kind.folder(self.graph.ctx(node_id))
            for part in folder.glob("*.part") if folder.is_dir() else ():
                part.unlink(missing_ok=True)
        except (OSError, SystemExit, KeyError, ValueError):
            pass

    def stop(self):
        with self.lock:
            self.stopped = True
            for node_id, process in self.alive.items():
                process.kill()
                self._end_helpers(node_id)
                self._drop_parts(node_id, process)

    def cancel(self, node_id):
        """End one node, or don't start it."""
        with self.lock:
            self.cancelled.add(node_id)
            if node_id in self.alive:
                self.alive[node_id].kill()
                self._end_helpers(node_id)
                self._drop_parts(node_id, self.alive[node_id])


def tile_picks(graph, node_id, tiles):
    """{id: the tiles it is to build} for building some tiles of a node: the node itself, and the nodes with tiles before it (an output's Build Tiles),
    which get the same names; keys and layout are the output's own, so a Build Tiles may get none."""
    from tiler.core.nodes.tiles import OUTPUT_ONLY
    before = [i for i in graph.before(node_id) if not graph.muted(i) and getattr(graph.kind(i), "builds_tiles", False)]
    return {node_id: list(tiles), **{i: [t for t in tiles if t not in OUTPUT_ONLY] for i in before}}


# ---------------------------------------------------------------- command line
def own_stdin():
    """stdin under a number of its own; the usual one is empty from now on. On Windows a new process hangs at its start for as long as
    another one waits for something from the stdin it gets, and every node is a new process."""
    mine, nothing = os.dup(0), os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)
    os.close(nothing)
    return mine


def listen(source, cancel):
    """Calls cancel(id) for every line "stop <id>" from source, until it ends. os.read, not a file: a thread that waits in one of those would
    crash Python at its end."""
    rest = b""
    while True:
        try:
            got = os.read(source, 4096)
        except OSError:
            return
        if not got:
            return
        *lines, rest = (rest + got).split(b"\n")
        for line in lines:
            word, _, node_id = line.decode("utf-8", "replace").strip().partition(" ")
            if word == "stop" and node_id:
                cancel(node_id)


def main():
    utf8_output()
    ap = argparse.ArgumentParser(prog="python -m tiler.core.graph", description="Run the nodes of a graph.toml that aren't up to date.")
    ap.add_argument("folder", help="project folder, or its graph.toml")
    ap.add_argument("--to", metavar="NODE", help="only this node and what goes into it")
    ap.add_argument("--status", action="store_true", help="only say which nodes are up to date; changes nothing")
    ap.add_argument("--force", action="store_true", help="run the nodes even if nothing changed; with --to: all that goes into it, too")
    ap.add_argument("--again", action="store_true", help="with --to: run that node even if nothing changed, the others only if needed")
    ap.add_argument("--tiles", nargs="*", metavar="TILE", help="with --to, for a node that builds tiles: only these (3 or tile_03; bowties, layout). With --status: say "
                    "how each of its tiles stands")
    ap.add_argument("--workers", type=int, metavar="N", help="tiles built side by side (default: as in configs/defaults.toml)")
    ap.add_argument("--find-only", action="store_true", help="with --to, for a node that finds files: don't download them")
    ap.add_argument("--overwrite-edits-of", nargs="+", default=[], metavar="NODE", help="replace the results of these nodes even if they were edited by hand")
    ap.add_argument("--at-once", type=int, default=AT_ONCE, metavar="N", help=f"nodes side by side (default {AT_ONCE})")
    ap.add_argument("--downloads-at-once", type=int, default=fetch.AT_ONCE, metavar="N", help=f"files side by side (default {fetch.AT_ONCE})")
    ap.add_argument("--events", action="store_true", help="write status, progress and messages in a form the app can read")
    ap.add_argument("--listen", action="store_true", help="read lines \"stop NODE\" from stdin: that node stops, and what needs it is left out")
    ap.add_argument("--pace", type=float, default=0.0, metavar="S", help="seconds between a node that ran and the start of the nodes that need it (default 0)")
    a = ap.parse_args()
    if a.at_once < 1 or a.downloads_at_once < 1:
        ap.error("--at-once and --downloads-at-once must be at least 1")
    if a.pace < 0:
        ap.error("--pace can't be negative")
    if (a.again or a.find_only or a.tiles is not None) and not a.to:
        ap.error("--again, --find-only and --tiles need --to")
    if a.workers is not None and a.workers < 1:
        ap.error("--workers must be at least 1")
    folder = Path(a.folder).resolve()
    graph = Graph.load(folder.parent if folder.is_file() else folder)
    if unknown := [i for i in [*a.overwrite_edits_of, *([a.to] if a.to else [])] if i not in graph.ids]:
        raise GraphError(f"there is no node {unknown[0]!r}; there are: {', '.join(graph.ids)}")
    prep_tools.EVENTS = a.events
    if a.status:
        if a.tiles is not None:
            return tiles_status(graph, a.to)
        found = status(graph)
        prep_tools.event(event="status", nodes=found)
        for s in found if not a.events else ():
            info(f"{s['node']}: {s['text']}")
        return
    if a.tiles is not None and (not a.tiles or not getattr(graph.kind(a.to), "builds_tiles", False)):
        raise GraphError(f"{a.to} builds no tiles" if a.tiles else "--tiles: which ones?")
    force = a.force or ({a.to} if a.again else ())
    picks = tile_picks(graph, a.to, a.tiles) if a.tiles else {}
    t0, processes = time.time(), Processes(graph, force, a.overwrite_edits_of, [a.to] if a.find_only else (), a.downloads_at_once, a.events,
                                           picks, a.workers)
    run = Run(graph, a.to, processes, a.at_once, force if force is True or not a.tiles else {*force, *picks}, say=info if not a.events else lambda text: None, stop=processes.stop,
              pace=a.pace)
    if a.listen:
        def cancel(node_id):
            run.cancel(node_id)                            # first: its process may end at once
            processes.cancel(node_id)
        threading.Thread(target=listen, args=(own_stdin(), cancel), daemon=True).start()
    try:
        left = run.run()
    except KeyboardInterrupt:
        raise SystemExit("Stopped. The next run goes on from here.")
    if not a.events:
        info(f"{len(run.made)} of {len(run.wanted)} nodes run, {len(run.wanted) - len(run.made) - len(left)} up to date"
             + (f", {len(left)} not possible" if left else "") + f" ({prep_tools._fmt_dur(time.time() - t0)})")
    if left:
        sys.exit(1)
