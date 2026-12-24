"""The Graph tab: a node project on a canvas, with a side panel for the picked node, a map of what it made, and the runs.

Every change is saved at once and can be undone. What is allowed, what is wrong and what is up to date the core says: Graph right away, and
`python -m tiler.core.graph <folder> --status` a moment later; until then, and during a run, what depends on a change counts as out of date
(Graph.behind). A run is the same command, in a process of its own; it works on the graph as it was
when the run started, so the graph can be changed meanwhile."""
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QProcess, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QCheckBox, QFrame, QHBoxLayout, QLabel, QMenu, QPlainTextEdit,
                               QPushButton, QScrollArea, QSplitter, QStackedWidget, QTextBrowser, QVBoxLayout, QWidget)

from tiler.core.graph import FILE, Graph, GraphError, split
from tiler.core.nodes.cover import fill_classes
from tiler.core.take_in import take_in
from tiler.core.templates import insert_group, own_templates, save_template, templates_in
from tiler.ui.by_hand import DownloadsWatch
from tiler.ui.canvas import PACE, TEMPLATE, Canvas, fitting
from tiler.ui.frame_page import FramePage
from tiler.ui.node_map import NodeMap, Picture
from tiler.ui.node_panel import GroupPanel, NodePanel
from tiler.ui.open_file import open_file
from tiler.ui.process import CoreProcess
from tiler.ui.fields import add_text, capital
from tiler.ui.map_view import _stamp
from tiler.ui.tiles_page import TilesPage

TOGETHER_S = 1.5                                       # changes of one field that follow each other this fast are one step for Undo
CHECK_AFTER_MS = 400                                   # after a change: while someone types, not after every letter
STEPS = 200                                            # to undo


class GraphProcess(CoreProcess):
    module = "tiler.core.graph"
    mode = QProcess.OpenModeFlag.ReadWrite                          # written to: a node to stop


class GraphProject:
    """An open node project, as far as the main window cares. There is never anything to save."""
    modified = False

    def __init__(self, folder):
        self.folder = Path(folder).resolve()
        self.name = self.folder.name


SNAP_KEY = "snap_to_grid"


class GraphTab(QWidget):
    ran = Signal()                                                  # a run ended, or was stopped

    def __init__(self, window):
        super().__init__()
        self.window_, self.graph = window, None
        self.status, self.problems = {}, {}                         # {id: what the core reported}, {id: [what is wrong, known at once]}
        self.trouble = {}                                           # {id: {"text", "seen"}} of nodes that failed, until something about them changes
        self._undo, self._redo, self._last = [], [], (None, 0.0)    # texts of the graph; (what the last change was, when)
        self._check, self._run_, self._todo, self._stale = None, None, None, True
        self._checked, self._late = None, set()                     # Graph.wiring() that the states in status are about; ids that later changes put out of date
        self._look, self._looked = None, {}                         # the process that asks for the state of each tile; {node: what it was asked about}
        self._page = 0                                              # (file, its stamp) of the text on screen
        self._queue, self._doing, self._labels = [], {}, {}         # ids of the run still to come; {id: (text, share)} of those running
        self._seen_files = None
        self.watch = DownloadsWatch(self)
        self.watch.taken.connect(self._took)
        self._soon = QTimer(self, singleShot=True, interval=CHECK_AFTER_MS)
        self._soon.timeout.connect(self.check)

        self.canvas, self.map, self.text = Canvas(), NodeMap(), QTextBrowser(openExternalLinks=True)
        self.tiles = TilesPage(window, lambda: not self.running)
        self.tiles.build.connect(lambda node, tags, again: self.run(node, tiles=tags, again=again))
        self.below = QStackedWidget()                               # what the picked node made: on a map, tile by tile, or as text
        self.frame = FramePage()
        self.frame.apply_.connect(self._apply)
        self.frame.run.connect(self.run)
        self.frame.recentre.connect(self._recentre)
        self.frame.may_centre.connect(self._show_centre)
        for page in (self.map, self.tiles, self.text, self.frame):
            self.below.addWidget(page)
        self.buttons, bar = {}, QHBoxLayout()
        for name, text, tip, action, gap in (
                ("add", "Add node", "Tab, or right-click on the canvas", self._add_from_button, True),
                ("all", "Run all", "Everything out of date", self.run, False),
                ("stop", "Stop all", "Finished nodes are kept", self.stop_clicked, True), ("undo", "Undo", "Ctrl+Z", self.undo, False),
                ("redo", "Redo", "Ctrl+Y", self.redo, True), ("fit", "Zoom to fit", "F", self.canvas.fit, False)):
            button = self.buttons[name] = QPushButton(text)
            button.setToolTip(tip)
            button.clicked.connect(lambda _=False, action=action: action())
            bar.addWidget(button)
            if gap:
                bar.addSpacing(12)
        self.snap = QCheckBox("Snap to grid")
        self.snap.setToolTip("Ctrl while dragging: the opposite")
        self.snap.toggled.connect(self._set_snap)
        self.snap.setChecked(window.settings.value(SNAP_KEY, True, type=bool))
        self._set_snap(self.snap.isChecked())
        bar.addSpacing(12)
        bar.addWidget(self.snap)
        self.note = QLabel()
        bar.addSpacing(8)
        bar.addWidget(self.note, 1)
        folder = self.buttons["folder"] = QPushButton("Project folder")
        folder.setToolTip("Open the project's folder")
        folder.clicked.connect(window.show_folder)
        bar.addWidget(folder)

        for keys, action in ((QKeySequence.StandardKey.Undo, self.undo), (QKeySequence.StandardKey.Redo, self.redo), ("Ctrl+Shift+Z", self.redo)):
            if isinstance(keys, str) and QKeySequence(keys) in QKeySequence.keyBindings(QKeySequence.StandardKey.Redo):
                continue                                            # the same keys twice would do nothing
            shortcut = QShortcut(self)
            shortcut.setKeys(keys)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(action)

        self.panel, self.side = None, QScrollArea()
        self.side.setWidgetResizable(True)
        self.side.setFrameShape(QFrame.Shape.NoFrame)
        self.log = QPlainTextEdit(readOnly=True, maximumBlockCount=10_000)
        self.log.setPlaceholderText("Log")
        left, right, split_ = QSplitter(Qt.Orientation.Vertical), QSplitter(Qt.Orientation.Vertical), QSplitter(Qt.Orientation.Horizontal)
        for splitter, parts, sizes in ((left, (self.side, self.log), (70, 30)), (right, (self.canvas, self.below), (55, 45)),        # %
                                       (split_, (left, right), (22, 78))):
            for i, part in enumerate(parts):
                splitter.addWidget(part)
                splitter.setStretchFactor(i, sizes[i])              # at most 255: Qt cuts off what is above
            splitter.setSizes([100 * s for s in sizes])
            splitter.setChildrenCollapsible(False)
        column = QVBoxLayout(self)
        column.addLayout(bar)
        column.addWidget(split_, 1)

        c = self.canvas
        c.selected.connect(self._picked)
        c.moved.connect(self._moved)
        c.connect_.connect(self._connect)
        c.disconnect_.connect(lambda link, node, name: self.change(lambda g: g.disconnect(link, node, name)))
        c.add.connect(self.add)
        c.remove.connect(self.remove)
        c.menu.connect(self._node_menu)
        c.toggle.connect(self.toggle_group)
        c.group_.connect(self.group)
        c.own_groups = self._own_groups
        self._show_running()

    # ---------------------------------------------------------------- project
    def show_project(self, project):
        """Raises GraphError if its file can't be read; then what was open stays."""
        graph = Graph.load(project.folder) if project else None
        self.stop()
        self.graph, self.status, self.trouble, self._stale = graph, {}, {}, True
        self._checked, self._late = None, set()
        self._undo, self._redo, self._last, self._seen_files = [], [], (None, 0.0), None
        self.watch.want(None, [])
        self.log.clear()
        self.canvas.fitted, self.canvas.picked = True, graph.ids[:1] if graph else []
        self.map.view.fitted = True
        self.tiles.clear()
        self._looked = {}
        self._show_graph()
        self._show_panel()
        if self.isVisible() and graph:
            self.check()

    def _show_graph(self):
        """After any change: the canvas, and what is wrong with the nodes."""
        self.problems = {i: self.graph.problems(i) for i in self.graph.ids} if self.graph else {}
        for known in (self.status, self.trouble):
            for i in [i for i in known if i not in self.problems]:
                del known[i]
        self._late = self.graph.behind(self._checked) if self.graph and self._checked is not None else set()
        self.canvas.show_graph(self.graph)
        self._show_states()

    # ---------------------------------------------------------------- changing it
    def change(self, act, together=None, check=True, panel=True):
        """act(graph) changes it; saved at once. True if it did. together: a name for changes that are one step for Undo when they follow each
        other quickly; check=False: nothing can be out of date by it; panel=False: the panel shows it already."""
        before = self.graph.text
        try:
            act(self.graph)
        except GraphError as e:
            self.graph = self._from_text(before)
            self.canvas.refuse(capital(str(e)))
            return False
        if self.graph.text == before:
            return False
        name, when = self._last
        if together is None or together != name or time.monotonic() - when > TOGETHER_S or not self._undo:
            self._undo = [*self._undo[1 - STEPS:], before]
        self._redo, self._last = [], (together, time.monotonic())
        self._changed(check, panel)
        return True

    def _from_text(self, text):
        graph = Graph(self.graph.folder, text)
        graph.saved = self.graph.saved                              # what is in the file, for its line ends
        return graph

    def _changed(self, check=True, panel=True):
        self.canvas.fitted = False
        self._save()
        self._show_graph()
        if panel:
            self._show_panel()
        if check:
            self._stale = True
            self._soon.start()
        self._show_running()

    def _save(self):
        try:
            self.graph.save()
        except GraphError as e:
            self.window_.error("Can't save project", str(e))

    def _step(self, back, forth):
        if back and self.graph:
            forth.append(self.graph.text)
            self.graph, self._last = self._from_text(back.pop()), (None, 0.0)
            self._changed()

    def undo(self):
        self._step(self._undo, self._redo)

    def redo(self):
        self._step(self._redo, self._undo)

    def _moved(self, places):
        """With the first move all nodes get a place in the file: else the others would be laid out anew around this one."""
        def act(g):
            for i, node in self.canvas.nodes.items():
                if i in places or g.position(i) is None:
                    g.move(i, *places.get(i, (node.pos().x(), node.pos().y())))
        self.change(act, check=False, panel=False)

    def _connect(self, link, node, name, pulled):
        def act(g):
            if pulled:                                              # moved from another input
                g.disconnect(*pulled)
            g.connect(link, node, name)
        self.change(act)

    def _set_snap(self, on):
        self.canvas.snap = on
        self.window_.settings.setValue(SNAP_KEY, on)

    def _add_from_button(self):
        button = self.buttons["add"]
        middle = self.canvas.mapToScene(self.canvas.viewport().rect().center())
        self.canvas.ask_add(button.mapToGlobal(button.rect().bottomLeft()), middle)

    def add(self, kind, at, end=None):
        """A new node; end: (node, socket, is it an output) it is connected to. kind "template:<folder>": a group template of one's own."""
        if kind.startswith(TEMPLATE):
            return self._insert_group(kind.removeprefix(TEMPLATE), at)
        made = []
        box = self.canvas.nodes.get(end[0]) if end else None
        if end and end[0] in self.graph.groups and end[2]:          # out of a collapsed group: out of the node inside it
            other, socket = split(box.links_out[end[1]])
            end = (other, socket or self.graph.kind(other).outputs[0].name, True)

        def act(g):
            made.append(g.add(kind, at=at))
            if end and end[0] in g.groups:                          # into a collapsed group: into every node there that the socket stands for
                wanted = next(s for s in box.inputs if s.name == end[1])
                mine = g.kind(made[0])
                for key, value in mine.start_with(wanted.type).items():
                    g.set(made[0], key, value)
                mine = g.kind(made[0])
                name = fitting(mine, wanted.type, False)
                g.connect(made[0] if mine.outputs[0].name == name else f"{made[0]}.{name}", end[0], end[1])
            elif end:
                other, socket, is_output = end
                if is_output:
                    wanted = next(s.type for s in g.outputs(other) if s.name == socket)
                    name = fitting(g.kind(made[0]), wanted, True)
                    g.connect(f"{other}.{socket}" if g.kind(other).outputs[0].name != socket else other, made[0], name)
                else:
                    wanted = next(s for s in g.kind(other).inputs if s.name == socket)
                    for key, value in g.kind(made[0]).start_with(wanted.type).items():      # a node that can give several things: this one
                        g.set(made[0], key, value)
                    mine = g.kind(made[0])
                    name = next(n for t in (wanted.type, *wanted.accepts) if (n := fitting(mine, t, False)))
                    g.connect(made[0] if mine.outputs[0].name == name else f"{made[0]}.{name}", other, socket)
        if self.change(act):
            self.canvas.pick(made)
            self.canvas.setFocus()

    def remove(self, ids):
        """Nodes; a group id stands for all its nodes."""
        def act(g):
            for i in dict.fromkeys(m for i in ids for m in (g.members(i) if i in g.groups else [i])):
                g.remove(i)
        self.change(act)

    # ---------------------------------------------------------------- groups: only how nodes are shown; nothing goes out of date by them
    def group(self, ids):
        ids = [i for i in ids if i in self.graph.ids]
        if not ids:
            return
        made = []
        if self.change(lambda g: made.append(g.group(ids)), check=False):
            self.canvas.pick(made)

    def ungroup(self, group_id):
        members = self.graph.members(group_id)
        if self.change(lambda g: g.ungroup(group_id), check=False):
            self.canvas.pick(members)

    def toggle_group(self, group_id):
        if group_id in self.graph.groups:
            self.change(lambda g: g.set_group(group_id, "open", not g.is_open(group_id)), check=False)

    def leave_group(self, ids):
        def act(g):
            for i in ids:
                g.leave_group(i)
        self.change(act, check=False)

    def _set_group(self, group_id, key, value):
        self.change(lambda g: g.set_group(group_id, key, value), together=(group_id, key), check=False, panel=key == "open")

    def _show_member(self, node):
        """A node of a group, from the group's panel: the group opens if it is collapsed."""
        group_id = self.graph.group_of(node)
        if group_id and not self.graph.is_open(group_id):
            self.change(lambda g: g.set_group(group_id, "open", True), check=False, panel=False)
        self.canvas.pick([node])

    def _set(self, node, key, value):
        before = self._outputs(node)
        self.change(lambda g: g.set(node, key, value), together=(node, key), check=key != "label", panel=False)
        if key == "classes" and value is None:
            self._fill()
        if self._outputs(node) != before:                           # a File node of another kind: other buttons. Not now: it is that panel's field that calls
            QTimer.singleShot(0, self._show_panel)

    def _fill(self):
        """Classes the data's provider gives, written into the layers without any. No step for Undo: it would be done again at once."""
        before = self.graph.wiring() if self.graph and self._checked is not None else {}
        if self.graph and (filled := fill_classes(self.graph)):
            self._save()
            if before:                                              # puts nothing out of date
                now = self.graph.wiring()
                self._checked |= {i: now[i] for i in filled if self._checked.get(i) == before[i]}
            if self.panel and self.panel.id in filled:
                QTimer.singleShot(0, self._show_panel)              # not now: it may be that panel's field that calls

    def _apply(self, node, values):
        """Several settings of a node, one step for Undo."""
        def act(g):
            for key, value in values.items():
                g.set(node, key, value)
        self.change(act)

    def _recentre(self, values, region):
        """Settings of several nodes, one step for Undo; then the region runs again, so the map shows it."""
        def act(g):
            for node, found in values.items():
                for key, value in found.items():
                    g.set(node, key, value)
        if self.change(act):
            self.run(region)

    def _show_centre(self, on):
        if button := getattr(self.panel, "centre_button", None):
            button.setEnabled(on)

    def swap(self, node, kind):
        """The node that makes the frame replaced with one of the other type."""
        self.change(lambda g: g.swap(node, kind))

    def _outputs(self, node):
        kind = self.graph.kind(node)
        return [o.file for o in kind.outputs] if kind else []

    def _order(self, node, name, links):
        def act(g):
            for x in links:                                         # to the end, one after the other
                g.connect(x, node, name)
        self.change(act)

    def _node_menu(self, node, place):
        menu = QMenu(self)
        ids, state = list(self.canvas.picked), self._state(node)[0]
        one = len(ids) == 1
        g = self.graph
        if node in g.groups:
            menu.addAction("Collapse" if g.is_open(node) else "Open", lambda: self.toggle_group(node))
            menu.addAction("Ungroup", lambda: self.ungroup(node))
            menu.addAction("Save as template...", lambda: self.save_group(node))
            menu.addSeparator()
            menu.addAction("Delete nodes", lambda: self.remove([node]))
            menu.popup(place)
            return
        if one:
            run = menu.addAction("Rerun" if state == "current" else "Run to here", self.run_picked)
            run.setEnabled(not self.running and state not in ("problem", "off"))
            menu.addAction("Stop", lambda: self.stop_node(node)).setEnabled(state in ("running", "queued"))
            for kind in g.swaps(node):
                menu.addAction(f"Replace with {kind.label}", lambda kind=kind.type: self.swap(node, kind))
            menu.addSeparator()
        nodes = [i for i in ids if i in g.ids]
        group = menu.addAction("Group", lambda: self.group(nodes))
        group.setShortcut(QKeySequence("Ctrl+G"))
        group.setEnabled(bool(nodes) and not any(g.group_of(i) for i in nodes))
        if any(g.group_of(i) for i in nodes):
            menu.addAction("Remove from group", lambda: self.leave_group(nodes))
        menu.addSeparator()
        menu.addAction("Delete", lambda: self.remove(ids))
        menu.popup(place)

    def save_group(self, group_id):
        self.save_as_template(group_id)

    @property
    def templates_folder(self):
        return templates_in(self.window_.projects_folder)

    def save_as_template(self, group_id=None):
        """The project, or a group of it, as a template of one's own; asks its name (one that is taken: replace?)."""
        if not self.graph:
            return
        kind = "group" if group_id else "project"
        answer = self.window_.ask_template(kind, self.graph.group_label(group_id) if group_id else self.graph.folder.name)
        if not answer:
            return
        name, about = answer
        folder, replace = self.templates_folder, False
        if any(t.folder.name.casefold() == name.casefold() for t in own_templates(folder)):
            if not self.window_.ask(f"Template {name} exists.", "Replace it?", "Replace"):
                return
            replace = True
        try:
            save_template(self.graph, folder, name, about, group_id, replace)
        except GraphError as e:
            self.window_.error("Can't save template", capital(str(e)))
            return
        self._say(f"Saved as template: {name} ({folder / name}).\n")

    def _own_groups(self):
        """The group templates of one's own, for the Add menu: [(name, about, folder)]."""
        return [(t.name, t.about, str(t.folder)) for t in own_templates(self.templates_folder, "group")]

    def _insert_group(self, folder, at):
        made = []
        template = next((t for t in own_templates(self.templates_folder, "group") if str(t.folder) == folder), None)
        if template and self.change(lambda g: made.append(insert_group(g, template, at))):
            self.canvas.pick(made)
            self.canvas.setFocus()

    # ---------------------------------------------------------------- what is on screen
    @property
    def picked(self):
        """The one picked node, else None."""
        return self.canvas.picked[0] if len(self.canvas.picked) == 1 else None

    def _picked(self):
        self._show_panel()
        self._show_map()
        self._show_running()
        self._look_at_tiles()

    def _show_panel(self):
        bar = self.side.verticalScrollBar().value() if self.panel and self.panel.id == self.picked else 0
        if self.graph and self.picked in self.graph.ids:
            self.panel = p = NodePanel(self.graph, self.picked)
            p.changed.connect(lambda key, value, i=p.id: self._set(i, key, value))
            p.run.connect(lambda find: self.run_picked(find))
            p.open_.connect(self._open)
            p.stop.connect(lambda i=p.id: self.stop_node(i))
            p.order.connect(lambda name, links, i=p.id: self._order(i, name, links))
            p.dropped.connect(self._take)
            p.centre.connect(self.frame.centre)
            self._show_centre(self.frame.can_centre)
            self.side.setWidget(p)
            self._show_panel_state()
            self.side.verticalScrollBar().setValue(bar)
        elif self.graph and self.picked in self.graph.groups:
            self.panel = p = GroupPanel(self.graph, self.picked)
            p.changed.connect(lambda key, value, i=p.id: self._set_group(i, key, value))
            p.member.connect(self._show_member)
            p.ungroup.connect(lambda i=p.id: self.ungroup(i))
            p.save.connect(lambda i=p.id: self.save_group(i))
            self.side.setWidget(p)
            self._show_panel_state()
        else:
            self.panel = None
            several = len(self.canvas.picked)
            page = QLabel(f"{several} nodes selected" if several else "Select a node" if self.graph else "")
            page.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            page.setMargin(12)
            self.side.setWidget(page)

    def _state(self, i):
        """(state, text, share) of a node, as shown on it; of a group, worked out from its nodes."""
        if self.graph and i in self.graph.groups:
            return self._group_state(i)
        status = self.status.get(i)
        if i in self._doing:
            text, share = self._doing[i]
            return "running", f"Running: {text}" if text else "Running", share
        if i in self._queue:
            return "queued", "Queued", None
        if self.graph.muted(i):
            return "off", "Muted", None
        if self.problems.get(i):
            return "problem", "\n".join(capital(t) for t in self.problems[i]), None
        if i in self.trouble:
            return "problem", f"Error: {self.trouble[i]['text']}", None
        if status is None or status["state"] in ("problem", "off") and not status.get("by_hand") and self._stale:
            return "", "Checking...", None
        if i in self._late and status["state"] == "current":
            return "outdated", "Out of date", None
        return "waiting" if status.get("by_hand") else status["state"], capital(status["text"]), None

    def _group_state(self, group_id):
        """The worst of its nodes: a problem, then running, queued, not up to date; up to date only if all are."""
        states = [self._state(i) for i in self.graph.members(group_id)]
        n, kinds = len(states), [s for s, _, _ in states]
        for state, word in (("problem", "Problem"), ("running", "Running"), ("queued", "Queued")):
            if hits := [t for s, t, _ in states if s == state]:
                share = next((sh for s, _, sh in states if s == "running" and sh is not None), None) if state == "running" else None
                return state, f"{word}: {len(hits)} of {n}" if n > 1 else hits[0], share
        if "" in kinds:
            return "", "Checking...", None
        late = [s for s in kinds if s != "current" and s != "off"]
        if late:
            worst = next((s for s in ("waiting", "outdated", "new") if s in late), late[0])
            return worst, f"{len(late)} of {n} not up to date", None
        return "current", "Up to date", None

    def _show_states(self):
        for i in self.graph.ids if self.graph else ():
            state, text, share = self._state(i)
            self.canvas.say(i, state, text.replace("\n", "; "), share)
        self._show_group_states()
        self._show_panel_state()
        self._show_map()
        self._show_running()

    def _show_group_states(self):
        for i in self.graph.groups if self.graph else ():
            if i in self.canvas.nodes:
                state, text, share = self._state(i)
                self.canvas.say(i, state, text.replace("\n", "; "), share)

    def _show_panel_state(self):
        if isinstance(self.panel, GroupPanel) and self.graph and self.panel.id in self.graph.groups:
            self.panel.show_states(lambda i: self._state(i)[:2])
        elif self.panel and self.graph and self.panel.id in self.graph.ids:
            i = self.panel.id
            state, text, _ = self._state(i)
            self.panel.show_state(state, text, self.graph.interim / i, self.running, self.status.get(i, {}).get("by_hand") or [])

    def _show_text(self, path):
        """A page a node made. Only read again when it is another one: it would jump to the top."""
        there = (path, _stamp(path)) if path.is_file() else None
        if there != self._page:
            self._page = there
            self.text.setMarkdown(path.read_text(encoding="utf-8") if there else "No result yet")

    def _builds(self, i):
        kind = self.graph.kind(i) if self.graph and i in self.graph.ids else None
        return bool(kind) and kind.builds_tiles

    def _show_map(self):
        kind = self.graph.kind(self.picked) if self.graph and self.picked in self.graph.ids else None
        tiles, page = self._builds(self.picked), bool(kind and kind.pages)
        frame = bool(kind and kind.sizes_print)
        self.below.setCurrentWidget(self.tiles if tiles else self.text if page else self.frame if frame else self.map)
        if frame:
            self.frame.show_node(self.graph, self.picked, self.running or self._todo is not None)
        if tiles:
            self.tiles.show_node(self.graph, self.picked, self.running or self._todo is not None)
        if page:
            self._show_text(self.graph.interim / self.picked / kind.outputs[0].file)
        pictures, notes = [], {}
        shown = []                                                  # a group: what leaves it
        for i in self.canvas.picked if self.graph else ():
            shown += [split(link)[0] for _, link in self.graph.sockets(i)[1]] if i in self.graph.groups else [i]
        for i in dict.fromkeys(shown):
            kind = self.graph.kind(i)
            if not kind:
                continue
            state, text, _ = self._state(i)
            made = any((self.graph.interim / i / o.file).is_file() for o in kind.outputs)
            notes[i] = (self.graph.label(i), text if state in ("running", "queued") else "" if state == "current"
                        else ("out of date" if state else "") if made else "no result yet")
            if state not in ("running", "queued"):                  # a run is about to replace them
                ctx = self.graph.ctx(i)
                pictures += [Picture(i, self.graph.label(i), k, Path(path), ctx, kind) for k, path in kind.preview(ctx) if k not in ("tiles3d", "text")]
        self.map.show_nodes(pictures, self.graph.crs() if self.graph else None, notes)

    def _show_running(self):
        busy, there = self.running or self._todo is not None, self.graph is not None
        state = self._state(self.picked)[0] if there and self.picked in self.graph.ids else "problem"
        for name, on in (("add", there), ("all", there and not busy),
                         ("stop", busy), ("undo", bool(self._undo)), ("redo", bool(self._redo)), ("fit", there)):
            self.buttons[name].setEnabled(on)
        self.note.setText(f"{len(self._doing)} running, {len(self._queue)} queued" if self.running else "Checking..." if busy else "")

    def _say(self, text):
        add_text(self.log, text)

    def _open(self, file):
        path = self.graph.interim / self.panel.id / file
        if not open_file(path, self.window_.settings):
            self.window_.error("Can't open file", f"No program for {path}. File > Set QGIS path.")

    # ---------------------------------------------------------------- files got by hand
    def _want_files(self):
        self.watch.want(self.graph.folder if self.graph else None, sorted({p for s in self.status.values() for p in s.get("by_hand") or []}))

    def _take(self, paths):
        if self.graph:
            self._took(*take_in(self.graph.folder, paths))

    def _took(self, taken, problems):
        for path in taken:
            self._say(f"{path}: copied into sources\n")
        for text in problems:
            self._say(f"Rejected: {text}\n")
        if taken:
            self.refresh()

    # ---------------------------------------------------------------- what is up to date
    def refresh(self):
        self._stale = True
        if self.isVisible():
            self.check()

    def showEvent(self, event):
        super().showEvent(event)
        if self._stale and self.graph:
            self.check()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow() and self.isVisible() and self.graph:
            self.look_again()

    def look_again(self):
        """Back from another program: the graph may have been changed in a text editor, a result in QGIS."""
        try:
            found = Graph.load(self.graph.folder)
        except GraphError as e:
            self._say(f"{capital(str(e))}. The next change here overwrites it.\n")
        else:
            if found.saved != self.graph.saved:
                self._undo = [*self._undo[1 - STEPS:], self.graph.text]
                self._redo, self.graph, self._last = [], found, (None, 0.0)
                self._say(f"{FILE} changed on disk: read again. Undo brings back the previous graph.\n")
                self._show_graph()
                self._show_panel()
                self.refresh()
                return
        if self._seen_files is not None and not self.running and self._files() != self._seen_files:
            self.refresh()

    def _files(self):
        return {(i, o.file): _stamp(self.graph.interim / i / o.file) for i in self.graph.ids if (k := self.graph.kind(i)) for o in k.outputs}

    def check(self):
        """Ask the core for the state of every node, in a process of its own. A run ends with it anyway: during one it would open files that are
        about to be replaced."""
        self._soon.stop()
        if self.running or not self.graph:
            return
        self._end_check()
        self._end_look()
        self._stale = False
        self._seen_files = self._files()
        self._check = p = GraphProcess(self.graph.folder, ["--status"], self)
        p.event.connect(self._got_status)
        p.ended.connect(self._check_ended)
        p.start()
        self._show_running()

    def _end_check(self):
        if self._check:
            self._check.stop()
            self._check.deleteLater()
            self._check = None

    def _got_status(self, event):
        if event["event"] != "status" or self._stale:               # changed while it looked: this is about the graph before, and it looks again
            return
        self.status = {s["node"]: s for s in event["nodes"] if s["node"] in self.graph.ids}
        self._checked, self._late = self.graph.wiring(), set()
        for i, trouble in list(self.trouble.items()):
            now = [self.status.get(i, {}).get(k) for k in ("state", "text", "sig")]
            now += [self.status.get(d, {}).get("state") for d in self.graph.order() if d in self.graph.before(i)]
            if trouble.setdefault("seen", now) != now:              # as first seen after the error: now something about it is different
                del self.trouble[i]

    def _check_ended(self, ok):
        check, self._check = self._check, None
        todo, self._todo = self._todo, None
        if not ok:
            self._say(check.output.strip() + "\n")
        check.deleteLater()
        if self._stale and ok:                                      # changed while it looked
            self._todo = todo
            self.check()
            return
        self._fill()
        self._want_files()
        self._show_states()
        if todo and ok:
            self._start(*todo)
        self._look_at_tiles()

    def _look_at_tiles(self):
        """Ask for the state of each tile of the picked node, if it builds any and something has changed since the last time."""
        i = self.picked
        if not self._builds(i) or self.running or self._check or self._stale or self._look:
            return
        about = self.graph.text, repr(self.status), tuple(self._files().items())
        if self._looked.get(i) == about:
            return
        self._looked[i] = about
        self._look = p = GraphProcess(self.graph.folder, ["--status", "--to", i, "--tiles"], self)
        p.event.connect(lambda event: self.tiles.got_tiles(event) if event["event"] == "tiles" else None)
        p.ended.connect(self._look_ended)
        p.start()

    def _look_ended(self, ok):
        look, self._look = self._look, None
        if not ok:
            self._say(look.output.strip() + "\n")
        look.deleteLater()
        self._look_at_tiles()                                       # another node may have been picked meanwhile

    def _end_look(self):
        if self._look:
            self._look.stop()
            self._look.deleteLater()
            self._look, self._looked = None, {}

    # ---------------------------------------------------------------- run
    @property
    def running(self):
        return self._run_ is not None

    def run_picked(self, find=False):
        if self.picked:
            self.run(self.picked, find)

    def run(self, to=None, find=False, tiles=(), again=False):
        """Everything out of date, or a node and what goes into it (that one also if it is up to date). find: that node doesn't download. tiles: only
        these of the node's; again: also if they are up to date."""
        if not self.graph or self.running or self._todo is not None:
            return
        self._todo = (to, find, tiles, again)
        if self._stale or self._check or self._soon.isActive() or self._files() != self._seen_files:       # its answer says what has to run
            if self._stale or not self._check:
                self.check()
            self._show_running()
        else:
            todo, self._todo = self._todo, None
            self._start(*todo)

    def _start(self, to, find, tiles=(), again=False):
        g = self.graph
        if to is not None and to not in g.ids:
            return self._show_running()
        wanted = [i for i in g.order() if (to is None or i == to or i in g.before(to)) and not g.muted(i)]
        again = again or not tiles and to is not None and self.status[to]["state"] == "current"
        queue, replace = [], []
        for i in wanted:
            s, deps = self.status[i], g.deps(i)
            behind = any(d in queue for d in deps)
            if s["state"] == "problem" or not behind and s["state"] == "waiting":
                continue
            kept = s["edited"] and g.kind(i).editable and i != to
            if (behind or s["state"] != "current" or (again or tiles) and i == to or tiles and self._builds(i)) and not kept:      # an output's Build Tiles gets its picks
                queue.append(i)
                if s["edited"] and (s["state"] != "current" or i == to or not g.kind(i).editable):
                    replace.append(i)
        if replace and not self.window_.ask(f"{', '.join(g.label(i) for i in replace)}: hand-edited.", "Rerunning discards the edits.", "Overwrite"):
            return self._show_running()
        for i in wanted:
            if self.status[i]["state"] == "problem":
                self._say(f"{g.label(i)}: {self.status[i]['text']}\n")
        if not queue:
            self._say("Nothing to run.\n" if any(self.status[i]["state"] != "current" for i in wanted) else "All up to date.\n")
            return self._show_running()
        self._end_look()
        self._looked = {}                                           # asked again afterwards, also if it is stopped before anything is done
        self.tiles.view.stop()                                      # it reads files that are about to be replaced
        tab = self.window_.app_tab
        args = ["--listen", "--at-once", str(tab.stages.value()), "--downloads-at-once", str(tab.downloads.value()), "--workers", str(tab.tiles.value()),
                "--pace", str(PACE)]
        args += ["--to", to] if to is not None else []
        args += (["--again"] if again else []) + (["--find-only"] if find else []) + (["--overwrite-edits-of", *replace] if replace else []) + (["--tiles", *tiles] if tiles else [])
        self._queue, self._doing, self._labels = queue, {}, {i: g.label(i) for i in g.ids}
        for i in queue:
            self.trouble.pop(i, None)
        self._run_ = p = GraphProcess(g.folder, args, self)
        p.text.connect(self._say)                                   # not from a node: an error of the run itself
        p.event.connect(self._heard)
        p.ended.connect(self._run_ended)
        self._show_states()
        p.start()

    def _heard(self, event):
        i, label = event["node"], self._labels.get(event["node"], event["node"])
        if event["event"] == "text":
            if text := event["text"].strip():
                self._say(f"{label}: {text.removeprefix(f'{label}: ')}\n")
            return
        if event["event"] in ("progress", "step"):
            if i in self._doing:
                if event["event"] == "step":                        # the name of what it does now; how far it is can't be measured
                    self._doing[i] = (event["text"], None)
                else:
                    done, total = event["done"], event["total"]
                    share = done / total if total and done < total else None    # at the end something else follows that can't be measured
                    self._doing[i] = (event["label"] + (f", {100 * done // total}%" if share is not None else ""), share)
                if i in self.graph.ids:
                    state, text, share = self._state(i)
                    self.canvas.say(i, state, text, share)
                    self.map.say(i, text)
                    self._show_group_states()
                    self._show_panel_state()
            return
        if event["event"] == "tile":
            return self.tiles.told(i, event)
        if event["event"] != "node":
            return
        if event["state"] == "running":
            self._doing[i] = ("", None)
            self._queue = [q for q in self._queue if q != i]
            self.canvas.light(i)
        else:
            if i in self._doing:                                    # it was running: its glow goes; pings if it made something
                self.canvas.finished(i, ran=bool(event.get("ran")))
            self._doing.pop(i, None)
            self._queue = [q for q in self._queue if q != i]
            if i in self.graph.ids:
                if event["state"] == "error":
                    self.trouble[i] = {"text": event["text"]}
                    self._say(f"{label}: Error: {event['text']}\n")
                elif event["state"] == "stopped":
                    self.status[i] = {**self.status.get(i, {}), "state": "outdated", "text": "stopped", "edited": False}
                    self._say(f"{label}: Stopped.\n")
                elif event["state"] == "current":
                    self.status[i] = {**self.status.get(i, {}), "state": "current", "text": event["text"], "edited": False, "by_hand": []}
                    self._fill()
                else:
                    self.status[i] = {**self.status.get(i, {}), "state": "waiting", "text": event["text"], "edited": False}
        self._show_states()

    def _run_ended(self, ok):
        self._run_.deleteLater()
        self.canvas.dark()                                          # those it ended without a word about (stopped, crashed)
        self._run_, self._queue, self._doing = None, [], {}
        self._say("Done.\n\n" if ok else "Done, with errors (see log).\n\n" if self.trouble else "Done. Some nodes did not run.\n\n")
        self.check()
        self._show_states()
        self.ran.emit()

    def stop_node(self, i):
        """Only this one, running or queued: what needs it is left out, the rest of the run goes on."""
        if self.running and (i in self._doing or i in self._queue):
            self._run_.tell(f"stop {i}")

    def stop_clicked(self):
        was = self.running
        self.stop()
        if was:
            self._say("Stopped. Finished nodes are kept.\n\n")
        self.check()
        self._show_states()
        self.ran.emit()

    def stop(self):
        """End whatever runs, without a word."""
        self._soon.stop()
        self._end_check()
        self._end_look()
        self.tiles.view.stop()
        if self._run_:
            self._run_.stop()
            self._run_.deleteLater()
        self.canvas.dark()
        self._run_, self._todo, self._queue, self._doing = None, None, [], {}
        self._show_running()
