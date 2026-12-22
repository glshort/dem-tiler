"""The canvas of the Graph tab: the nodes of a graph as boxes, their links as noodles. It draws a Graph and says what the user wants (move, connect,
add, remove, ...); it never changes the graph itself, and what may be connected is the Graph's business (Graph.refusal)."""
import time
from types import SimpleNamespace

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetricsF, QPainter, QPainterPath, QPainterPathStroker, QPalette, QPen, QRadialGradient
from PySide6.QtWidgets import QApplication, QFrame, QGraphicsItem, QGraphicsScene, QGraphicsView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout

from tiler.core.graph import split
from tiler.core.nodes.base import MENUS, REGISTRY, SAME, In, Out

GRID = 24
WIDTH, HEAD, ROW, FOOT = 8 * GRID, 36.0, 21.0, 22.0    # of a box; the head has the name and, below it, the caption
TITLE = 22.0                                           # the name's line in the head
REACH = 11.0                                           # how near to a socket or a noodle counts as on it, on screen
FAINT = 0.22                                           # noodles that have nothing to do with the picked nodes
FADE_S, PING_S = 0.25, 0.5                             # a running node's glow comes and goes; a ping along a noodle
PACE = PING_S                                          # a run starts the nodes after one that ran once its pings have landed
GLOW = 12.0                                            # how far a node's glow reaches out of it
COLOURS = {"outline": "#d9a441", "print": "#b58be0", "frame": "#4f9fe0", "mask": "#6dbb6d", "heights": "#c98a5e", "dataset.heights": "#45b8b0",
           "dataset.cover": "#45b8b0", "dataset.water": "#45b8b0", "dataset.glaciers": "#45b8b0", "layer": "#8fb04a", "grid": "#d07ba6",
           "connectors": "#a0a0a0", "holes": "#a0a0a0", "sheet": "#a0a0a0", "paint": "#e0708c", "tiles": "#58b4d8", "files": "#4f86c6", "info": "#a0a0a0", SAME: "#9a9fd8"}     # same: a filter with nothing in it yet
GROUPS = {"Map": ("Map", "#d9a441"), "Data Sources": ("Data source", "#45b8b0"), "Layers": ("Layer", "#6dbb6d"),     # menu: caption, tint of the head
          "Filters": ("Filter", "#9a9fd8"),
          "Terrain": ("Terrain", "#c98a5e"), "Tiles": ("Tiles", "#58b4d8"), "Outputs": ("Outputs", "#4f86c6")}
TINT = 0.28                                            # how much of the group's colour is in the head
GROUP_TINT = "#9aa4b0"                                 # of a group of nodes, collapsed or open
MY_GROUPS, TEMPLATE = "My Groups", "template:"         # the Add menu's section of one's own group templates; their "type": TEMPLATE + folder
FRAME_HEAD, FRAME_PAD = 28.0, 16.0                     # of an open group: its head, and room around its nodes
STATES = {"current": "#2e9e4f", "outdated": "#e0a100", "new": "#e0a100", "waiting": "#e0a100", "queued": "#e0a100", "problem": "#d03a3a", "running": "#2f7fd6"}
DARK = {"back": "#26282c", "dots": "#3a3e44", "box": "#34373c", "head": "#3f434a", "foot": "#2a2d31", "edge": "#15171a", "text": "#e6e6e6", "dim": "#a0a4aa",
        "picked": "#ffffff", "done": "#24507f"}
LIGHT = {"back": "#eef0f2", "dots": "#d2d6da", "box": "#ffffff", "head": "#dfe3e8", "foot": "#f2f4f6", "edge": "#9aa1a9", "text": "#1d1f22", "dim": "#5f666e",
         "picked": "#1463b8", "done": "#b9d5f2"}


def fitting(cls, kind, to_input):
    """The name of a socket of a node type that something of this kind can be connected to: one of its inputs (to_input), else one of its
    outputs, which a filter's is for a mask or a layer; None if there is none."""
    if to_input:
        return next((s.name for s in cls.inputs if s.takes(kind)), None)
    return next((o.name for o in cls.outputs if o.type == kind or o.type == SAME and cls.inputs and cls.inputs[0].takes(kind)), None)


def colour_of(kind):
    return QColor(COLOURS.get(kind, "#a0a0a0"))


def mix(a, b, share):
    """a with `share` of b in it."""
    a, b = QColor(a), QColor(b)
    return QColor.fromRgbF(*(x + (y - x) * share for x, y in zip(a.getRgbF()[:3], b.getRgbF()[:3])))


def caption_of(graph, node_id):
    """(the dim line under a node's name: its group, and its type when the name isn't the type's; the group's colour or None)"""
    kind = graph.kind(node_id)
    if not kind:
        return f"Unknown type: {graph.raw(node_id).get('type') or '?'}", None
    group, colour = GROUPS.get(kind.menu, (kind.menu, None))
    renamed = graph.label(node_id) != kind.label
    return " · ".join(filter(None, (group, kind.label if renamed else ""))), colour


def theme(widget):
    return DARK if widget.palette().color(QPalette.ColorRole.Window).lightness() < 128 else LIGHT


def on_grid(at):
    return QPointF(round(at.x() / GRID) * GRID, round(at.y() / GRID) * GRID)


def height_of(kind):
    """Of its box, by the longer of its two rows of sockets."""
    return HEAD + 3 + max(len(kind.inputs), len(kind.outputs), 1) * ROW + FOOT + 4 if kind else HEAD + ROW + FOOT + 7


def arrange(graph):
    """{id: (x, y)} for the nodes that have no place yet: in columns, each right of what goes into it."""
    column, taken, out = {}, {}, {}                         # taken: where the next box of a column can go, for each that is there

    def below(i, y):                                        # on the grid of dots, at least the usual distance on
        return y + max(144.0, -(-(height_of(graph.kind(i)) + 24) // 24) * 24)
    for i in graph.order():
        column[i] = 1 + max((column.get(d, -1) for d in graph.deps(i, muting=False)), default=-1)
    for i in graph.ids:
        if at := graph.position(i):
            taken.setdefault(column[i], []).append(below(i, at[1]))
    for i in graph.ids:
        if graph.position(i) is None:
            k = column[i]
            y = max(taken.get(k, [0.0]))
            taken.setdefault(k, []).append(below(i, y))
            out[i] = (k * 264.0, y)
    return out


class NodeItem(QGraphicsItem):
    def __init__(self, graph, node_id, colours):
        super().__init__()
        kind = graph.kind(node_id)
        self.id, self.colours = node_id, colours
        self.label, self.muted = graph.label(node_id), graph.muted(node_id)
        self.caption, self.tint = caption_of(graph, node_id)
        self.badge = bool(kind and kind.needs_frame)
        self.inputs, self.outputs = (kind.inputs, graph.outputs(node_id)) if kind else ((), ())
        self.state, self.text, self.share = "", "", None
        self.picked, self.fits = False, None               # fits: names of the sockets a noodle on its way can go to; None = no noodle
        self.h = height_of(kind)
        self.glow = 0.0                                    # 0..1: a pulse when it starts or ends in a run
        self.setZValue(1)
        self.setOpacity(0.45 if self.muted else 1.0)

    def set_glow(self, strength):
        if (strength > 0) != (self.glow > 0):              # only a glowing node reaches out of its box
            self.prepareGeometryChange()
        self.glow = strength
        self.update()

    def say(self, state, text, share=None):
        if (state, text, share) != (self.state, self.text, self.share):
            self.state, self.text, self.share = state, text, share
            self.setToolTip(text)
            self.update()

    def box(self):
        return QRectF(0, 0, WIDTH, self.h)

    def boundingRect(self):
        reach = max(8.0, GLOW + 1) if self.glow > 0 else 8.0
        return self.box().adjusted(-reach, -max(4.0, reach - 4), reach, max(4.0, reach - 4))

    def shape(self):
        path = QPainterPath()
        path.addRect(self.box().adjusted(-8, -4, 8, 4))   # what can be clicked: not the glow
        return path

    def socket(self, name, out):
        """Where a socket is, in the item."""
        names = [s.name for s in (self.outputs if out else self.inputs)]
        return QPointF(WIDTH if out else 0, HEAD + 3 + (names.index(name) + 0.5) * ROW)

    def sockets(self):
        """[(name, is it an output, its place on the canvas)]"""
        return [(s.name, out, self.mapToScene(self.socket(s.name, out))) for out in (False, True) for s in (self.outputs if out else self.inputs)]

    def paint(self, p, option, widget=None):
        c, box = self.colours, self.box()
        if self.glow > 0:                                  # rings fading outwards, in the group's colour
            p.setPen(Qt.PenStyle.NoPen)
            rings = 6
            for k in range(rings, 0, -1):
                r = GLOW * k / rings
                halo = QColor(self.tint or c["picked"])
                halo.setAlphaF(self.glow * 0.22 * (1 - (k - 1) / rings))
                p.setBrush(halo)
                p.drawRoundedRect(box.adjusted(-r, -r, r, r), 5 + r, 5 + r)
        shape = QPainterPath()
        shape.addRoundedRect(box, 5, 5)
        p.fillPath(shape, QColor(c["box"]))
        p.save()
        p.setClipPath(shape, Qt.ClipOperation.IntersectClip)
        p.fillRect(QRectF(0, 0, WIDTH, HEAD), mix(c["head"], self.tint, TINT) if self.tint else QColor(c["head"]))
        foot = QRectF(0, self.h - FOOT, WIDTH, FOOT)
        p.fillRect(foot, QColor(c["foot"]))
        if self.share is not None:
            p.fillRect(QRectF(0, foot.top(), WIDTH * self.share, FOOT), QColor(c["done"]))
        p.restore()
        edge = QColor(c["picked"] if self.picked else c["edge"])
        if self.glow > 0:
            edge = mix(edge, self.tint or c["picked"], self.glow)
        p.setPen(QPen(edge, (2 if self.picked else 1) + self.glow))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(shape)

        font = QFont(QApplication.font())
        font.setPixelSize(12)
        bold = QFont(font)
        bold.setBold(True)
        middle = Qt.AlignmentFlag.AlignVCenter
        p.setFont(bold)
        p.setPen(QColor(c["text"]))
        room = WIDTH - 20 - (24 if self.badge else 0)
        p.drawText(QRectF(10, 2, room, TITLE), int(middle), QFontMetricsF(bold).elidedText(self.label, Qt.TextElideMode.ElideRight, room))
        caption = QFont(font)
        caption.setPixelSize(10)
        p.setFont(caption)
        p.setPen(QColor(c["dim"]))
        p.drawText(QRectF(10, TITLE - 1, WIDTH - 20, HEAD - TITLE), int(middle),
                   QFontMetricsF(caption).elidedText(self.caption, Qt.TextElideMode.ElideRight, WIDTH - 20))
        if self.badge:                                     # gets the frame without a noodle
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(colour_of("frame"))
            p.drawRoundedRect(QRectF(WIDTH - 26, 6, 17, 15), 3, 3)
            p.setPen(QPen(QColor("#ffffff"), 1.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(WIDTH - 22, 10, 9, 7))
        p.setFont(font)
        for out in (False, True):
            for s in self.outputs if out else self.inputs:
                at = self.socket(s.name, out)
                good = self.fits is None or (s.name, out) in self.fits
                p.setPen(QColor(c["dim"]))
                p.drawText(QRectF(12, at.y() - ROW / 2, WIDTH - 24, ROW), int(middle | (Qt.AlignmentFlag.AlignRight if out else Qt.AlignmentFlag.AlignLeft)),
                           s.name.replace("_", " "))
                fill = colour_of(s.type)
                fill.setAlphaF(1.0 if good else 0.25)
                p.setPen(QPen(QColor(c["picked"] if self.fits and good else c["edge"]), 1.6 if self.fits and good else 1.2))
                p.setBrush(QColor(c["box"]))
                size = QRectF(-5, -8, 10, 16) if not out and s.many else QRectF(-5.5, -5.5, 11, 11)
                for brush in (QColor(c["box"]), fill):     # see-through ones must not show the box's edge
                    p.setBrush(brush)
                    p.drawRoundedRect(size.translated(at), 5.5, 5.5)
        p.setPen(Qt.PenStyle.NoPen)
        if colour := STATES.get(self.state):
            p.setBrush(QColor(colour))
            p.drawEllipse(QPointF(13, foot.center().y()), 4, 4)
        small = QFont(font)
        small.setPixelSize(11)
        p.setFont(small)
        p.setPen(QColor(c["text"]))
        p.drawText(QRectF(23, foot.top(), WIDTH - 31, FOOT), int(middle), QFontMetricsF(small).elidedText(self.text, Qt.TextElideMode.ElideRight, WIDTH - 31))


class GroupItem(NodeItem):
    """A collapsed group: one box with the sockets that lead out of it (Graph.sockets). Its state is that of its nodes, worked out by the tab."""

    def __init__(self, graph, group_id, colours):
        QGraphicsItem.__init__(self)
        ins, outs = graph.sockets(group_id)
        n = len(graph.members(group_id))
        self.id, self.colours, self.muted, self.badge = group_id, colours, False, False
        self.label, self.caption, self.tint = "\u25b8 " + graph.group_label(group_id), f"Group · {n} node{'s' * (n != 1)}", GROUP_TINT
        self.inputs = [In(name, type_, many) for name, type_, many, _ in ins]
        self.outputs = [Out(name, graph.out(link).type, "") for name, link in outs]
        self.links_out = dict(outs)                        # {output socket: the link of the node inside that it stands for}
        self.state, self.text, self.share = "", "", None
        self.picked, self.fits, self.glow = False, None, 0.0
        self.h = HEAD + 3 + max(len(ins), len(outs), 1) * ROW + FOOT + 4
        self.setZValue(1)


class FrameItem(QGraphicsItem):
    """An open group: a tinted area behind its nodes, with its name in a head; the arrow there (or a double-click) collapses it."""

    def __init__(self, group_id, label, colours):
        super().__init__()
        self.id, self.label, self.colours, self.rect, self.picked = group_id, label, colours, QRectF(), False
        self.setZValue(-1)

    def fit(self, boxes):
        """Around these boxes (on the canvas)."""
        area = QRectF()
        for b in boxes:
            area = area.united(b)
        self.prepareGeometryChange()
        self.rect = area.adjusted(-FRAME_PAD, -FRAME_PAD - FRAME_HEAD, FRAME_PAD, FRAME_PAD)

    def head(self):
        return QRectF(self.rect.left(), self.rect.top(), self.rect.width(), FRAME_HEAD)

    def arrow(self):
        return QRectF(self.rect.left(), self.rect.top(), 26, FRAME_HEAD)

    def boundingRect(self):
        return self.rect.adjusted(-2, -2, 2, 2)

    def paint(self, p, option, widget=None):
        tint = QColor(GROUP_TINT)
        for rect, alpha in ((self.rect, 0.10), (self.head(), 0.30)):
            tint.setAlphaF(alpha)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(tint)
            p.drawRoundedRect(rect, 7, 7)
        edge = QColor(self.colours["picked"] if self.picked else GROUP_TINT)
        edge.setAlphaF(1.0 if self.picked else 0.6)
        p.setPen(QPen(edge, 2 if self.picked else 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(self.rect, 7, 7)
        font = QFont(QApplication.font())
        font.setPixelSize(12)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QColor(self.colours["text"]))
        p.drawText(self.head().adjusted(10, 0, -10, 0), int(Qt.AlignmentFlag.AlignVCenter), "\u25be  " + self.label)


def curve(a, b):
    reach = max(40.0, abs(b.x() - a.x()) / 2)
    path = QPainterPath(a)
    path.cubicTo(a + QPointF(reach, 0), b - QPointF(reach, 0), b)
    return path


class Noodle(QGraphicsItem):
    def __init__(self, colour, link=None, node_id=None, name=None, thin=False, dashed=False):
        """link -> input `name` of node_id; none of them for one that isn't a link: on its way, or to the frame."""
        super().__init__()
        self.colour, self.link, self.node_id, self.name, self.thin, self.dashed = colour, link, node_id, name, thin, dashed
        self.path, self.picked, self.strength = QPainterPath(), False, 1.0      # strength: its opacity when nothing is picked
        self.setZValue(3 if link is None and not thin else 0)

    def set_ends(self, a, b):
        self.prepareGeometryChange()
        self.path = curve(a, b)

    def boundingRect(self):
        return self.path.controlPointRect().adjusted(-4, -4, 4, 4)

    def far(self, at):
        """How far it is from a place."""
        return min(((self.path.pointAtPercent(k / 60) - at).manhattanLength() for k in range(61)), default=float("inf"))

    def near(self, at, reach):
        stroker = QPainterPathStroker()
        stroker.setWidth(2 * reach)
        return stroker.createStroke(self.path).contains(at)

    def paint(self, p, option, widget=None):
        pen = QPen(self.colour, 1.4 if self.thin else 4.5 if self.picked else 2.6)
        if self.dashed:
            pen.setStyle(Qt.PenStyle.DashLine)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(self.path)


class Ping(QGraphicsItem):
    """A glowing dot on its way along a noodle, in the noodle's colour."""
    R = 10.0

    def __init__(self, colour):
        super().__init__()
        self.colour = QColor(colour)
        self.setZValue(4)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def boundingRect(self):
        return QRectF(-self.R, -self.R, 2 * self.R, 2 * self.R)

    def paint(self, p, option, widget=None):
        glow = QRadialGradient(QPointF(0, 0), self.R)
        core, rim, out = QColor(mix(self.colour, "#ffffff", 0.6)), QColor(self.colour), QColor(self.colour)
        rim.setAlphaF(0.55)
        out.setAlphaF(0.0)
        glow.setColorAt(0.0, core)
        glow.setColorAt(0.3, rim)
        glow.setColorAt(1.0, out)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(glow)
        p.drawEllipse(self.boundingRect())


class AddMenu(QFrame):
    """The node types, by group, with a search field; Enter takes the first or the one picked."""
    chosen = Signal(str)

    def __init__(self, parent, fits=None, groups=()):
        """fits: only these types; None = all. groups: group templates of one's own [(name, about, folder)], at the end under My Groups."""
        super().__init__(parent, Qt.WindowType.Popup)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.types = [(t, cls) for t, cls in REGISTRY.items() if cls.menu and (fits is None or t in fits)]
        self.groups = list(groups) if fits is None else []
        self.search = QLineEdit(placeholderText="Search nodes")
        self.list = QListWidget()
        self.list.setMinimumHeight(230)
        column = QVBoxLayout(self)
        column.setContentsMargins(6, 6, 6, 6)
        column.addWidget(self.search)
        column.addWidget(self.list)
        self.setFixedWidth(230)
        self.search.textChanged.connect(self._fill)
        self.search.returnPressed.connect(lambda: self._take(self.list.currentItem()))
        self.search.installEventFilter(self)
        self.list.itemClicked.connect(self._take)
        self.list.itemActivated.connect(self._take)
        self._fill()
        self.search.setFocus()

    def _fill(self):
        text = self.search.text().strip().lower()
        self.list.clear()
        mine = [(TEMPLATE + folder, SimpleNamespace(label=name, about=about or "Group template")) for name, about, folder in self.groups]
        for menu in (*MENUS, MY_GROUPS):
            hits = [(t, cls) for t, cls in (mine if menu == MY_GROUPS else self.types)
                    if (menu == MY_GROUPS or cls.menu == menu) and text in f"{cls.label} {cls.about}".lower()]
            if not hits:
                continue
            title = QListWidgetItem(menu)
            font = title.font()
            font.setBold(True)
            title.setFont(font)
            title.setFlags(Qt.ItemFlag.ItemIsEnabled)               # can't be picked; "disabled" would be black on black in the dark
            title.setForeground(self.palette().color(QPalette.ColorRole.PlaceholderText))
            self.list.addItem(title)
            for t, cls in hits:
                item = QListWidgetItem(f"    {cls.label}")
                item.setData(Qt.ItemDataRole.UserRole, t)
                item.setToolTip(cls.about)
                self.list.addItem(item)
                best = self.list.currentItem()
                if best is None or text in cls.label.lower() and text not in best.text().lower():      # a name goes before a description
                    self.list.setCurrentItem(item)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            QApplication.sendEvent(self.list, event)       # through the list while typing
            return True
        return super().eventFilter(watched, event)

    def _take(self, item):
        if item is not None and (kind := item.data(Qt.ItemDataRole.UserRole)):
            self.close()
            self.chosen.emit(kind)


class Canvas(QGraphicsView):
    """Left: pick and move nodes, pull noodles, move the canvas (Shift or Ctrl: pick several; Ctrl while moving nodes: the other way about snapping). Wheel: zoom."""
    selected = Signal()                                    # what is picked changed
    moved = Signal(dict)                                   # {id: (x, y)}
    connect_ = Signal(str, str, str, object)               # link, node, input; the noodle it was pulled off (link, node, input) or None
    disconnect_ = Signal(str, str, str)
    add = Signal(str, object, object)                      # type, place, (node, socket, is it an output) to connect it to, or None
    remove = Signal(list)
    menu = Signal(str, QPoint)                             # right click on a node or group; place on screen
    toggle = Signal(str)                                   # open or collapse a group
    group_ = Signal(list)                                  # Ctrl+G: these nodes as a group

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setMinimumHeight(180)
        self.setSceneRect(-20_000, -20_000, 40_000, 40_000)
        self.graph, self.nodes, self.noodles, self.frame_lines, self.colours = None, {}, [], [], theme(self)
        self.frames, self.shown_as = {}, {}                # {group: FrameItem} of open groups; {node: its collapsed group}
        self.picked, self.fitted = [], True                # ids
        self._doing, self._from, self._start = None, None, QPointF()       # move, pan, band, noodle
        self._noodle, self._pulled, self._off, self._places = None, None, None, {}
        self.snap = True                                   # nodes go onto the grid
        self.own_groups = lambda: []                       # group templates of one's own for the Add menu [(name, about, folder)]; set by the tab
        self._band, self._toggle, self._at = None, None, None              # the node pressed on with Ctrl; where nodes on the move are, None = not moved yet
        self.bubble = QLabel(self)
        self.bubble.setStyleSheet("background: #5a2626; color: #ffffff; border: 1px solid #d03a3a; border-radius: 4px; padding: 4px 8px;")
        self.bubble.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.bubble.hide()
        self._bubble_end = QTimer(self, singleShot=True, interval=5000)
        self._bubble_end.timeout.connect(self.bubble.hide)
        self.hint = QLabel(self)
        self.hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hint.setStyleSheet("color: #808890; padding: 6px;")
        self._moving = []                                  # [(start, seconds, step(share of the way), end(), tag)]: fades and pings
        self._lit = set()                                  # ids of the nodes that glow: running
        self._frames = QTimer(self, interval=16)
        self._frames.timeout.connect(self._animate)

    # ---------------------------------------------------------------- what is on it
    def show_graph(self, graph):
        """Draw it anew. What is picked, and what the nodes say, stays."""
        said = {i: (n.state, n.text, n.share) for i, n in self.nodes.items()}
        self._stop_doing()
        self._moving = []                                  # their items go with the scene
        self._frames.stop()
        self.scene().clear()
        self.graph, self.nodes, self.noodles, self.frame_lines, self._band = graph, {}, [], [], None
        self.frames, self.shown_as = {}, {}
        self.colours = theme(self)
        self.setBackgroundBrush(QColor(self.colours["back"]))
        places = arrange(graph) if graph else {}
        groups = [g for g in graph.groups if graph.members(g)] if graph else []
        for g in groups:
            for i in graph.members(g) if not graph.is_open(g) else ():
                self.shown_as[i] = g
        for i in graph.ids if graph else ():
            if i in self.shown_as:
                continue
            node = self.nodes[i] = NodeItem(graph, i, self.colours)
            node.setPos(*(graph.position(i) or places[i]))
            self.scene().addItem(node)
        for g in groups:
            if graph.is_open(g):
                frame = self.frames[g] = FrameItem(g, graph.group_label(g), self.colours)
                self.scene().addItem(frame)
                continue
            node = self.nodes[g] = GroupItem(graph, g, self.colours)
            corner = min(((graph.position(i) or places[i]) for i in graph.members(g)), key=lambda p: (p[1], p[0]))
            node.setPos(*(graph.position(g) or corner))
            self.scene().addItem(node)
        for i, node in self.nodes.items():
            if i in said:
                node.say(*said[i])
            if i in self._lit or any(self.shown_as.get(m) == i for m in self._lit):       # still running
                node.set_glow(1.0)
        if graph:
            self._add_noodles(graph)
        self.pick([i for i in self.picked if i in self.nodes or i in self.frames], tell=False)
        self._show_hint()
        if self.fitted:
            self.fit()

    def _add_noodles(self, graph):
        """One noodle per link; links to or from a node in a collapsed group go to that group's socket, and those that go to the same
        socket from the same one are one noodle. Links inside a collapsed group aren't drawn."""
        to_socket, from_socket = {}, {}                    # {(node, input): (group, socket)}, {(node, output): (group, socket)}
        for g in {*self.shown_as.values()}:
            ins, outs = graph.sockets(g)
            for name, *_, targets in ins:
                for t in targets:
                    to_socket[t] = (g, name)
            for name, link in outs:
                from_socket[(split(link)[0], graph.out(link).name)] = (g, name)
        drawn = {}
        for i in graph.ids:
            kind = graph.kind(i)
            for name, links in graph.links(i).items():
                if not kind or not any(s.name == name for s in kind.inputs):
                    continue
                for link in links:
                    source = split(link)[0]
                    if not (out := graph.out(link)) or source not in graph.ids:
                        continue
                    if i in self.shown_as and self.shown_as.get(source) == self.shown_as[i]:
                        continue
                    to = to_socket.get((i, name)) if i in self.shown_as else (i, name)
                    start = from_socket.get((source, out.name)) if source in self.shown_as else (source, out.name)
                    if to is None or start is None:
                        continue
                    if (start, to) in drawn:
                        drawn[(start, to)].real.append((link, i, name))
                        continue
                    muted = graph.muted(i) or graph.muted(source)
                    noodle = drawn[(start, to)] = Noodle(colour_of(out.type), link, i, name, dashed=muted)
                    noodle.ends, noodle.real = (*start, *to), [(link, i, name)]
                    noodle.strength = 0.5 if muted else 1.0
                    self.scene().addItem(noodle)
                    self.noodles.append(noodle)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and self.graph and self.colours is not theme(self):       # light <-> dark
            self.show_graph(self.graph)

    def _show_hint(self):
        text = "" if self.nodes or not self.graph else "Empty. Right-click or press Tab to add a node."
        self.hint.setText(text)
        self.hint.setVisible(bool(text))
        self.hint.adjustSize()

    def _lay_noodles(self):
        for n in self.noodles:
            a, socket, b, name = n.ends
            n.set_ends(self.nodes[a].mapToScene(self.nodes[a].socket(socket, True)), self.nodes[b].mapToScene(self.nodes[b].socket(name, False)))
        for g, frame in self.frames.items():
            frame.fit([self.nodes[i].mapRectToScene(self.nodes[i].box()) for i in self.graph.members(g) if i in self.nodes])
        for line, border, node in self.frame_lines:
            out = next(s.name for s in self.nodes[border].outputs if s.type == "frame")
            line.set_ends(self.nodes[border].mapToScene(self.nodes[border].socket(out, True)), self.nodes[node].mapToScene(QPointF(WIDTH - 17, 3)))

    def pick(self, ids, noodle=None, tell=True):
        """Pick these nodes, or a noodle."""
        before, self.picked = self.picked, list(ids)
        for i, node in self.nodes.items():
            node.picked = i in self.picked
            node.setZValue(2 if node.picked else 1)
            node.update()
        for g, frame in self.frames.items():
            frame.picked = g in self.picked
            frame.update()
        for n in self.noodles:
            n.picked = n is noodle
            aside = self.picked and n.ends[0] not in self.picked and n.ends[2] not in self.picked
            n.setOpacity(n.strength * (FAINT if aside else 1.0))
            n.update()
        for line, *_ in self.frame_lines:
            self.scene().removeItem(line)
        self.frame_lines = []
        border = next(iter(self.graph.frames()), None) if self.graph else None
        for i, node in self.nodes.items() if border in self.nodes else ():
            if node.badge and (node.picked or border in self.picked):      # the frame has no noodle: shown while it matters
                line = Noodle(colour_of("frame"), thin=True, dashed=True)
                self.scene().addItem(line)
                self.frame_lines.append((line, border, i))
        self._lay_noodles()
        if tell and before != self.picked:
            self.selected.emit()

    def say(self, node_id, state, text, share=None):
        if node_id in self.nodes:
            self.nodes[node_id].say(state, text, share)

    # ---------------------------------------------------------------- glow and pings, during a run
    def light(self, node_id, on=True):
        """The node glows while it runs: fades in, stays, fades out when `on` is False."""
        if on:
            self._lit.add(node_id)
        else:
            self._lit.discard(node_id)
        shown = self.shown_as.get(node_id, node_id)       # in a collapsed group: the group glows while any of its nodes runs
        if shown != node_id:
            on = any(self.shown_as.get(m) == shown for m in self._lit)
        node = self.nodes.get(shown)
        if node is None:
            return
        self._moving = [m for m in self._moving if m[4] != shown]         # a fade the other way stops where it is
        a, b = node.glow, 1.0 if on else 0.0
        self._tween(FADE_S * abs(b - a) or 0.001, lambda f: node.set_glow(a + (b - a) * f), lambda: None, shown)

    def ping(self, node_id):
        """A glowing dot along each noodle out of the node."""
        for n in [n for n in self.noodles if any(split(link)[0] == node_id for link, *_ in n.real)]:
            dot = Ping(n.colour)
            dot.setPos(n.path.pointAtPercent(0.0))
            self.scene().addItem(dot)
            self._tween(PING_S, lambda f, n=n, dot=dot: dot.setPos(n.path.pointAtPercent(f * f * (3 - 2 * f))),
                       lambda dot=dot: dot.scene() and dot.scene().removeItem(dot))

    def finished(self, node_id, ran=True):
        """It ended: the glow fades; if it ran, pings go to the nodes after it (which the run starts once they land)."""
        self.light(node_id, False)
        if ran:
            self.ping(node_id)

    def dark(self):
        """The run is over: every glow fades."""
        for i in list(self._lit):
            self.light(i, False)

    def _tween(self, seconds, step, end, tag=None):
        """tag: the node whose glow it is, so that another fade can take its place."""
        step(0.0)
        self._moving.append((time.monotonic(), seconds, step, end, tag))
        if not self._frames.isActive():
            self._frames.start()

    def _animate(self):
        now, going, done = time.monotonic(), [], []
        for m in self._moving:
            start, seconds, step = m[:3]
            f = min(1.0, (now - start) / seconds)
            step(f)
            (going if f < 1.0 else done).append(m)
        self._moving = going
        for m in done:
            m[3]()
        if not self._moving:
            self._frames.stop()

    def fit(self):
        self.fitted = True
        if not self.nodes:
            self.resetTransform()
            self.centerOn(0, 0)
            return
        area = QRectF()
        for n in [*self.nodes.values(), *self.frames.values()]:
            area = area.united(n.sceneBoundingRect())
        area.adjust(-24, -24, 24, 24)
        room = self.viewport().size()
        k = min(room.width() / area.width(), room.height() / area.height(), 1.25)
        self.resetTransform()
        self.scale(k, k)
        self.centerOn(area.center())

    def refuse(self, text, at=None):
        """Why something can't be, next to the cursor. at: a place in the viewport."""
        self.bubble.setText(text)
        self.bubble.adjustSize()
        at = at or self.viewport().mapFromGlobal(QCursor.pos())
        x = max(4, min(at.x() + 14, self.width() - self.bubble.width() - 4))
        y = max(4, min(at.y() + 14, self.height() - self.bubble.height() - 4))
        self.bubble.move(x, y)
        self.bubble.show()
        self.bubble.raise_()
        self._bubble_end.start()

    def drawBackground(self, p, rect):
        super().drawBackground(p, rect)
        if self.transform().m11() < 0.5:
            return
        p.setPen(QPen(QColor(self.colours["dots"]) if self.graph else Qt.GlobalColor.transparent, 1.6))
        x0, y0 = int(rect.left() // GRID) * GRID, int(rect.top() // GRID) * GRID
        p.drawPoints([QPointF(x, y) for x in range(x0, int(rect.right()) + GRID, GRID) for y in range(y0, int(rect.bottom()) + GRID, GRID)])

    # ---------------------------------------------------------------- what is where
    def _reach(self):
        return REACH / max(self.transform().m11(), 0.2)

    def node_at(self, at):
        hits = [n for n in self.nodes.values() if n.box().contains(n.mapFromScene(at))]
        return max(hits, key=lambda n: n.zValue(), default=None)

    def socket_at(self, at):
        """(node id, socket, is it an output) or None."""
        best = None
        for i, node in self.nodes.items():
            for name, out, place in node.sockets():
                far = (place - at).manhattanLength()
                if far <= self._reach() * 1.3 and (best is None or far < best[0]):
                    best = (far, (i, name, out))
        return best and best[1]

    def _type(self, end):
        i, name, out = end
        return next(s.type for s in (self.nodes[i].outputs if out else self.nodes[i].inputs) if s.name == name)

    def _link(self, end):
        """The link that stands for an output; for a collapsed group's, that of the node inside it."""
        i, name, _ = end
        if isinstance(self.nodes[i], GroupItem):
            return self.nodes[i].links_out[name]
        return i if self.nodes[i].outputs[0].name == name else f"{i}.{name}"

    def frame_at(self, at):
        """The open group whose head is here; None if none."""
        return next((f for f in self.frames.values() if f.head().contains(at)), None)

    def mouseDoubleClickEvent(self, event):
        at = self.mapToScene(event.position().toPoint())
        node, frame = self.node_at(at), self.frame_at(at)
        if isinstance(node, GroupItem) and not self.socket_at(at):
            self._stop_doing()
            self.toggle.emit(node.id)
        elif frame and not node:
            self._stop_doing()
            self.toggle.emit(frame.id)
        else:
            super().mouseDoubleClickEvent(event)

    # ---------------------------------------------------------------- mouse
    def mousePressEvent(self, event):
        self.bubble.hide()
        at = self.mapToScene(event.position().toPoint())
        self._start, self._from = event.position(), at
        if not self.graph or self._doing:
            return
        if event.button() == Qt.MouseButton.MiddleButton:
            self._doing = "pan"
        elif event.button() == Qt.MouseButton.LeftButton:
            several = bool(event.modifiers() & (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier))
            if end := self.socket_at(at):
                self._pull(end, at)
            elif node := self.node_at(at):
                ids = None
                if event.modifiers() & Qt.KeyboardModifier.ControlModifier and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    self._toggle = node.id                                  # a click picks it too or lets it go; it may become a move
                    ids = self.picked if node.id in self.picked else [node.id]
                elif several:
                    self.pick([i for i in self.picked if i != node.id] if node.id in self.picked else [*self.picked, node.id])
                elif node.id not in self.picked:
                    self.pick([node.id])
                self._doing, self._places = "move", self._moving_places(self.picked if ids is None else ids)
            elif frame := self.frame_at(at):
                if frame.arrow().contains(at):
                    self.toggle.emit(frame.id)
                    return
                if frame.id not in self.picked:
                    self.pick([frame.id])
                self._doing, self._places = "move", self._moving_places(self.picked)
            elif noodle := min((n for n in self.noodles if n.near(at, self._reach() / 2)), key=lambda n: n.far(at), default=None):
                self.pick([], noodle)
            elif several:
                self._doing = "band"
                self._band = self.scene().addRect(QRectF(at, at), QPen(QColor("#4f9fe0"), 0), QColor(79, 159, 224, 40))
                self._band.setZValue(9)
            else:
                self._doing = "pan"

    def _moving_places(self, ids):
        """{id: its place} of what moves with these: the nodes of an open group with it."""
        found = [m for i in ids for m in (self.graph.members(i) if i in self.frames else [i]) if m in self.nodes]
        return {i: self.nodes[i].pos() for i in dict.fromkeys(found)}

    def _pull(self, end, at):
        """Start a noodle at this socket; from an input that has one, that one comes off (not from a group's: it may stand for several)."""
        i, name, out = end
        have = [] if out or isinstance(self.nodes[i], GroupItem) else [n for n in self.noodles if n.ends[2:] == (i, name)]
        self._pulled = None
        if have:
            last = have[-1]
            self._pulled = (last.link, i, name)
            last.hide()
            end = (*last.ends[:2], True)
        self._doing, self._off = "noodle", end
        self._noodle = Noodle(colour_of(self._type(end)))
        self.scene().addItem(self._noodle)
        for n in self.nodes.values():
            n.fits = {(s, o) for s, o, _ in n.sockets() if o != end[2] and not self._refusal(end, (n.id, s, o))} | ({end[1:]} if n.id == end[0] else set())
            n.update()
        self._draw_noodle(at)

    def _refusal(self, a, b):
        """Why these two ends can't be connected."""
        if a[2] == b[2]:
            return "an output goes to an input"
        source, target = (a, b) if a[2] else (b, a)
        return self.graph.refusal(self._link(source), target[0], target[1])

    def _draw_noodle(self, at):
        i, name, out = self._off
        fixed = self.nodes[i].mapToScene(self.nodes[i].socket(name, out))
        self._noodle.set_ends(*((fixed, at) if out else (at, fixed)))

    def mouseMoveEvent(self, event):
        at = self.mapToScene(event.position().toPoint())
        if self._doing == "pan":
            d = event.position() - self._start
            self._start, self.fitted = event.position(), False
            self._shift(-d.x(), -d.y())
        elif self._doing == "move":
            if (event.position() - self._start).manhattanLength() >= 4 or any(self.nodes[i].pos() != p for i, p in self._places.items()):
                if self._toggle and self._toggle not in self.picked:
                    self.pick([self._toggle])
                self._move(at, self.snap != bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier))
        elif self._doing == "band":
            self._band.setRect(QRectF(self._from, at).normalized())
        elif self._doing == "noodle":
            self._draw_noodle(at)
            end = self.socket_at(at)
            bad = self._refusal(self._off, end) if end and end[:1] != self._off[:1] else ""
            if bad:
                self.refuse(f"Can't connect: {bad}", event.position().toPoint())
            else:
                self.bubble.hide()
        else:
            self.viewport().setCursor(Qt.CursorShape.CrossCursor if self.socket_at(at) else Qt.CursorShape.ArrowCursor)

    def _move(self, at, snap):
        """The nodes on the move, with the mouse at this place. snap: the corner of each on the nearest dot."""
        self._at = at
        for i, p in self._places.items():
            to = p + at - self._from
            self.nodes[i].setPos(on_grid(to) if snap else to)
        self._lay_noodles()

    def mouseReleaseEvent(self, event):
        at = self.mapToScene(event.position().toPoint())
        doing, off, pulled, toggle = self._doing, self._off, self._pulled, self._toggle
        clicked = (event.position() - self._start).manhattanLength() < 4
        places, band = self._places, self._band.rect() if self._band else None
        moved = {i: (self.nodes[i].pos().x(), self.nodes[i].pos().y()) for i, p in places.items() if self.nodes[i].pos() != p} if doing == "move" else {}
        self._stop_doing(back=False)
        if doing == "move" and moved:
            self.moved.emit(moved)
        elif doing == "move" and clicked and toggle:
            self.pick([i for i in self.picked if i != toggle] if toggle in self.picked else [*self.picked, toggle])
        elif doing == "move" and clicked and not event.modifiers() and len(self.picked) > 1 and (node := self.node_at(at)):
            self.pick([node.id])
        elif doing == "pan" and clicked and event.button() == Qt.MouseButton.LeftButton:
            self.pick([])
        elif doing == "band":
            self.pick(list(dict.fromkeys([*self.picked, *(i for i, n in self.nodes.items() if band.intersects(n.sceneBoundingRect()))])))
        elif doing == "noodle":
            self._drop(off, pulled, at, event, clicked)

    def _drop(self, off, pulled, at, event, clicked):
        end = self.socket_at(at)
        if end and end != off:
            if bad := self._refusal(off, end):
                self.refuse(f"Can't connect: {bad}", event.position().toPoint())
                return
            source, target = (off, end) if off[2] else (end, off)
            if pulled != (self._link(source), target[0], target[1]):
                self.connect_.emit(self._link(source), target[0], target[1], pulled)
        elif pulled and not clicked and not self.node_at(at):
            self.disconnect_.emit(*pulled)
        elif not end and not clicked and not self.node_at(at):
            kind = self._type(off)
            fits = {t for t, cls in REGISTRY.items() if fitting(cls, kind, off[2])}
            if fits:
                self.ask_add(self.viewport().mapToGlobal(event.position().toPoint()), at, fits, off)
            else:
                self.refuse(f"No node takes {kind} yet", event.position().toPoint())

    def _stop_doing(self, back=True):
        """End whatever the mouse was at. back: nodes on the move go back."""
        if back and self._doing == "move":
            for i, p in self._places.items():
                self.nodes[i].setPos(p)
            self._lay_noodles()
        for item in (self._noodle, self._band):
            if item is not None:
                self.scene().removeItem(item)
        if self._doing == "noodle":
            for n in self.nodes.values():
                n.fits = None
                n.update()
            for n in self.noodles:
                n.show()
        self._doing = self._noodle = self._band = self._pulled = self._off = self._toggle = self._at = None
        self._places = {}

    def _shift(self, x, y):
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() + round(x))
        self.verticalScrollBar().setValue(self.verticalScrollBar().value() + round(y))

    def wheelEvent(self, event):
        steps = event.angleDelta().y() / 120
        if not steps:
            return
        now, at = self.transform().m11(), event.position().toPoint()
        k = min(max(now * 1.15 ** steps, 0.2), 3.0) / now
        held = self.mapToScene(at)
        self.scale(k, k)
        self.fitted = False
        off = self.mapFromScene(held) - at
        self._shift(off.x(), off.y())

    def contextMenuEvent(self, event):
        if not self.graph:
            return
        self._stop_doing()
        at = self.mapToScene(event.pos())
        if node := self.node_at(at):
            if node.id not in self.picked:
                self.pick([node.id])
            self.menu.emit(node.id, event.globalPos())
        elif frame := self.frame_at(at):
            self.pick([frame.id])
            self.menu.emit(frame.id, event.globalPos())
        else:
            self.ask_add(event.globalPos(), at)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.fitted:
            self.fit()

    # ---------------------------------------------------------------- keys
    def event(self, event):
        if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Tab and self.graph:       # else the focus would go on
            self.ask_add_here()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        noodle = next((n for n in self.noodles if n.picked), None)
        if event.key() == Qt.Key.Key_Escape:
            self._stop_doing()
        elif event.key() == Qt.Key.Key_Control and self._doing == "move" and self._at is not None:
            self._move(self._at, not self.snap)                                      # at once, not only when the mouse moves on
        elif event.key() == Qt.Key.Key_G and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.group_.emit([i for i in self.picked if i in self.nodes and not isinstance(self.nodes[i], GroupItem)])
        elif event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and noodle:
            for link, node, name in noodle.real:
                self.disconnect_.emit(link, node, name)
        elif event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.picked:
            self.remove.emit(list(self.picked))
        elif event.key() in (Qt.Key.Key_F, Qt.Key.Key_Home):
            self.fit()
        else:
            super().keyPressEvent(event)

    # ---------------------------------------------------------------- adding
    def ask_add_here(self):
        """At the cursor if that is over the canvas, else in the middle."""
        at = self.viewport().mapFromGlobal(QCursor.pos())
        if not self.viewport().rect().contains(at):
            at = self.viewport().rect().center()
        self.ask_add(self.viewport().mapToGlobal(at), self.mapToScene(at))

    def ask_add(self, place, at, fits=None, end=None):
        """The Add menu at a place on screen; the node goes to `at` on the canvas, connected to `end` if there is one."""
        self.adding = menu = AddMenu(self, fits, self.own_groups() if fits is None else ())
        corner = QPointF(at.x() - (WIDTH if end and not end[2] else 0), at.y() - HEAD / 2)
        corner = on_grid(corner) if self.snap else corner
        menu.chosen.connect(lambda kind: self.add.emit(kind, (corner.x(), corner.y()), end))
        menu.adjustSize()
        screen = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        menu.move(min(place.x(), screen.right() - menu.width()), min(place.y(), screen.bottom() - menu.height()))
        menu.show()
        menu.search.setFocus()
