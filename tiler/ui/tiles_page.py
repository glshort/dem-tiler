"""What the Graph tab shows under the canvas for a node that builds tiles: Build Tiles (its meshes) or an output node (its files: tiles, connector keys
and layout), with their states, to pick what is built, and the one picked in the list as it will look (tile_view.py), before it is built."""
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QPushButton, QSplitter, QStyle, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from tiler.core.common import KEYS, LAYOUT
from tiler.core.config import FALLBACK_EXAG, PATH_KEYS, defaults
from tiler.ui.filaments import colours_of, in_order
from tiler.ui.node_map import LAYERS, LOOKS
from tiler.ui.fields import COLOURS, _dot, capital
from tiler.ui.map_view import _stamp
from tiler.ui.tile_view import NOT_READ, READ_FOR, TileProcess, TileView

SHEET_MM = defaults()["TEMPLATES_HEIGHT_MM"]                       # layout thickness where a node has none (Build Tiles: no layout)
TO_BUILD = ("new", "outdated", "refit", "failed")                   # states of tiles that a build does something for
DOTS = {**COLOURS, "empty": "", "unknown": "", "unavailable": "", "refit": COLOURS["outdated"], "failed": COLOURS["problem"]}
EXTRAS = KEYS, LAYOUT                                               # in the list after the tiles, in this order
TIPS = {KEYS: "Keys for the back of the tiles, on as many plates as needed. The layout's own keys are in its file",
        LAYOUT: "Flat wall templates, one plate per tile, holes and pockets cut through"}


def count_text(tags):
    """3 tiles + keys + layout"""
    n = sum(t not in EXTRAS for t in tags)
    return " + ".join(([f"{n} tile{'' if n == 1 else 's'}"] if n else []) + [{KEYS: "keys", LAYOUT: "layout"}[t] for t in EXTRAS if t in tags])


def builder(graph, node):
    """The Build Tiles node whose meshes a node shows: itself, or the one before an output node; None if not connected."""
    return node if graph.raw(node)["type"] == "build_tiles" else graph.source_of(node, "tiles")


def tile_colours(graph, node):
    """{material of a tile picture: (r, g, b)}: the filament in its slot now, run or not; a colour of the map's if the slicer template doesn't say."""
    filaments = colours_of(graph)
    if hasattr(kind := graph.kind(node), "colours"):                 # an output: its own template's or PrusaSlicer config's
        try:
            filaments = kind.colours(graph.ctx(node)) or filaments
        except (OSError, KeyError, ValueError, SystemExit):         # said at the node
            pass
    node = builder(graph, node) or node
    s = graph.settings(node)
    paint = graph.source_of(node, "paint")
    p = graph.settings(paint) if paint else {}
    sea = p.get("sea_filament"), LOOKS["outline"][0]
    slots = {"BAMBU_SEA_FILAMENT": sea, "LAND_BASE_FILAMENT": (p.get("land_filament"), LOOKS["mask"][0]),
             "UNMAPPED_FILAMENT": (p.get("unmapped_filament"), LAYERS["unmapped_land"][0]),
             "MARK_FILAMENT": (s.get("mark_filament"), "#808080") if s.get("mark_id") or s.get("mark_arrow") else sea}        # no marks: the back is plain
    for link in graph.feeding(paint, "layers") if paint else ():
        i = link.partition(".")[0]
        slots[i] = graph.settings(i).get("filament"), LAYERS.get(graph.raw(i)["type"], LOOKS["mask"])[0]
    out = {}
    for name, (slot, other) in slots.items():
        c = QColor(filaments[slot - 1] if isinstance(slot, int) and 0 < slot <= len(filaments) else other)
        out[name] = c.red(), c.green(), c.blue()
    return out


class GraphTileView(TileView):
    """The tile preview, for a node. What it reads are the results of the nodes before this one."""
    keys_name, waiting_text = "connector keys", "Nodes running: preview after they finish."

    def show_node(self, graph, node, look):
        """Another node, or the same one after a change: what is on screen stays then."""
        if self.project is None or (graph.folder, node) != (self.project.folder, self.project.node):
            self.show_project(SimpleNamespace(folder=graph.folder, node=node, graph=graph), look)
        self.project.graph, self.look = graph, look

    def _key(self, tag):
        return str(self.project.folder), self.project.node, tag

    def _state(self, tag):
        g, node = self.project.graph, self.project.node
        try:
            cfg = g.kind(node).config(g.ctx(node))
        except (OSError, KeyError, ValueError, SystemExit) as e:    # a node before it has to run first
            return str(e)
        left_out = (NOT_READ - READ_FOR.get(tag, set())) | {"PAINT", "CONFIG_PATH", "FILAMENTS"}
        values = {k: str(v) for k, v in vars(cfg).items() if k not in left_out}
        layers = [(la.key, la.path, la.in_unmapped) for la in cfg.PAINT]
        files = [*(getattr(cfg, k) for k in PATH_KEYS if getattr(cfg, k)), *(path for _, path, _ in layers)]
        return repr(sorted(values.items())), repr(layers), tuple(_stamp(Path(p)) for p in files)

    def _process(self, tag, out):
        return TileProcess(self.project.folder, ["--node", self.project.node, "--tile", tag, "--out", str(out)], self)


class TilesPage(QWidget):
    build = Signal(str, list, bool)                                 # node, its tiles to build, also those up to date

    def __init__(self, window, may_read):
        """may_read(): False while nodes are running, which replace the files."""
        super().__init__()
        self.window_, self.graph, self.node = window, None, None
        self.known = {}                                             # {node: {"tiles": {tag: {label, state, text, file, warnings}}, "problem", "heights"}}
        self.items, self._filling, self._busy, self._of = {}, False, False, None           # _of: the node whose tiles are in the list
        self.list = QTreeWidget()
        self.list.setHeaderLabels(["Tile", "Status"])
        self.list.setRootIsDecorated(False)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.list.itemChanged.connect(lambda _item, column: None if self._filling or column else self._show_buttons())
        self.list.itemDoubleClicked.connect(lambda item: self.open_tile())
        self.list.currentItemChanged.connect(lambda *_: None if self._filling else self._show_tile())
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.buttons = {}

        def row(*buttons):
            line = QHBoxLayout()
            for name, text, tip, action in buttons:
                b = self.buttons[name] = QPushButton(text)
                b.setToolTip(tip)
                b.clicked.connect(lambda _=False, action=action: action())
                line.addWidget(b)
            line.addStretch(1)
            return line
        left = QWidget()
        column = QVBoxLayout(left)
        column.setContentsMargins(0, 0, 0, 0)
        column.addLayout(row(("all", "All", "", lambda: self.tick(self.items)), ("none", "None", "", lambda: self.tick(())),
                             ("due", "Out of date", "Not built or out of date", lambda: self.tick(t for t in self.items if self._tiles[t]["state"] in TO_BUILD))))
        column.addWidget(self.list, 1)
        column.addWidget(self.note)
        column.addLayout(row(("build", "Build", "Only those ticked, and what they need", self._build), ("open", "Open", "In the default 3MF app", self.open_tile),
                             ("folder", "Show folder", "", self.open_folder)))
        self.view = GraphTileView(may_read, lambda: False, window.app_tab.tiles.value)
        self.view.working.connect(self._show_tiles)
        split = QSplitter(Qt.Orientation.Horizontal)
        for i, (part, size) in enumerate(((left, 30), (self.view, 70))):
            split.addWidget(part)
            split.setStretchFactor(i, size)
        split.setSizes([3000, 7000])
        split.setChildrenCollapsible(False)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(split)

    # ---------------------------------------------------------------- what is shown
    @property
    def _tiles(self):
        return self.known.get(self.node, {}).get("tiles", {})

    @property
    def heights(self):
        return self.known.get(self.node, {}).get("heights")

    def clear(self):
        """Another project."""
        self.view.show_project(None, None)
        self.graph, self.node, self.known = None, None, {}
        self._fill()

    def show_node(self, graph, node, busy):
        """After every change of the graph, too. busy: nodes are running."""
        self.graph, self.node, self._busy = graph, node, busy
        self.view.show_node(graph, node, self._look)
        if node != self._of:
            self._fill()
        else:
            self._show_tiles()
        self.view.redraw()

    def _look(self):
        own, b = self.graph.settings(self.node), builder(self.graph, self.node)
        s = self.graph.settings(b) if b else {"vert_exag": None, "height_curve": 1.0}
        exag = s["vert_exag"] or (self.heights["factor"] if self.heights else FALLBACK_EXAG)
        return tile_colours(self.graph, self.node), exag, own.get("sheet_mm", SHEET_MM), s["height_curve"]

    def got_tiles(self, event):
        """What the core says about the tiles of a node."""
        old, tiles = self.known.get(event["node"], {}).get("tiles", {}), {}
        for t in event["tiles"]:
            was = old.get(t["tag"], {})
            t = {**t, "warnings": was.get("warnings", []) if t["state"] == "current" else []}
            now = [t["state"], t["text"], t["sig"]]
            if was.get("state") == "failed" and t["state"] in TO_BUILD and was["seen"] in (None, now):      # said until it is built or something about it changes
                t |= {"state": "failed", "text": "error: see log", "seen": now}
            tiles[t["tag"]] = t
        self.known[event["node"]] = {"tiles": tiles, "problem": event["problem"], "heights": event["heights"]}
        if event["node"] == self.node:
            self._fill()
            if tag := self._current():
                self.view.update_all([tag])                         # only the one on screen: a map can have many, and each takes GBs for a while
            self.view.redraw()

    def told(self, node, event):
        """A step of a tile that is being built."""
        t = self.known.get(node, {}).get("tiles", {}).get(event["tag"])
        if t is None:
            return
        text, state = event.get("text") or "", event["state"]
        t |= {"running": {"state": "running", "text": f"running: {text}" if text else "running"}, "ok": {"state": "current", "text": f"done: {text}"},
              "skip": {"state": "empty", "text": f"skipped: {text}"}, "fail": {"state": "failed", "text": "error: see log", "seen": None}}[state]
        t["warnings"] = event.get("warnings") or []
        if node == self._of:
            if state in ("ok", "skip"):                             # what is left ticked is what is left to do
                self._filling = True
                self.items[event["tag"]].setCheckState(0, Qt.CheckState.Unchecked)
                self._filling = False
            self._show_tiles()

    def _current(self):
        item = self.list.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item else None

    @property
    def ticked(self):
        return [tag for tag, item in self.items.items() if item.checkState(0) == Qt.CheckState.Checked]

    def tick(self, tags):
        tags = {t for t in tags if self._tiles[t]["state"] != "unavailable"}
        self._filling = True
        for tag, item in self.items.items():
            item.setCheckState(0, Qt.CheckState.Checked if tag in tags else Qt.CheckState.Unchecked)
        self._filling = False
        self._show_buttons()

    def _fill(self):
        """A line per tile, then keys and layout. Ticks stay; at first, all that isn't up to date is ticked."""
        same = self._of == self.node
        ticked, before, current = set(self.ticked) if same else set(), set(self.items) if same else set(), self._current()
        self._of, self._filling = self.node, True
        self.list.clear()
        self.items = {}
        for tag, t in sorted(self._tiles.items(), key=lambda x: (EXTRAS.index(x[0]) + 1 if x[0] in EXTRAS else 0, in_order(x[1]["label"]))):
            item = self.items[tag] = QTreeWidgetItem([t["label"], ""])
            item.setData(0, Qt.ItemDataRole.UserRole, tag)
            item.setToolTip(0, TIPS.get(tag, ""))
            item.setDisabled(t["state"] == "unavailable")
            on = tag in ticked and t["state"] != "unavailable" if tag in before else t["state"] in TO_BUILD
            item.setCheckState(0, Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
            self.list.addTopLevelItem(item)
        if self.items:
            self.list.setCurrentItem(self.items[current if current in self.items else next(iter(self.items))])
        self._filling = False
        self._show_tiles()
        self._show_tile()

    def _show_tiles(self):
        if self._of != self.node:
            return
        self._filling = True
        for tag, item in self.items.items():
            t = self._tiles[tag]
            if self.view.project and self.view.works_on(tag) and t["state"] != "running":
                t = {"state": "running", "text": "building preview"}
            warn = t.get("warnings") and t["state"] != "running"
            item.setIcon(1, self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning) if warn else _dot(DOTS[t["state"]]))
            item.setText(1, capital(t["text"]))
            item.setToolTip(1, "\n".join([capital(t["text"]), *t.get("warnings", ())]))
        self._filling = False
        self._show_buttons()

    def _show_tile(self):
        tag = self._current()
        if self.view.project:
            shown = tag if tag and self._tiles[tag]["state"] != "unavailable" else None
            self.view.show_tile(shown, self._tiles[tag]["label"] if tag else "")
        self._show_buttons()

    def _show_buttons(self):
        known, tag, n = self.known.get(self.node), self._current(), len(self.ticked)
        for name in ("all", "none", "due"):
            self.buttons[name].setEnabled(bool(self.items))
        self.buttons["build"].setText(f"Build {count_text(self.ticked)}" if n else "Build")
        self.buttons["build"].setEnabled(n > 0 and not self._busy)
        meshes = self.graph is not None and self.node in self.graph.ids and self.graph.raw(self.node)["type"] == "build_tiles"
        self.buttons["build"].setToolTip("Meshes only: the output nodes write files" if meshes else "Only those ticked, and what they need")
        self.buttons["open"].setEnabled(bool(tag) and not meshes and Path(self._tiles[tag]["file"]).exists())
        folder = self._folder()
        self.buttons["folder"].setEnabled(folder is not None and folder.is_dir())
        lines = [capital(known["problem"]) if known else "Checking tiles..." if self.node else ""]
        if self.heights and meshes:
            used = self.graph.settings(self.node)["vert_exag"]
            lines.append(f"Suggested vertical exaggeration: \u00d7 {self.heights['text']}" + ("" if used else " (used)"))
        self.note.setText("\n".join(t for t in lines if t))
        self.note.setVisible(bool(self.note.text()))

    # ---------------------------------------------------------------- what can be done
    def _folder(self):
        return self.graph.kind(self.node).folder(self.graph.ctx(self.node)) if self.graph and self.node in self.graph.ids else None

    def open_tile(self):
        if tag := self._current():
            self._open(Path(self._tiles[tag]["file"]))

    def open_folder(self):
        self._open(self._folder())

    def _open(self, path):
        if path.exists() and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.window_.error("Can't open file", f"No program for {path}")

    def _build(self):
        tags, again = self.ticked, False
        done = [t for t in tags if self._tiles[t]["state"] in ("current", "empty")]
        if done:
            names = "Up to date: " + ", ".join(self._tiles[t]["label"] for t in done[:12]) + (", ..." if len(done) > 12 else "") + "."
            if len(done) == len(tags):
                if not self.window_.ask(names, "Build again?", "Build again"):
                    return
                again = True
            else:
                choice = self.window_.choose(names, "Build again?", ["Build only the others", "Build all of them"])
                if choice is None:
                    return
                again = choice == 1
                tags = tags if again else [t for t in tags if t not in done]
        self.build.emit(self.node, tags, again)
