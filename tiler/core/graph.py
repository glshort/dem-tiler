"""A node project: graph.toml, its nodes and the links between them. What is in it, what is wrong with it, and changing it.

  python -m tiler.core.graph <folder>                 # run everything that isn't up to date
  python -m tiler.core.graph <folder> --to dem        # only this node and what goes into it
  python -m tiler.core.graph <folder> --status        # only say what is up to date; changes nothing

    format = 1

    [nodes.land]                                      # its id: also its folder in interim/
    type = "land_mask"
    inputs = { outline = "region" }                   # links are at the receiving end; a list for an input that takes several; "node.socket" for an
    clip_pad_km = 10                                  # output other than the first. Settings: only those that aren't the default
    label = "..."                                     # optional, like keep = true / false and muted = true

    [view]                                            # where the boxes are; never puts anything out of date
    land = [200, 0]

The runner is in runner.py, the node types in nodes/."""
import copy
import functools
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import tomlkit
from tomlkit.exceptions import TOMLKitError

from tiler.core import nodes, settings
from tiler.core.nodes.base import REGISTRY, SAME, Ctx, Frame, insert_key
from tiler.core.prep_tools import replace_file

FILE = "graph.toml"
FORMAT = 1
OWN_KEYS = ("type", "inputs", "label", "keep", "muted")                # of every node; anything else is a setting
NOT_IDS = {"unpacked", "con", "prn", "aux", "nul", *(f"{d}{n}" for d in ("com", "lpt") for n in range(1, 10))}     # taken in interim/, or by Windows


class GraphError(SystemExit):
    """The graph can't be read, or not be changed like that; the text says why."""


def id_problem(node_id):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", node_id):
        return f"{node_id!r} can't be used as a node id: only letters without accents, digits, _ and -"
    return f"{node_id!r} can't be used as a node id: the name is taken" if node_id.lower() in NOT_IDS else ""


def split(link):
    """'node.socket' -> (node, socket); the socket is None for the first output."""
    node, _, socket = link.partition(".")
    return node, socket or None


def remembered(ask):
    """A method of Graph whose answer only depends on the nodes in the file: worked out once, then kept until the next change (Graph._forget). Its
    answers are shared: not to be changed by who gets them."""
    @functools.wraps(ask)
    def answer(self, *args):
        key = (ask.__name__, *args)
        if key not in self._known:
            self._known[key] = ask(self, *args)
        return self._known[key]
    return answer


class Graph:
    def __init__(self, folder, text=f"format = {FORMAT}\n"):
        self.folder = Path(folder).resolve()
        self.interim = self.folder / "interim"
        self.saved = text
        self._known = {}                                    # see remembered(); whatever changes a node in self.doc calls _forget()
        try:
            self.doc = tomlkit.parse(text)
        except TOMLKitError as e:
            raise GraphError(f"{FILE} can't be read: {e}")
        if self.doc.get("format") != FORMAT:
            raise GraphError(f"{FILE} has format {self.doc.get('format')}, this version reads format {FORMAT}")
        for part in ("nodes", "view", "groups", "swapped"):
            if not isinstance(self.doc.get(part, {}), dict):
                raise GraphError(f"{FILE}: {part} has to be a table")
        for group_id, group in self.doc.get("groups", {}).items():
            if not isinstance(group, dict):
                raise GraphError(f"{FILE}: groups.{group_id} has to be a table")
        for node_id, node in self.doc.get("nodes", {}).items():
            if not isinstance(node, dict):
                raise GraphError(f"{FILE}: nodes.{node_id} has to be a table")
            _rename_inputs(node)
            if cls := REGISTRY.get(node.get("type")):
                cls.upgrade(node)
        for node in list(self.doc.get("nodes", {}).values()):
            if cls := REGISTRY.get(node.get("type")):
                cls.upgrade_links(node, self.doc["nodes"])

    @classmethod
    def load(cls, folder):
        path = Path(folder) / FILE
        try:
            return cls(folder, path.read_bytes().decode("utf-8-sig"))
        except FileNotFoundError:
            raise GraphError(f"there is no {FILE} in {folder}")
        except (OSError, UnicodeDecodeError) as e:
            raise GraphError(f"{path} can't be read: {e}")

    @property
    def text(self):
        return tomlkit.dumps(self.doc)

    def save(self):
        text = self.text
        if "\r\n" in self.saved:                            # new lines come with \n alone
            text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        path = self.folder / FILE
        if text == self.saved and path.is_file():
            return
        part = path.with_name(FILE + ".part")
        part.write_bytes(text.encode("utf-8"))
        try:
            replace_file(part, path)
        except (OSError, SystemExit) as e:
            raise GraphError(f"{path} can't be saved: {e}")
        self.saved = text

    # ---------------------------------------------------------------- looking
    def _forget(self):
        self._known = {}

    @property
    def ids(self):
        return list(self._ids())

    @remembered
    def _ids(self):
        return tuple(self.doc.get("nodes", {}))

    def raw(self, node_id):
        """A node as in the file, in plain Python values."""
        return copy.deepcopy(self._raw(node_id))

    @remembered
    def _raw(self, node_id):
        node = self.doc["nodes"][node_id]
        return node.unwrap() if hasattr(node, "unwrap") else dict(node)

    @remembered
    def kind(self, node_id):
        """The node's type (an instance of its class); None if this version doesn't know it."""
        cls = REGISTRY.get(self._raw(node_id).get("type")) if node_id in self._ids() else None
        return cls and cls().set_up(self.raw(node_id))

    def label(self, node_id):
        kind = self.kind(node_id)
        return str(self._raw(node_id).get("label") or (kind.label if kind else self._raw(node_id).get("type") or node_id))

    def muted(self, node_id):
        return self._raw(node_id).get("muted") is True

    def settings(self, node_id):
        """{key: value} of all its settings, defaults filled in."""
        raw, out = self.raw(node_id), {}
        for s in self.kind(node_id).settings:
            v = raw.get(s.key, s.default)
            if s.kind in ("number", "whole", "slot", "size") and isinstance(v, (int, float)) and not isinstance(v, bool):
                v = int(v) if s.kind in ("whole", "slot") and v == int(v) else float(v)       # 20 and 20.0 are the same
            out[s.key] = v
        return out

    def links(self, node_id):
        """{input: [links]} as written; what can't be a link is left out here and named by problems()."""
        inputs = self._raw(node_id).get("inputs")
        if not isinstance(inputs, dict):
            return {}
        return {name: [x for x in (v if isinstance(v, list) else [v]) if isinstance(x, str)] for name, v in inputs.items()}

    def out(self, link, seen=()):
        """The output (nodes.base.Out) a link comes from, its type as it is now (see outputs()); None if there is no such thing."""
        node_id, socket = split(link)
        return next((o for o in self.outputs(node_id, seen) if socket in (None, o.name)), None)

    @remembered
    def outputs(self, node_id, seen=()):
        """A node's outputs; one of type SAME gets the type of what comes into its first input: a filter gives a layer for a layer, else a mask."""
        kind = self.kind(node_id)
        if not kind:
            return ()
        return tuple(o._replace(type=self._same(node_id, kind, seen)) if o.type == SAME else o for o in kind.outputs)

    def _same(self, node_id, kind, seen):
        first = kind.inputs[0] if kind.inputs else None
        links = self.links(node_id).get(first.name, []) if first and node_id not in seen else []
        made = self.out(links[0], (*seen, node_id)) if links and split(links[0])[0] in self.ids else None
        if not made:
            return SAME if first else "mask"               # not known until its input is connected: it may go anywhere a mask or a layer goes
        return made.type if first.takes(made.type) else first.type

    def origin(self, link):
        """The link a layer comes from, through the filters on it: of the node that made it."""
        seen = set()
        while (node_id := split(link)[0]) in self.ids and node_id not in seen and (kind := self.kind(node_id)) and any(o.type == SAME for o in kind.outputs):
            seen.add(node_id)
            links = self.feeding(node_id, kind.inputs[0].name)
            if not links:
                break
            link = links[0]
        return link

    # ---------------------------------------------------------------- groups: a way of looking at the graph, never read by the runner
    @property
    def groups(self):
        return list(self.doc.get("groups", {}))

    def members(self, group_id):
        """Its nodes, as far as they are there and in no group listed before it."""
        listed = self.doc["groups"][group_id].get("nodes")
        listed = [i for i in listed if isinstance(i, str)] if isinstance(listed, list) else []
        earlier = {i for g in self.groups[:self.groups.index(group_id)] for i in self.members(g)}
        return [i for i in dict.fromkeys(listed) if i in self.ids and i not in earlier]

    def group_of(self, node_id):
        """The group a node is in; None if it is in none."""
        return next((g for g in self.groups if node_id in self.members(g)), None)

    def group_label(self, group_id):
        label = self.doc["groups"][group_id].get("label")
        return str(label) if isinstance(label, str) and label else "Group"

    def is_open(self, group_id):
        return self.doc["groups"][group_id].get("open") is True

    def sockets(self, group_id):
        """(ins, outs) of a group as one box. ins: [(name, type, many, [(node, input)])]: the inputs of its nodes that nothing in it feeds; those with
        the same name and type that get the same links are one socket. outs: [(name, link)]: its nodes' outputs that are used outside it, or
        nowhere."""
        inside = set(self.members(group_id))
        ins, seen = [], {}
        for i in self.members(group_id):
            kind = self.kind(i)
            for x in kind.inputs if kind else ():
                links = self.links(i).get(x.name, [])
                if any(split(link)[0] in inside for link in links):
                    continue
                key = (x.name, x.type, tuple(sorted(links)))
                if key in seen:
                    ins[seen[key]][3].append((i, x.name))
                    continue
                seen[key] = len(ins)
                n = sum(s[0].split(" ")[0] == x.name.replace("_", " ") for s in ins)
                ins.append((x.name.replace("_", " ") + (f" {n + 1}" if n else ""), x.type, x.many, [(i, x.name)]))
        users = {}                                         # {(node, output): the nodes that get it}
        for i in self.ids:
            for links in self.links(i).values():
                for link in links:
                    if made := self.out(link):
                        users.setdefault((split(link)[0], made.name), set()).add(i)
        outs = []
        for i in self.members(group_id):
            made = self.outputs(i)
            for k, o in enumerate(made):
                used = users.get((i, o.name), set())
                if not used or used - inside:
                    outs.append((self.label(i) + (f" {o.name}" if len(made) > 1 else ""), i if k == 0 else f"{i}.{o.name}"))
        return ins, outs

    def group(self, ids, group_id=None, label="Group"):
        """A new group of these nodes; returns its id. A node in another group already is refused."""
        ids = list(dict.fromkeys(ids))
        for i in ids:
            self._must_be(i)
            if other := self.group_of(i):
                raise GraphError(f"{i} is in {self.group_label(other)} already")
        if not ids:
            raise GraphError("a group needs at least one node")
        taken = {i.lower() for i in (*self.ids, *self.groups)}
        if group_id is None:
            group_id = next(i for n in range(1, len(taken) + 2) if (i := "group" if n == 1 else f"group_{n}") not in taken)
        elif bad := id_problem(group_id):
            raise GraphError(bad)
        elif group_id.lower() in taken:
            raise GraphError(f"there is a node or group {group_id} already")
        if "groups" not in self.doc:
            self.doc["groups"] = tomlkit.table(is_super_table=True)
        table = tomlkit.table()
        if label != "Group":
            table["label"] = label
        table["nodes"] = ids
        table.add(tomlkit.nl())
        self.doc["groups"][group_id] = table
        return group_id

    def ungroup(self, group_id):
        """The group goes; its nodes stay where they are."""
        self._must_be_group(group_id)
        del self.doc["groups"][group_id]
        if group_id in self.doc.get("view", {}):
            del self.doc["view"][group_id]
        if not self.groups:
            del self.doc["groups"]

    def set_group(self, group_id, key, value):
        """label or open."""
        self._must_be_group(group_id)
        table = self.doc["groups"][group_id]
        default = {"label": "Group", "open": False}.get(key, ...)
        if default is ...:
            raise GraphError(f"a group has no setting {key}")
        if value == default:
            table.pop(key, None)
        elif key in table:
            table[key] = value
        else:
            insert_key(table, key, value)

    def leave_group(self, node_id):
        """Take a node out of its group; a group left empty goes."""
        group_id = self.group_of(node_id)
        if group_id:
            left = [i for i in self.doc["groups"][group_id].get("nodes", []) if i != node_id]
            if left:
                self.doc["groups"][group_id]["nodes"] = left
            else:
                self.ungroup(group_id)

    def _must_be_group(self, group_id):
        if group_id not in self.groups:
            raise GraphError(f"there is no group {group_id!r}")

    def position(self, node_id):
        """(x, y) of its box (or a collapsed group's); None if it has none yet."""
        at = self.doc.get("view", {}).get(node_id)
        good = isinstance(at, list) and len(at) == 2 and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in at)
        return (float(at[0]), float(at[1])) if good else None

    def feeding(self, node_id, name, seen=()):
        """The links an input really gets: without muted nodes, or, where a muted one is a filter, what goes into that."""
        out = []
        for link in self.links(node_id).get(name, []):
            source = split(link)[0]
            if source in self.ids and self.muted(source):
                kind = self.kind(source)
                if kind and kind.passes_on and kind.inputs and source not in seen:
                    out += self.feeding(source, kind.inputs[0].name, (*seen, source))
            else:
                out.append(link)
        return out

    def source_of(self, node_id, name):
        """The id of the node a single input gets its data from; None if there is none."""
        links = self.feeding(node_id, name)
        return split(links[0])[0] if links and self.out(links[0]) else None

    def frames(self):
        """The nodes that make a frame; a graph needs exactly one."""
        return list(self._frames())

    @remembered
    def _frames(self):
        return [i for i in self.ids if not self.muted(i) and (k := self.kind(i)) and any(o.type == "frame" for o in k.outputs)]

    def sizer(self):
        """The node that makes the frame, if it also sets the print size (Frame Picker); else None."""
        return next((i for i in self.frames()[:1] if self.kind(i).sizes_print), None)

    def _second_frame(self, kind):
        there = self.frames()[0]
        if self.kind(there).type == kind.type:
            return f"a graph can have only one {kind.label} node, and there is {there} already"
        return f"{self.label(there)} sets the map's outline already: replace it instead (its menu: Replace with {kind.label})"

    def tiles_node(self):
        """The node that builds the map's tiles, None without one; the first of several."""
        return next((i for i in self.ids if not self.muted(i) and (k := self.kind(i)) and any(o.type == "tiles" for o in k.outputs)), None)

    def deps(self, node_id, muting=True):
        """The nodes whose results it reads, the frame's included. muting=False: as wired, whatever is muted."""
        return list(self._deps(node_id, muting))

    @remembered
    def _deps(self, node_id, muting):
        kind = self.kind(node_id)
        if not kind:
            return []
        links = [x for i in kind.inputs for x in (self.feeding(node_id, i.name) if muting else self.links(node_id).get(i.name, []))]
        found = [split(x)[0] for x in links if self.out(x)]
        for i in list(found):
            if (k := self.kind(i)) and k.hands_on and i != node_id:
                found += [d for d in self.deps(i, muting) if d != node_id]
        if kind.needs_frame:
            found += self.frames()[:1]
        if kind.whole_graph and (last := self.tiles_node()):                                # not the tiles themselves: they take long, and say nothing more
            found += [i for i in self.ids if i in self.before(last, muting)]
        return list(dict.fromkeys(found))

    def before(self, node_id, muting=True):
        """All nodes its result depends on, directly or not. In a loop it is one of them itself."""
        return set(self._before(node_id, muting))

    @remembered
    def _before(self, node_id, muting):
        found, look = set(), self.deps(node_id, muting)
        while look:
            i = look.pop()
            if i not in found:
                found.add(i)
                look += self.deps(i, muting)
        return found

    def wiring(self):
        """{id: (what its own result depends on, that and what only the nodes after it read)}, of the graph alone, no file is looked at. For behind()."""
        out = {}
        for i in self.ids:
            kind = self.kind(i)
            found = self.settings(i) if kind else {k: v for k, v in self.raw(i).items() if k not in OWN_KEYS}
            passed = {k: found[k] for k in found if kind and k in kind.for_others and k not in kind.in_params}
            own = repr((self._raw(i).get("type"), self.muted(i), self.links(i), self.deps(i), {k: v for k, v in found.items() if k not in passed}))
            out[i] = own, own + repr(passed)
        return out

    def behind(self, was):
        """The nodes a change may have put out of date since wiring() gave `was`: those changed, and all that depends on them. At once, without looking at
        any file; the runner's status() says it for certain: a node may not mind the change."""
        now = self.wiring()
        changed = {i for i in now if i not in was or now[i][1] != was[i][1]}
        return {i for i in now if i not in was or now[i][0] != was[i][0] or self._before(i, True) & changed}

    def order(self):
        """All ids, every node after those it depends on; nodes in or behind a loop come last."""
        out, left = [], self.ids
        while left:
            ready = [i for i in left if all(d in out for d in self.deps(i))]
            if not ready:
                return out + left
            out += ready
            left = [i for i in left if i not in ready]
        return out

    def fed_by(self, node_id):
        """The nodes that get something from this one, muted ones left out."""
        return [i for i in self.ids if not self.muted(i) and node_id in self.deps(i)]

    def layer(self, link):
        """What a layer brings along besides its mask: its file, filament slot and name."""
        node_id = split(self.origin(link))[0]
        return SimpleNamespace(path=str(self.path(link)), filament=self.settings(node_id)["filament"], name=self.label(node_id), origin=node_id)

    # ---------------------------------------------------------------- what is wrong
    def problems(self, node_id):
        """[text] of what keeps a node from running; nothing is changed, and nothing it says stops the graph from being saved."""
        raw, kind, out = self.raw(node_id), self.kind(node_id), []
        if bad := id_problem(node_id):
            out.append(bad)
        if any(i != node_id and i.lower() == node_id.lower() for i in self.ids):
            out.append("another node has the same id but for capitals")
        if not kind:
            return out + [f"unknown node type: {raw.get('type')!r}"]
        by_key = {s.key: s for s in kind.settings}
        for key, value in raw.items():
            if key in by_key:
                out.append(settings.problem(by_key[key], value))
            elif key not in OWN_KEYS and key not in kind.notes:
                out.append(f"unknown setting: {key}")
            elif key in ("keep", "muted") and not isinstance(value, bool):
                out.append(f"{key} must be true or false")
        wrong_value = any(out)
        out += self._input_problems(node_id, raw, kind)
        if kind.needs_frame and not self.frames():
            out.append("there is no Outer Border node (or Frame Picker), which sets the map's outline and scale")
        if node_id in self.frames()[1:]:
            out.append(self._second_frame(kind))
        if node_id in self.before(node_id):
            out.append("it is part of a loop: its result would depend on itself")
        if not wrong_value:
            try:
                out += kind.problems(self.ctx(node_id))
            except SystemExit as e:
                out.append(str(e))
        return [p for p in out if p]

    def _input_problems(self, node_id, raw, kind):
        out, by_name = [], {i.name: i for i in kind.inputs}
        inputs = raw.get("inputs", {})
        if not isinstance(inputs, dict):
            return ["inputs has to be a table: { name = \"node\" }"]
        for name, value in inputs.items():
            if name not in by_name:
                out.append(f"unknown input: {name}")
                continue
            links = value if isinstance(value, list) else [value]
            if not all(isinstance(x, str) for x in links):
                out.append(f"input {name}: a node's id, or a list of them, is needed")
                continue
            if len(links) > 1 and not by_name[name].many:
                out.append(f"input {name} takes one node, not {len(links)}")
            out += [f"input {name}: {bad}" for x in links if (bad := self._link_problem(x, by_name[name]))]
        for i in kind.inputs:
            if i.required and not self.feeding(node_id, i.name):
                muted = [self.label(split(x)[0]) for x in self.links(node_id).get(i.name, [])]
                shown = i.name.replace("_", " ")
                out.append(f"input {shown} is not connected" if not muted else f"input {shown}: {', '.join(muted)} is muted")
        return out

    def _link_problem(self, link, wanted):
        source, socket = split(link)
        if source not in self.ids:
            return f"there is no node {source!r}"
        if not self.kind(source):
            return f"{source} is of an unknown type"
        made = self.out(link)
        if not made:
            return f"{source} has no output {socket or ''}".rstrip()
        if made.type == SAME:                              # a filter with nothing in it yet
            first = self.kind(source).inputs[0]
            return "" if any(wanted.takes(t) for t in (first.type, *first.accepts)) else f"{source} gives {first.type}, {wanted.type} is needed"
        return "" if wanted.takes(made.type) else f"{source} gives {made.type}, {' or '.join((wanted.type, *wanted.accepts))} is needed"

    def unreadable(self):
        """Why it can't be told which source files this project uses; "" if it can."""
        for i in self.ids:
            kind = self.kind(i)
            if not kind:
                return f"{i} is of an unknown type"
            for o in kind.outputs:
                path = self.interim / i / o.file
                if o.type.startswith("dataset.") and path.exists() and _read_json(path) is None:
                    return f"{i}: {path.name} can't be read"
        return ""

    # ---------------------------------------------------------------- what its nodes get
    def path(self, link):
        """The file a link stands for."""
        return self.interim / split(link)[0] / self.out(link).file

    def ctx(self, node_id):
        kind = self.kind(node_id)
        inputs = {}
        for i in kind.inputs:
            paths = [str(self.path(x)) for x in self.feeding(node_id, i.name) if self.out(x)]
            if i.many or paths:
                inputs[i.name] = paths if i.many else paths[0]
        return Ctx(self.folder, node_id, self.settings(node_id), inputs, self.frame, self.interim, self)

    def frame(self):
        """The map on the print, from the results of the Border node and of the two that go into it."""
        node_id = self.frames()[0]
        ctx = self.ctx(node_id)
        out = next(o for o in self.kind(node_id).outputs if o.type == "frame")
        page = SimpleNamespace(**ctx.json("print"), rim_mm=0.0, raise_mm=0.0)
        self.kind(node_id).page(ctx, page)
        return Frame(ctx.out(out.file), ctx.json("outline")["crs"], page)

    def crs(self):
        """The map's projection as text, from what a Region node made; None before that."""
        for i in self.ids:
            kind = self.kind(i)
            for o in kind.outputs if kind and not self.muted(i) else ():
                if o.type == "outline" and (found := _read_json(self.interim / i / o.file)):
                    return found.get("crs")
        return None

    def plans(self):
        """[(path, its sources and tiles)] of all dataset nodes that have found theirs, muted and unconnected ones, too."""
        found = [self.interim / i / o.file for i in self.ids if (k := self.kind(i)) for o in k.outputs if o.type.startswith("dataset.")]
        return [(path, plan) for path in found if (plan := _read_json(path)) is not None]

    def listing(self):
        """The sources its nodes know themselves, as the text of a SOURCES.md; each once."""
        texts = []
        for i in self.ids:
            kind = self.kind(i)
            wrong = kind is None or any(settings.problem(s, self.raw(i).get(s.key, s.default)) for s in kind.settings)
            texts.append("" if wrong else kind.listing(self.ctx(i)).strip())
        return "\n\n".join(t for t in dict.fromkeys(texts) if t) + "\n"

    # ---------------------------------------------------------------- changing it
    def add(self, kind, node_id=None, /, at=None, fresh=True, **values):
        """A new node of this type; returns its id. values: its settings; fresh=False: a copy of another node, without what a new one starts with."""
        if kind not in REGISTRY:
            raise GraphError(f"unknown node type: {kind!r}")
        cls, taken = REGISTRY[kind], {i.lower() for i in (*self.ids, *self.groups)}
        if any(o.type == "frame" for o in cls.outputs) and self.frames():
            raise GraphError(self._second_frame(cls))
        if node_id is None:
            node_id = next(i for n in range(1, len(taken) + 2) if (i := kind if n == 1 else f"{kind}_{n}") not in taken)
        elif bad := id_problem(node_id):
            raise GraphError(bad)
        elif node_id.lower() in taken:
            raise GraphError(f"there is a {'node' if node_id.lower() in {i.lower() for i in self.ids} else 'group'} {node_id} already")
        if "nodes" not in self.doc:
            self.doc["nodes"] = tomlkit.table(is_super_table=True)
        table = tomlkit.table()
        table["type"] = kind
        table.add(tomlkit.nl())
        self.doc["nodes"][node_id] = table
        self._forget()
        if fresh:
            self._prefill(node_id)
        for key, value in values.items():
            self.set(node_id, key, value)
        if at is not None:
            self.move(node_id, *at)
        return node_id

    def _prefill(self, node_id, connected=None):
        for key, value in self.kind(node_id).prefill(self, node_id, connected).items():
            self.set(node_id, key, value)

    def remove(self, node_id):
        """Take a node out, and the links from it. Its results stay on disk."""
        self._must_be(node_id)
        self.leave_group(node_id)
        for other in self.ids:
            for name, links in self.links(other).items():
                left = [x for x in links if split(x)[0] != node_id]
                if other != node_id and left != links:
                    self._write_links(other, name, left)
        del self.doc["nodes"][node_id]
        self._forget()
        if node_id in self.doc.get("swapped", {}):
            del self.doc["swapped"][node_id]
        if node_id in self.doc.get("view", {}):
            del self.doc["view"][node_id]

    def targets(self, node_id, name):
        """The inputs a noodle to this socket goes to: [(node_id, name)], or, for a socket of a collapsed group (see sockets), the inputs behind it."""
        if node_id in self.groups and node_id not in self.ids:
            return next((t for s, *_, t in self.sockets(node_id)[0] if s == name), [])
        return [(node_id, name)]

    def refusal(self, link, node_id, name):
        """Why this noodle can't be; "" if it can. node_id may be a group's, name one of its sockets."""
        if node_id in self.groups and node_id not in self.ids:
            found = self.targets(node_id, name)
            return next((bad for t in found if (bad := self.refusal(link, *t))), "" if found else f"{node_id} has no input {name}")
        source = split(link)[0]
        wanted = next((i for i in (self.kind(node_id).inputs if self.kind(node_id) else ()) if i.name == name), None)
        if not wanted:
            return f"{node_id} has no input {name}"
        if bad := self._link_problem(link, wanted):
            return bad
        if source == node_id or node_id in self.before(source, muting=False):
            return f"that would be a loop, {source} already depends on {node_id}"
        return ""

    def connect(self, link, node_id, name, index=None):
        """A noodle from `link` (a node's id, or node.socket) to an input. An input that takes one node: instead of what was there. index: its place
        in a list. To a socket of a collapsed group: to every input behind it."""
        if node_id in self.groups and node_id not in self.ids:
            if bad := self.refusal(link, node_id, name):
                raise GraphError(f"can't connect {link} to {name} of {self.group_label(node_id)}: {bad}")
            for target in self.targets(node_id, name):
                self.connect(link, *target)
            return
        self._must_be(node_id)
        if bad := self.refusal(link, node_id, name):
            raise GraphError(f"can't connect {link} to {name} of {node_id}: {bad}")
        wanted = next(i for i in self.kind(node_id).inputs if i.name == name)
        links = [x for x in self.links(node_id).get(name, []) if x != link] if wanted.many else []
        links.insert(len(links) if index is None else index, link)
        self._write_links(node_id, name, links)
        self._prefill(node_id, name)

    def disconnect(self, link, node_id, name):
        self._must_be(node_id)
        self._write_links(node_id, name, [x for x in self.links(node_id).get(name, []) if x != link])

    def set(self, node_id, key, value):
        """A setting, or label, keep or muted. The default isn't written."""
        self._must_be(node_id)
        kind, node = self.kind(node_id), self.doc["nodes"][node_id]
        setting = next((s for s in (kind.settings if kind else ()) if s.key == key), None)
        if setting:
            default = setting.default
            kind.before_set(self, node_id, key, value)
        elif key in ("label", "keep", "muted"):
            default = {"label": "", "keep": kind.keep if kind else None, "muted": False}[key]
        else:
            raise GraphError(f"{node_id} has no setting {key}")
        self._write(node, key, value, default)

    def note(self, node_id, key, value):
        """One of the notes of its type (Node.notes); "" = none."""
        self._write(self.doc["nodes"][node_id], key, value, "")

    def _write(self, node, key, value, default):
        if value == default:
            node.pop(key, None)
        elif key in node:
            node[key] = value
        else:
            insert_key(node, key, value)
        self._forget()

    def swaps(self, node_id):
        """The node types this one can be replaced with (swap)."""
        old = self.kind(node_id)

        def frames(k):
            return any(o.type == "frame" for o in k.outputs)
        same = lambda k: [(i.name, i.type) for i in k.inputs]
        return [k for k in REGISTRY.values() if k.type != old.type and frames(k) and same(k) == same(old)] if old and frames(old) else []

    def swap(self, node_id, kind):
        """The node that makes the frame becomes one of another type: same id, inputs and name. Its settings are kept ([swapped]) and come back when it is
        swapped back; so do those of other nodes set to suit the new type (Node.suits)."""
        self._must_be(node_id)
        old, new, node = self.kind(node_id), REGISTRY.get(kind), self.doc["nodes"][node_id]
        if new not in self.swaps(node_id):
            raise GraphError(f"{node_id} can't be replaced with {new.label if new else kind}")
        kept = self.doc.get("swapped", {}).get(node_id, {})
        kept = kept.unwrap() if hasattr(kept, "unwrap") else dict(kept)
        for other in kept.pop("suited", []):                       # as they were before the old type came
            if other in self.ids and (k := self.kind(other)):
                for key, value in old.suits.get(k.type, {}).items():
                    if self.settings(other).get(key) == value:
                        self.set(other, key, next(s.default for s in k.settings if s.key == key))
        kept[old.type] = {k: v for k, v in self.raw(node_id).items() if k not in OWN_KEYS}
        for key in kept[old.type]:
            node.pop(key)
        node["type"] = kind
        back = kept.pop(kind, None)
        for key, value in (back or {}).items():
            insert_key(node, key, value)
        self._forget()
        if back is None:
            self._prefill(node_id)
        suited = []
        for other in self.ids:
            k = self.kind(other)
            for key, value in new.suits.get(k.type, {}).items() if k else ():
                if key not in self.raw(other):
                    self.set(other, key, value)
                    suited.append(other)
        if suited:
            kept["suited"] = suited
        if "swapped" not in self.doc:
            self.doc["swapped"] = tomlkit.table(is_super_table=True)
        table = tomlkit.table()
        for key, value in sorted(kept.items(), key=lambda kv: isinstance(kv[1], dict)):
            if value:
                table[key] = value
        self.doc["swapped"][node_id] = table

    def move(self, node_id, x, y):
        """A node's box, or a collapsed group's."""
        if node_id not in self.groups:
            self._must_be(node_id)
        if "view" not in self.doc:
            self.doc["view"] = tomlkit.table()
        self.doc["view"][node_id] = [round(x), round(y)]

    def _must_be(self, node_id):
        if node_id not in self.ids:
            raise GraphError(f"there is no node {node_id!r}")

    def _write_links(self, node_id, name, links):
        node, kind = self.doc["nodes"][node_id], self.kind(node_id)
        many = any(i.name == name and i.many for i in kind.inputs) if kind else len(links) != 1
        inputs = dict(self.raw(node_id).get("inputs") or {})
        if links:
            inputs[name] = links if many else links[0]
        else:
            inputs.pop(name, None)
        table = tomlkit.inline_table()
        table.update(inputs)
        if not inputs:
            node.pop("inputs", None)
        elif "inputs" in node:
            node["inputs"] = table
        else:
            insert_key(node, "inputs", table)
        self._forget()


def _rename_inputs(node):
    """Inputs under an old name (Node.was) get the new one; saved like that with the next change."""
    cls, inputs = REGISTRY.get(node.get("type")), node.get("inputs")
    old = {o: n for n, o in (cls.was if cls else {}).items()}
    if not isinstance(inputs, dict) or not any(k in old and old[k] not in inputs for k in inputs):
        return
    text = inputs.as_string() if hasattr(inputs, "as_string") else ""
    for k in inputs:
        if k in old and old[k] not in inputs:                       # the key's own text, so the line keeps its look
            text = re.sub(rf'(^|[{{,]\s*)("?){re.escape(k)}\2(\s*=)', rf"\g<1>{old[k]}\3", text, count=1)
    try:
        node["inputs"] = tomlkit.parse(f"x = {text}")["x"]
    except TOMLKitError:
        table = tomlkit.inline_table()
        table.update({old[k] if k in old and old[k] not in inputs else k: v for k, v in inputs.items()})
        node["inputs"] = table


def _read_json(path):
    try:
        found = json.loads(Path(path).read_text(encoding="utf-8"))
        return found if isinstance(found, dict) else None
    except (OSError, ValueError):
        return None


def is_project(folder):
    return (Path(folder) / FILE).is_file()


assert nodes                       # importing the package is what fills REGISTRY

if __name__ == "__main__":
    from tiler.core.runner import main
    main()
