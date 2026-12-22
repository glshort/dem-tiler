"""One tile in 3D, all sheets of the layout, or the keys of the connectors on their plates, drawn by the graphics card: drag to turn it, right-drag to move it, wheel to zoom.

The card draws into a picture of its own and the widget shows that, so the rest of the window is drawn as always. Without OpenGL 3.3 (a remote
desktop, a virtual machine) start() says no, and the tile is shown from above instead."""
import math

import numpy as np
from PySide6.QtCore import QPointF, QSize, Qt
from PySide6.QtGui import QColor, QMatrix4x4, QOffscreenSurface, QOpenGLContext, QPainter, QPen, QPolygonF, QSurfaceFormat, QVector3D
from PySide6.QtOpenGL import (QOpenGLBuffer, QOpenGLFramebufferObject, QOpenGLFramebufferObjectFormat, QOpenGLShader, QOpenGLShaderProgram, QOpenGLTexture,
                              QOpenGLVertexArrayObject)
from PySide6.QtWidgets import QWidget

from tiler.core.tile_preview import FLAT, KeysPicture, LAND, LayoutPicture, LIGHT, MARK, MATERIALS, MOST_LAYERS, OWN, SEA, SHADE, UNMAPPED, UNPAINTED

ANGLE = 0.0, 50.0                  # at first: seen from the south, so many degrees above the horizon
IN_A_HOLE = 0.6                    # light in holes and pockets
LINE, LINE_COLOUR = OWN + MOST_LAYERS, (0.45, 0.45, 0.45)       # the other tiles: a material of its own, without light and shadow
PLAIN = LayoutPicture, KeysPicture                                # flat things in one colour, some of them as thick as the layout
SHEET = (150, 150, 150)            # that colour
OUTLINE, OUTLINE_COLOUR = LINE + 1, (0.15, 0.15, 0.15)            # around each of them
FIELD = 25.0                       # degrees, top to bottom
MOST_ROWS = 2000                   # of the land's surface; a finer lattice is drawn with every 2nd, 3rd... point
NUMBERS = 10                       # per corner of mesh(): x, y, height in mm, height in metres of land, direction (3), below the top in mm, in metres, material
GL_FLOAT, GL_LINES, GL_TRIANGLES, GL_TRIANGLE_STRIP, GL_DEPTH_TEST, GL_MULTISAMPLE, GL_CLEAR = 0x1406, 1, 4, 5, 0x0B71, 0x809D, 0x4000 | 0x0100
GL_POLYGON_OFFSET_FILL = 0x8037

LIT = f"""
uniform vec3 eye;
vec3 lit(vec3 colour, vec3 n, vec3 at) {{
    n = normalize(n);
    float sun = {SHADE} + {1 - SHADE} * max(dot(vec3(n.xy, abs(n.z)), vec3({LIGHT[0]:.5f}, {LIGHT[1]:.5f}, {LIGHT[2]:.5f})), 0.0);       // the underside as if it lay on top
    float front = 0.3 * max(dot(n, normalize(eye - at)), 0.0) * (1.0 - abs(n.z));      // the walls on the dark side, as seen from here
    return min(colour * (sun + front) * {FLAT / (SHADE + (1 - SHADE) * LIGHT[2]):.5f}, 1.0);
}}
"""
# The land: its lattice of heights, one strip per row; what isn't land is left out by the picture of its colours
LAND_CORNERS = """#version 330 core
uniform sampler2D heights;
uniform vec4 lattice;
uniform vec2 size;
uniform float sea, rise, lift;
uniform int every;
uniform mat4 view;
out vec3 at, n;
out vec2 uv;
float h(ivec2 p) { return texelFetch(heights, clamp(p, ivec2(0), textureSize(heights, 0) - 1), 0).r; }
void main() {
    ivec2 p = min(ivec2(gl_VertexID / 2, gl_InstanceID + gl_VertexID % 2) * every, textureSize(heights, 0) - 1);
    at = vec3(lattice.x + p.x * lattice.z, lattice.y - p.y * lattice.w, sea + lift + h(p) * rise);
    n = vec3((h(p - ivec2(1, 0)) - h(p + ivec2(1, 0))) * rise / (2.0 * lattice.z), (h(p + ivec2(0, 1)) - h(p - ivec2(0, 1))) * rise / (2.0 * lattice.w), 1.0);
    uv = vec2(at.x / size.x, 1.0 - at.y / size.y);
    gl_Position = view * vec4(at, 1.0);
}"""
LAND_COLOUR = """#version 330 core
uniform sampler2D colours;
in vec3 at, n;
in vec2 uv;
out vec4 result;
""" + LIT + """
void main() {
    vec4 c = texture(colours, uv);
    if (c.a < 0.5 || any(lessThan(uv, vec2(0.0))) || any(greaterThan(uv, vec2(1.0)))) discard;
    result = vec4(lit(c.rgb / c.a, n, at), 1.0);
}"""
# Everything else: walls, sides, rounded edge, sea
MESH_CORNERS = """#version 330 core
layout(location = 0) in vec4 place;
layout(location = 1) in vec3 direction;
layout(location = 2) in vec3 kind;
uniform float rise;
uniform mat4 view;
out vec3 at, n;
out float below;
flat out int material;
void main() {
    at = vec3(place.xy, place.z + place.w * rise);
    n = direction;
    below = kind.x + kind.y * rise;
    material = int(kind.z + 0.5);
    gl_Position = view * vec4(at, 1.0);
}"""
MESH_COLOUR = f"""#version 330 core
uniform vec3 filaments[{OWN + MOST_LAYERS}];
uniform float deep;
in vec3 at, n;
in float below;
flat in int material;
out vec4 result;
""" + LIT + f"""
void main() {{
    if (material == {LINE}) {{ result = vec4({LINE_COLOUR[0]}, {LINE_COLOUR[1]}, {LINE_COLOUR[2]}, 1.0); return; }}
    if (material == {OUTLINE}) {{ result = vec4({OUTLINE_COLOUR[0]}, {OUTLINE_COLOUR[1]}, {OUTLINE_COLOUR[2]}, 1.0); return; }}
    bool stone = (material >= {LAND} && material < {UNMAPPED} || material >= {OWN}) && below > deep;           // the tiler's paint_walls: the colour on top runs down a little way (coast walls: below = 0, all the way)
    result = vec4(lit(filaments[stone ? {LAND} : material], n, at) * (below < 0.0 ? {IN_A_HOLE} : 1.0), 1.0);
}}"""


def _corners(x, y, z, metres=0.0, direction=(0, 0, 1), below=0.0, below_metres=0.0, material=SEA):
    parts = np.broadcast_arrays(x, y, z, metres, *direction, below, below_metres, material)
    return np.stack(parts, axis=-1).astype(np.float32)


def _quads(a, b, c, d):
    return np.stack([a, b, c, a, c, d], axis=1).reshape(-1, NUMBERS)


def lines(tile):
    """The other tiles, along the top and the bottom of their base, and down where seams end: n x NUMBERS, two rows each."""
    x, y = tile.others[..., 0].ravel(), tile.others[..., 1].ravel()
    if isinstance(tile, KeysPicture):                               # round each key, and the plates
        out = [_corners(*edge.reshape(-1, 2).T, z, thick, material=OUTLINE) for edge, high, high_thick in ((tile.outlines, tile.high_mm, 0), (tile.layout_outlines, 0, 1))
               for z, thick in ((0, 0), (high, high_thick))]
        return np.concatenate([*out, _corners(x, y, 0, material=LINE)])
    (a, b), (bottom, top) = np.repeat(tile.posts, 2, axis=0).T, (0.0, tile.base_mm)
    sunk = -0.15 if isinstance(tile, LayoutPicture) else 0.0        # a little into the sheets, which have outlines of their own in the same places
    out = [*(_corners(x, y, z, down, material=LINE) for z, down in ((top, 0), (bottom, sunk))), _corners(a, b, np.tile([bottom, top], len(tile.posts)), material=LINE)]
    if isinstance(tile, LayoutPicture):
        x, y = tile.outlines.reshape(-1, 2).T
        out += [_corners(x, y, 0, down, material=OUTLINE) for down in (0, -1)]
    return np.concatenate(out)


def _outward(edge):
    d = edge[:, 1, :2] - edge[:, 0, :2]
    d = d / np.maximum(np.hypot(*d.T), 1e-9)[:, None]
    return d[:, 1], -d[:, 0], 0.0


def _prisms(faces, edges, bottom, top):
    """Flat things with straight walls. bottom, top: (mm, how many times the thickness of the layout), which takes the place of metres of land here."""
    x, y = np.moveaxis(faces, 2, 0)
    (ax, ay), (bx, by), n = edges[:, 0].T, edges[:, 1].T, _outward(edges)
    return np.concatenate([*(_corners(x, y, *z, (0, 0, up)).reshape(-1, NUMBERS) for z, up in ((top, 1), (bottom, -1))),
                           _quads(*(_corners(x, y, *z, n) for x, y, z in ((ax, ay, bottom), (bx, by, bottom), (bx, by, top), (ax, ay, top))))])


def mesh(tile):
    """Triangles of all but the land's surface, as n x NUMBERS (see there); three rows each."""
    if isinstance(tile, LayoutPicture):                             # right under the tiles
        return _prisms(tile.faces, tile.edges, (0, -1), (0, 0))
    if isinstance(tile, KeysPicture):
        return np.concatenate([_prisms(tile.faces, tile.edges, (0, 0), (tile.high_mm, 0)), _prisms(tile.layout_faces, tile.layout_edges, (0, 0), (0, 1))])
    base = tile.base_mm
    half = base / 2

    def arc(past):
        """Half the thickness of the tile so many mm past the outermost border, and how much of the radius that is: layout.bullnose_levels."""
        if not tile.rim_mm:
            return np.full(np.shape(past), half), 1.0
        radius = (half * half + tile.rim_mm ** 2) / (2 * tile.rim_mm)
        in_from_edge = np.clip(tile.rim_mm - past, 0, tile.rim_mm)
        h = np.sqrt(np.maximum(2 * radius * in_from_edge - in_from_edge ** 2, 0))
        return h, h / radius

    sea = base + tile.raise_mm
    out = [_corners(tile.sea[:, :, 0], tile.sea[:, :, 1], sea).reshape(-1, NUMBERS)]
    if tile.raise_mm:                                               # the rim, and the raised part's edge: the base's colour
        (ax, ay), (bx, by), n = tile.raised[:, 0].T, tile.raised[:, 1].T, _outward(tile.raised)
        out.append(_corners(tile.flat[:, :, 0], tile.flat[:, :, 1], base).reshape(-1, NUMBERS))
        out.append(_quads(*(_corners(x, y, z, 0, n) for x, y, z in ((ax, ay, base), (bx, by, base), (bx, by, sea), (ax, ay, sea)))))
    if len(tile.sides):
        (ax, ay, a), (bx, by, b) = tile.sides[:, 0].T, tile.sides[:, 1].T
        n, (ha, _), (hb, _) = _outward(tile.sides), arc(a), arc(b)
        out.append(_quads(_corners(ax, ay, half - ha, 0, n), _corners(bx, by, half - hb, 0, n), _corners(bx, by, half + hb, 0, n), _corners(ax, ay, half + ha, 0, n)))
    x, y, z = np.moveaxis(tile.back, 2, 0)
    out.append(_corners(x, y, z, 0, (0, 0, -1), np.where(z > 0, -1, 0)).reshape(-1, NUMBERS))
    if len(tile.back_walls):
        (ax, ay, z0), (bx, by, z1) = tile.back_walls[:, 0].T, tile.back_walls[:, 1].T
        n, dark = _outward(tile.back_walls), np.where(z0 == 0, -1, 0)                                       # those that begin higher up are above a pocket
        out.append(_quads(*(_corners(x, y, z, 0, n, dark) for x, y, z in ((ax, ay, z0), (bx, by, z0), (bx, by, z1), (ax, ay, z1)))))
    if len(tile.marks):
        out.append(_corners(tile.marks[:, :, 0], tile.marks[:, :, 1], -0.02, 0, (0, 0, -1), 0, 0, MARK).reshape(-1, NUMBERS))
    if len(tile.rim_squares):
        x, y, past, east, north = tile.rim.T
        h, up = arc(past)
        flat = np.sqrt(np.maximum(1 - up * up, 0))
        for way in (1, -1):                                         # the upper half and the lower one
            out.append(_quads(*np.moveaxis(_corners(x, y, half + way * h, 0, (east * flat, north * flat, way * up))[tile.rim_squares], 1, 0)))
    if len(tile.walls):
        (ax, ay, a), (bx, by, b) = tile.walls[:, 0].T, tile.walls[:, 1].T
        n, step = _outward(tile.walls), tile.step_mm
        rows, cols = tile.material.shape                            # the colour just inside, as in paint_walls
        x, y = (((p + q) / 2 - 0.75 * tile.pixel_mm * m) / tile.pixel_mm for p, q, m in ((ax, bx, n[0]), (ay, by, n[1])))
        m = tile.material[np.clip(rows - 1 - np.floor(y).astype(int), 0, rows - 1), np.clip(np.floor(x).astype(int), 0, cols - 1)]
        m = np.where(m > SEA, m, LAND if (tile.material != UNPAINTED).all() else UNPAINTED)
        down, da, db = step, a, b                                   # how far below the top the foot is: stone where more than wall_colour_mm
        if tile.wall_colour_mm > 0:                                 # coast walls: the colour runs all the way down to the sea
            down, da, db = (np.where(tile.coast, 0.0, v) for v in (step, a, b))
        out.append(_quads(_corners(ax, ay, sea, 0, n, down, da, m), _corners(bx, by, sea, 0, n, down, db, m),
                          _corners(bx, by, sea + step, b, n, 0, 0, m), _corners(ax, ay, sea + step, a, n, 0, 0, m)))
    return np.concatenate(out)


class SolidView(QWidget):
    def __init__(self, background):
        super().__init__()
        self.background = QColor(background)
        self.setMinimumHeight(140)
        self.setToolTip("Drag: rotate · Right-drag: pan · Wheel: zoom")
        self.turned, self.up = ANGLE
        self.target, self.away, self.fitted = QVector3D(), 1.0, True
        self.tile, self.rise = None, 1.0
        self.image, self._grip, self._works = None, QPointF(), None
        self._gl = self._frame = None
        self._textures, self._count, self._lines = {}, 0, 0
        self.reach = 1.0

    # ---------------------------------------------------------------- the graphics card
    def start(self):
        """False if this can't be drawn here."""
        if self._works is None:
            try:
                self._works = self._start()
            except (RuntimeError, AttributeError, TypeError, ValueError) as e:
                print(f"No 3D preview: {e}")
                self._works = False
        return self._works

    def _start(self):
        wanted = QSurfaceFormat()
        wanted.setVersion(3, 3)
        wanted.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
        self._gl = QOpenGLContext(self)
        self._gl.setFormat(wanted)
        if not self._gl.create() or self._gl.isOpenGLES() or tuple(self._gl.format().version()) < (3, 3):
            return False
        self._surface = QOffscreenSurface(None, self)
        self._surface.setFormat(self._gl.format())
        self._surface.create()
        if not self._gl.makeCurrent(self._surface):
            return False
        self.f = self._gl.extraFunctions()
        self._land, self._mesh = (self._program(*texts) for texts in ((LAND_CORNERS, LAND_COLOUR), (MESH_CORNERS, MESH_COLOUR)))
        self._nothing, self._corners = QOpenGLVertexArrayObject(self), QOpenGLVertexArrayObject(self)
        self._nothing.create()
        self._corners.create()
        self._buffer = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        self._buffer.create()
        self._corners.bind()
        self._buffer.bind()
        self._mesh.bind()
        for place, (first, n) in enumerate(((0, 4), (4, 3), (7, 3))):
            self._mesh.enableAttributeArray(place)
            self._mesh.setAttributeBuffer(place, GL_FLOAT, first * 4, n, NUMBERS * 4)
        self._corners.release()
        self._buffer.release()
        self._gl.doneCurrent()
        self._gl.aboutToBeDestroyed.connect(self._let_go)
        return True

    def _program(self, corners, colour):
        p = QOpenGLShaderProgram(self)
        if not (p.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, corners) and p.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, colour)
                and p.link()):
            raise RuntimeError(p.log())
        return p

    def _texture(self, name, pixels, kind, source, data, smooth):
        if name in self._textures:
            self._textures.pop(name).destroy()
        t = self._textures[name] = QOpenGLTexture(QOpenGLTexture.Target.Target2D)
        t.setFormat(kind)
        t.setSize(pixels.shape[1], pixels.shape[0])
        t.setMipLevels(t.maximumMipLevels() if smooth else 1)
        t.allocateStorage()
        t.setData(source, data, np.ascontiguousarray(pixels).tobytes())
        t.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
        if smooth:
            t.generateMipMaps()
            t.setMinMagFilters(QOpenGLTexture.Filter.LinearMipMapLinear, QOpenGLTexture.Filter.Linear)
            t.setMaximumAnisotropy(8)
        else:
            t.setMinMagFilters(QOpenGLTexture.Filter.Nearest, QOpenGLTexture.Filter.Nearest)

    def _let_go(self):
        """What is on the card has to go while there is still a way to it."""
        if self._gl.makeCurrent(self._surface):
            for t in self._textures.values():
                t.destroy()
            self._buffer.destroy()
            self._frame = None
            self._gl.doneCurrent()
        self._textures = {}

    # ---------------------------------------------------------------- what to show
    def show_tile(self, tile, colours, exaggeration, thickness=0.0):
        """colours: {name in tile.materials: (r, g, b)}. thickness: of the layout, in mm. None: no tile."""
        new = tile is not self.tile
        self.tile, self.image = tile, None
        if tile is not None:
            flat = isinstance(tile, PLAIN)
            self.rise = thickness if flat else tile.mm_per_m * exaggeration
            self._gl.makeCurrent(self._surface)
            table = np.array([SHEET if flat else colours.get(m, (128, 128, 128)) for m in (MATERIALS if flat else tile.materials)], dtype=np.uint8)
            self._filaments = table
            if new:
                if not flat:
                    self._texture("heights", tile.heights.astype(np.float32), QOpenGLTexture.TextureFormat.R32F, QOpenGLTexture.PixelFormat.Red,
                                  QOpenGLTexture.PixelType.Float32, False)
                corners, others = mesh(tile), lines(tile)
                self._count, self._lines = len(corners), len(others)
                corners = np.concatenate([corners, others])
                places = np.abs(tile.others.reshape(-1, 2) - np.array(tile.size_mm) / 2)
                self.reach = math.hypot(*tile.size_mm, *(places.max(axis=0) if len(places) else (0, 0)))           # nothing is further from the tile's middle
                self._buffer.bind()
                self._buffer.allocate(corners.tobytes(), corners.nbytes)
                self._buffer.release()
            if not flat:
                table = np.column_stack([table, np.full(len(table), 255, dtype=np.uint8)])
                table[:SEA + 1] = 0                                 # see-through: not land
                self._texture("colours", table[tile.material], QOpenGLTexture.TextureFormat.RGBA8_UNorm, QOpenGLTexture.PixelFormat.RGBA,
                              QOpenGLTexture.PixelType.UInt8, True)
            self._gl.doneCurrent()
            if self.fitted:
                self.fit()
        self.update()

    # ---------------------------------------------------------------- where it is seen from
    def _axes(self):
        """To the right, up and towards the eye, on the tile."""
        a, b = math.radians(self.turned), math.radians(self.up)
        return (QVector3D(math.cos(a), math.sin(a), 0), QVector3D(-math.sin(a) * math.sin(b), math.cos(a) * math.sin(b), math.cos(b)),
                QVector3D(math.sin(a) * math.cos(b), -math.cos(a) * math.cos(b), math.sin(b)))

    def _tangents(self):
        t = math.tan(math.radians(FIELD / 2))
        return t * self.width() / max(self.height(), 1), t

    def _high(self):
        if isinstance(self.tile, LayoutPicture):
            return self.tile.base_mm
        if isinstance(self.tile, KeysPicture):
            return max(self.tile.high_mm if self.tile.tile_keys else 0, self.rise if self.tile.layout_keys else 0)
        return self.tile.base_mm + self.tile.raise_mm + self.tile.step_mm + max(self.tile.highest_m, 0) * self.rise

    def _low(self):
        return -self.rise if isinstance(self.tile, LayoutPicture) else 0.0

    def fit(self):
        """All of it in view, at the angle it has."""
        self.fitted = True
        if self.tile is not None:
            t = self.tile
            edge = np.concatenate([a[..., :2].reshape(-1, 2) for a in ((t.outlines, t.others) if isinstance(t, PLAIN) else (t.sides, t.rim))])
            p = np.concatenate([np.insert(edge, 2, z, axis=1) for z in (self._low(), self._high())])
            right, up, near = (np.array(v.toTuple()) for v in self._axes())
            z, shift, away = p @ near, [], []
            for axis, wide in zip((right, up), self._tangents()):   # as near as both edges allow, half way between them
                one, other = (way * (p @ axis) + wide * z for way in (1, -1))
                shift.append((one.max() - other.max()) / 2)
                away.append((one.max() + other.max()) / 2 / wide)
            level = self._plane() - shift[1] * up[2]                # the point looked at lies at sea level or on the back, if the view isn't too flat for that
            down = level / near[2] if abs(near[2]) > 0.3 else z.mean()
            self.target = QVector3D(*(right * shift[0] + up * shift[1] + near * down))
            self.away = 1.04 * max(away) - down
        self._changed()

    def _plane(self):
        if self.up < 0:
            return self._low()
        return 0.0 if isinstance(self.tile, PLAIN) else self.tile.base_mm + self.tile.raise_mm

    def _matrix(self):
        _right, up, near = self._axes()
        eye = self.target + near * self.away
        size = self.reach + (self.target - QVector3D(*(v / 2 for v in self.tile.size_mm), 0)).length() + self._high() - self._low()
        m = QMatrix4x4()
        m.perspective(FIELD, self.width() / max(self.height(), 1), max(self.away - size, self.away / 50), self.away + size)
        m.lookAt(eye, self.target, up)
        return m, eye

    def _changed(self):
        self.image = None
        self.update()

    def _under(self, pos):
        """The place at sea level, or on the back, under the mouse; None if there is none."""
        right, up, near = self._axes()
        wide, tall = self._tangents()
        way = right * ((2 * pos.x() / self.width() - 1) * wide) + up * ((1 - 2 * pos.y() / self.height()) * tall) - near
        eye = self.target + near * self.away
        t = (self._plane() - eye.z()) / way.z() if abs(way.z()) > 1e-3 else 0
        return eye + way * t if 0 < t < 5 * self.away else None

    # ---------------------------------------------------------------- drawing
    def render(self, w, h):
        """The tile as it is seen now, w x h pixels."""
        self._gl.makeCurrent(self._surface)
        if self._frame is None or self._frame.size() != QSize(w, h):
            how = QOpenGLFramebufferObjectFormat()
            how.setSamples(4)
            how.setAttachment(QOpenGLFramebufferObject.Attachment.Depth)
            self._frame = QOpenGLFramebufferObject(QSize(w, h), how)
        f, t = self.f, self.tile
        flat = isinstance(t, PLAIN)
        self._frame.bind()
        f.glViewport(0, 0, w, h)
        f.glEnable(GL_DEPTH_TEST)
        f.glEnable(GL_MULTISAMPLE)
        f.glClearColor(self.background.redF(), self.background.greenF(), self.background.blueF(), 1)
        f.glClear(GL_CLEAR)
        view, eye = self._matrix()
        p = self._mesh
        p.bind()
        p.setUniformValue(p.uniformLocation("view"), view)
        p.setUniformValue(p.uniformLocation("eye"), eye)
        p.setUniformValue1f(p.uniformLocation("rise"), self.rise)
        p.setUniformValue1f(p.uniformLocation("deep"), 0.0 if flat else t.wall_colour_mm)
        for i, (r, g, b) in enumerate(self._filaments / 255):
            p.setUniformValue(p.uniformLocation(f"filaments[{i}]"), QVector3D(r, g, b))
        self._corners.bind()
        if flat:                                                    # a hair further away, or they would half cover the lines that lie on them
            f.glEnable(GL_POLYGON_OFFSET_FILL)
            f.glPolygonOffset(1, 1)
        f.glDrawArrays(GL_TRIANGLES, 0, self._count)
        f.glDisable(GL_POLYGON_OFFSET_FILL)
        if self._lines:
            f.glDrawArrays(GL_LINES, self._count, self._lines)
        self._corners.release()
        if not flat and len(t.walls):
            p, (rows, cols) = self._land, t.heights.shape
            every = -(-max(rows, cols) // MOST_ROWS)
            p.bind()
            p.setUniformValue(p.uniformLocation("view"), view)
            p.setUniformValue(p.uniformLocation("eye"), eye)
            for name, value in (("sea", t.base_mm + t.raise_mm), ("rise", self.rise), ("lift", t.step_mm)):
                p.setUniformValue1f(p.uniformLocation(name), value)
            p.setUniformValue(p.uniformLocation("lattice"), *(float(v) for v in t.lattice))
            p.setUniformValue(p.uniformLocation("size"), *(float(v) for v in t.size_mm))
            for name, value in (("every", every), ("heights", 0), ("colours", 1)):
                p.setUniformValue1i(p.uniformLocation(name), value)
            self._textures["heights"].bind(0)
            self._textures["colours"].bind(1)
            self._nothing.bind()
            f.glDrawArraysInstanced(GL_TRIANGLE_STRIP, 0, 2 * ((cols - 2) // every + 2), (rows - 2) // every + 1)
            self._nothing.release()
        self._frame.release()
        image = self._frame.toImage()
        self._gl.doneCurrent()
        return image

    def paintEvent(self, event):
        painter = QPainter(self)
        if self.tile is None:
            painter.fillRect(self.rect(), self.background)
            return
        if self.image is None:
            sharp = self.devicePixelRatioF()
            self.image = self.render(max(1, round(self.width() * sharp)), max(1, round(self.height() * sharp)))
        painter.drawImage(self.rect(), self.image)
        if isinstance(self.tile, KeysPicture):
            return
        # which way north is
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        right, up, _near = self._axes()
        centre, way = QPointF(self.width() - 32, 34), QPointF(right.y(), -up.y())
        across = QPointF(-right.x(), up.x()) * 0.28
        painter.setPen(QPen(QColor("#404040"), 1))
        painter.setBrush(QColor("#404040"))
        painter.drawPolygon(QPolygonF([centre + way * 14, centre - way * 10 + across * 22, centre - way * 5, centre - way * 10 - across * 22]))
        at = centre + way * 23
        painter.drawText(round(at.x()) - 10, round(at.y()) - 10, 20, 20, Qt.AlignmentFlag.AlignCenter, "N")

    # ---------------------------------------------------------------- the mouse
    def mousePressEvent(self, event):
        self._grip = event.position()

    def mouseMoveEvent(self, event):
        if self.tile is None:
            return
        d, self._grip = event.position() - self._grip, event.position()
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.turned = (self.turned - d.x() * 0.4) % 360
            self.up = min(max(self.up + d.y() * 0.4, -90.0), 90.0)
        elif event.buttons() & (Qt.MouseButton.RightButton | Qt.MouseButton.MiddleButton):
            right, up, _near = self._axes()
            a_pixel = 2 * self._tangents()[1] * self.away / self.height()
            self.target += (up * d.y() - right * d.x()) * a_pixel
        else:
            return
        self.fitted = False
        self._changed()

    def wheelEvent(self, event):
        steps = event.angleDelta().y() / 120
        if not steps or self.tile is None:
            return
        size = math.hypot(*self.tile.size_mm)
        factor = min(max(self.away * 0.8 ** steps, size / 100), max(size, self.reach) * 6) / self.away
        at = self._under(event.position())
        if at is not None:
            self.target = at + (self.target - at) * factor          # what is under the mouse stays there
        self.away *= factor
        self.fitted = False
        self._changed()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.image = None
        if self.fitted:
            self.fit()
