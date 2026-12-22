"""The tile preview: the same land, heights and colours as the tile that is built."""
import subprocess
import sys
import zipfile
from xml.etree import ElementTree

import numpy as np
import pytest

from synthetic import ROOT, project as prepared, run, tiler_config
from test_graph_tiles import tiles_graph
from tiler.core import build_tiles, tile_preview
from tiler.core.nodes.tiles import graph_config
from tiler.core.tile_preview import MATERIALS, picture, read_tile


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    return prepared(tmp_path_factory.mktemp("map"), variant="full")


def at(tile, cfg, dx, dy, east=True, north=True):
    """What lies dx, dy metres from the island's centre, where four tiles meet. east, north: which of them this one is."""
    h, w = tile.material.shape
    pixel = tile.pixel_mm * cfg.MM_TO_M
    col = int(dx / pixel) if east else w - 1 - int(-dx / pixel)
    row = h - 1 - int(dy / pixel) if north else int(-dy / pixel)
    return MATERIALS[tile.material[row, col]]


def test_every_colour_is_in_its_place(project):
    cfg = tiler_config(project)
    tile = read_tile(cfg, "4")                                       # north-east
    for place, what in (((500, 500), "SURFACE_ICE_FILAMENT"), ((4_000, 3_000), "SURFACE_WATER_FILAMENT"), ((6_000, 500), "ALL_VEG_FILAMENT"),
                        ((1_000, 9_000), "LAND_BASE_FILAMENT"), ((14_000, 10_000), "BAMBU_SEA_FILAMENT")):
        assert at(tile, cfg, *place) == what
    assert at(read_tile(cfg, "tile_03"), cfg, -4_500, 300, east=False) == "FOREST_FILAMENT"
    south_east = read_tile(cfg, "2")
    assert at(south_east, cfg, 15_000, -3_000, north=False) == "UNMAPPED_FILAMENT"
    h, w = tile.material.shape
    assert (w * tile.pixel_mm, h * tile.pixel_mm) == tile.size_mm and 40 <= tile.size_mm[0] < 44 and 30 <= tile.size_mm[1] < 34      # with the rounded edge


def test_layers_drawn_on_unmapped_land(project, tmp_path):
    """A layer switched on for unmapped land shows there instead of the unmapped colour, in the preview and in what the tiler paints."""
    import geopandas as gpd
    from shapely.geometry import box
    from synthetic import CENTRE, CRS
    cx, cy = CENTRE
    ice = box(cx + 13_000, cy - 5_000, cx + 17_000, cy - 1_000)
    gpd.GeoDataFrame(geometry=[ice], crs=CRS).to_file(tmp_path / "ice.gpkg", driver="GPKG")
    off = tiler_config(project, SURFACE_ICE_PATH=str(tmp_path / "ice.gpkg"))
    on = tiler_config(project, SURFACE_ICE_PATH=str(tmp_path / "ice.gpkg"), ICE_IN_UNMAPPED=True)
    assert at(read_tile(off, "2"), off, 15_000, -3_000, north=False) == "UNMAPPED_FILAMENT"
    tile = read_tile(on, "2")
    assert at(tile, on, 15_000, -3_000, north=False) == "SURFACE_ICE_FILAMENT"
    assert at(tile, on, 15_000, -7_000, north=False) == "UNMAPPED_FILAMENT"       # unmapped land outside the glacier
    assert at(read_tile(on, "4"), on, 6_000, 500) == "ALL_VEG_FILAMENT"           # the rest as before

    unmapped = box(cx + 10_000, 0, cx + 20_000, cy)
    assert build_tiles.unmapped_paint(off, unmapped, {"ICE": ice}) is unmapped
    assert build_tiles.unmapped_paint(on, unmapped, {"ICE": ice}).equals(unmapped.difference(ice))
    assert build_tiles.unmapped_paint(on, unmapped, {"ICE": None, "WATER": ice}) is unmapped      # WATER_IN_UNMAPPED is off
    assert build_tiles.tile_signature(off) != build_tiles.tile_signature(on)
    assert build_tiles.tile_signature(off) == build_tiles.tile_signature(tiler_config(project, SURFACE_ICE_PATH=str(tmp_path / "ice.gpkg"),
                                                                                    WATER_IN_UNMAPPED=False))


def test_as_high_and_as_wide_as_the_tile_that_is_built(project):
    cfg = tiler_config(project)
    tile = read_tile(cfg, "4")
    build_tiles.build(cfg, tiles=["4"])
    V, F, _, paint = build_tiles.read_tile_3mf(build_tiles.output_path(cfg, "tile_04"))
    assert V[:, 2].max() - cfg.SEA_Z == pytest.approx(tile.highest_mm(cfg.VERT_EXAG), abs=0.05)
    assert sorted(np.ptp(V[:, :2], axis=0)) == pytest.approx(sorted(tile.size_mm), abs=0.2)
    tri = V[F]
    flat = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])[:, 2] / 2
    land = flat[(flat > 0) & (tri[:, :, 2].mean(axis=1) > cfg.SEA_Z + 0.01)].sum()
    assert (tile.material > tile_preview.SEA).sum() * tile.pixel_mm ** 2 == pytest.approx(land, rel=0.01)


@pytest.mark.parametrize("rounded", [True, False])
def test_the_shape_in_3d(project, rounded):
    """Sides, rounded edge, walls and sea, as the app draws them, against the tile that is built."""
    solid = pytest.importorskip("tiler.ui.solid")
    cfg = tiler_config(project, BULLNOSE_ENABLED=rounded, OUTPUT_FOLDER=str(project.parent / f"tiles_{rounded}"))
    tile = read_tile(cfg, "4")
    build_tiles.build(cfg, tiles=["4"])
    V, F, _, _ = build_tiles.read_tile_3mf(build_tiles.output_path(cfg, "tile_04"))
    m = solid.mesh(tile).astype(float)
    at, rise = m[:, :3].copy(), tile.mm_per_m * cfg.VERT_EXAG
    at[:, 2] += m[:, 3] * rise
    w, h = tile.size_mm
    assert at[:, :2].min() > -0.01 and at[:, 0].max() < w + 0.01 and at[:, 1].max() < h + 0.01 and at[:, 2].min() == pytest.approx(0, abs=0.03)      # the marks stand out a little
    assert at[:, 2].max() <= cfg.SEA_Z + tile.highest_mm(cfg.VERT_EXAG) + 0.01
    assert (len(tile.rim) > 0) == rounded == (tile.rim_mm > 0)

    # every wall looks away from the solid: a step from it, the way its direction says, leads out of the land or the tile
    middle = tile.walls[:, :, :2].mean(axis=1)
    out = np.stack(solid._outward(tile.walls)[:2], axis=1)
    rows, cols = tile.material.shape
    def land(p):
        c, r = np.floor(p[:, 0] / tile.pixel_mm).astype(int), rows - 1 - np.floor(p[:, 1] / tile.pixel_mm).astype(int)
        there = (c >= 0) & (c < cols) & (r >= 0) & (r < rows)
        return there & (tile.material[np.clip(r, 0, rows - 1), np.clip(c, 0, cols - 1)] > tile_preview.SEA)
    assert land(middle - 0.2 * out).mean() > 0.97 and land(middle + 0.2 * out).mean() < 0.03
    # coast walls look onto the tile's sea (their colour runs down to it), seams out of the tile (only wall_colour_mm down)
    p = middle + 0.2 * out
    c, r = np.floor(p[:, 0] / tile.pixel_mm).astype(int), rows - 1 - np.floor(p[:, 1] / tile.pixel_mm).astype(int)
    beyond = np.where((c >= 0) & (c < cols) & (r >= 0) & (r < rows), tile.material[np.clip(r, 0, rows - 1), np.clip(c, 0, cols - 1)], 0)
    assert tile.coast.shape == (len(tile.walls),) and tile.coast.any() and not tile.coast.all()
    assert (beyond[tile.coast] == tile_preview.SEA).mean() > 0.97 and (beyond[~tile.coast] == 0).mean() > 0.97

    # as wide as the real one at every height: the same rounding, or none
    base = at[(m[:, 9] == tile_preview.SEA) & (m[:, 4:6] != 0).any(axis=1) & (m[:, 7] == 0) & (np.abs(at[:, 1] - h / 2) < h / 4)]                    # two sides of it: the seam and the outer edge
    heights = np.unique(np.round(V[:, 2], 2))
    seen = 0
    for z in heights[heights < cfg.SEA_Z - 0.02]:
        level = V[np.abs(V[:, 2] - z) < 0.006]
        wide = np.ptp(level[:, :2], axis=0).max()
        if wide > 38:                                                # else the top of holes or marks
            mine = base[np.abs(base[:, 2] - z) < 0.5]
            past = np.interp(z, *mine[mine[:, 0] > w / 2][np.argsort(mine[mine[:, 0] > w / 2][:, 2])][:, [2, 0]].T) if rounded else w
            assert wide == pytest.approx(past, abs=0.15), z             # the rim is made of squares of 0.2 mm
            seen += 1
    assert seen >= (9 if rounded else 1)

    # the back: number and arrow, holes and pockets have the size and depth they have on the print
    def area(a, b, c):
        (x, y), (u, v) = (b - a).T, (c - a).T
        return np.abs(x * v - y * u).sum() / 2
    tri = V[F]
    level = np.ptp(tri[:, :, 2], axis=1) < 1e-4
    down = level & (np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])[:, 2] < 0)
    def real(z):
        return area(*np.moveaxis(tri[down & (np.abs(tri[:, 0, 2] - z) < 1e-3)][:, :, :2], 1, 0))
    def mine(z):
        return area(*np.moveaxis(tile.back[np.abs(tile.back[:, 0, 2] - z) < 1e-3][:, :, :2], 1, 0))
    marks = area(*np.moveaxis(tile.marks, 1, 0))
    assert marks > 5 and marks == pytest.approx(real(cfg.MARK_DEPTH_MM), rel=0.02)
    assert mine(0) - marks == pytest.approx(real(0), rel=0.002)
    assert cfg.MOUNT_HOLE_DEPTH_MM == cfg.DOVETAIL_HEIGHT_MM and mine(cfg.DOVETAIL_HEIGHT_MM) == pytest.approx(real(cfg.DOVETAIL_HEIGHT_MM), rel=0.01) and mine(
        cfg.DOVETAIL_HEIGHT_MM) > np.pi * 2.7 ** 2
    over = tile.back_walls[tile.back_walls[:, 0, 2] > 0]             # above the pockets, where they are open at the side
    assert len(over) and (over[:, 0, 2] == np.float32(cfg.DOVETAIL_HEIGHT_MM)).all() and (over[:, 1, 2] == cfg.BASE_MM).all()


def across_openings(tile):
    """How many pieces of the tile's sides stand in the open side of a pocket."""
    n, middle = 0, tile.sides[:, :, :2].mean(axis=1)
    for a, b in tile.back_walls[tile.back_walls[:, 0, 2] > 0][:, :, :2]:
        long = np.hypot(*(b - a))
        if long < 0.1:
            continue
        along, beside = (b - a) / long, middle - a
        n += ((np.abs(beside @ (-along[1], along[0])) < 0.01) & (beside @ along > 0.05) & (beside @ along < long - 0.05)).sum()
    return n


def test_pockets_are_open_at_the_side(project):
    from shapely.geometry import Polygon
    cfg = tiler_config(project)
    assert [across_openings(read_tile(cfg, name)) for name in "1234"] == [0] * 4
    # a slanted seam, where the corners of a pocket can't lie exactly on it
    tile = Polygon([(0, 0), (100, 7), (93, 61), (-3, 55)])
    pocket = Polygon([(31.3, -5), (44.7, -5), (47.1, 11.3), (29.9, 12.7)])
    sides, back, walls = tile_preview._underside(tile, tile, [(pocket, 7.4)], 10.0, 1.0)
    over = walls[walls[:, 0, 2] > 0]
    assert len(over) == 1 and 13 < np.hypot(*(over[0, 1] - over[0, 0])[:2]) < 16
    assert np.hypot(*(sides[:, 1] - sides[:, 0]).T).sum() == pytest.approx(tile.length - np.hypot(*(over[0, 1] - over[0, 0])[:2]), abs=0.01)


def test_drawn_by_the_graphics_card(project, layout_border, tmp_path):
    """In a process of its own, with the system's real screen: the other tests run without one."""
    tile_preview.save(read_tile(tiler_config(project), "4"), tmp_path / "t.npz")
    tile_preview.save(tile_preview.read_layout(tiler_config(project, OVERHANG_PATH=layout_border)), tmp_path / "l.npz")
    tile_preview.save(tile_preview.read_keys(tiler_config(project, OVERHANG_PATH=layout_border)), tmp_path / "k.npz")
    code = """
import sys
from PySide6.QtWidgets import QApplication
from tiler.core import tile_preview
from tiler.ui.solid import SolidView
app = QApplication([])
v = SolidView("#dcdcdc")
v.resize(400, 300)
if not v.start():
    sys.exit(77)
tile = tile_preview.load(sys.argv[1])
colours = {m: (40 * i % 256, 90, 250 - 25 * i) for i, m in enumerate(tile_preview.MATERIALS)}
v.show_tile(tile, colours, 2.0)
v.turned, v.up = 0.0, 90.0
v.fit()
far = v.render(400, 300)
assert far.pixelColor(2, 2).getRgb()[:3] == (220, 220, 220)
seen = {far.pixelColor(x, y).getRgb()[:3] for x in range(0, 400, 4) for y in range(0, 300, 4)}
assert len(seen) > 20, seen
def dark(tile):
    v.show_tile(tile, colours, 2.0)
    v.away *= 2.5
    im = v.render(400, 300)
    return sum(max(im.pixelColor(x, y).getRgb()[:3]) < 190 for x in range(400) for y in range(300))
assert dark(tile) > dark(tile._replace(others=tile.others[:0])) + 200
v.show_tile(tile, colours, 2.0)
v.show_tile(tile._replace(others=tile.others[:0]), colours, 2.0)           # alone: the lines of the others go on past the picture
v.turned, v.up = 30.0, 20.0
v.fit()
image = v.render(400, 300)
grey = [(x, y) for x in range(400) for y in range(300) if image.pixelColor(x, y).getRgb()[:3] != (220, 220, 220)]
xs, ys = zip(*grey)
assert min(xs) > 0 and max(xs) < 399 and min(ys) > 0 and max(ys) < 299 and (max(xs) - min(xs) > 300 or max(ys) - min(ys) > 225), (min(xs), max(xs), min(ys), max(ys))
def white(image):
    return sum(min(image.pixelColor(x, y).getRgb()[:3]) > 225 for x in range(400) for y in range(300))
v.show_tile(tile, colours, 2.0)
assert not white(v.render(400, 300))
v.turned, v.up = 180.0, -90.0
v.fit()
assert not white(v.render(400, 300))
v.show_tile(tile, colours | {"MARK_FILAMENT": (255, 255, 255)}, 2.0)
assert white(v.render(400, 300)) > 100
layout = tile_preview.load(sys.argv[2])
v.show_tile(layout, colours, 2.0, 3.0)
for up in (90.0, -90.0):
    v.turned, v.up = 0.0, up
    v.fit()
    image = v.render(400, 300)
    seen = [image.pixelColor(x, y) for x in range(400) for y in range(300)]
    assert sum(len({c.red(), c.green(), c.blue()}) == 1 for c in seen) == len(seen)        # nothing but grey
    assert sum(100 < c.red() < 160 for c in seen) > 30000 and sum(c.red() < 90 for c in seen) > 300
v.show_tile(tile_preview.load(sys.argv[3]), colours, 2.0, 3.0)
v.turned, v.up = 0.0, 40.0
v.fit()
v.resize(400, 300)
image = v.render(400, 300)
assert sum(80 < image.pixelColor(x, y).red() < 160 for x in range(400) for y in range(300)) > 100
v.grab()                                                             # its arrow for north is left out
v.show_tile(tile, colours, 2.0)                                      # and back
v.turned, v.up = 0.0, -90.0
v.fit()
image = v.render(400, 300)
assert any(image.pixelColor(x, 150).red() != image.pixelColor(x, 150).blue() for x in range(400))
v.show_tile(None, None, 0)
"""
    import os
    env = {k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"}
    if sys.platform == "linux" and not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        pytest.skip("no screen")
    r = subprocess.run([sys.executable, "-c", code, str(tmp_path / "t.npz"), str(tmp_path / "l.npz"), str(tmp_path / "k.npz")], cwd=ROOT, env=env, capture_output=True, text=True)
    if r.returncode == 77:
        pytest.skip("no OpenGL 3.3 here")
    assert r.returncode == 0, r.stdout + r.stderr


def test_light_and_exaggeration(project):
    """Lit from the north-west; with another exaggeration only the slopes change."""
    cfg = tiler_config(project)
    colours = {m: (100, 100, 100) for m in MATERIALS}
    bright = {}
    for name in "23":                                               # south-east and north-west of the summit
        tile = read_tile(cfg, name)
        land = tile.material > tile_preview.SEA
        plain, steep = (picture(tile, colours, x) for x in (0.001, 4))
        assert set(plain[land][:, 0]) <= {89, 90} and (plain[~land & (tile.material > 0)] == steep[~land & (tile.material > 0)]).all()
        assert not plain[tile.material == 0][:, 3].any()
        bright[name] = steep[land][:, 0].mean()
    assert bright["3"] > 92 > 85 > bright["2"]
    assert tile.highest_mm(4) - tile.step_mm == pytest.approx(2 * (tile.highest_mm(2) - tile.step_mm))


def test_the_other_tiles_as_lines(project):
    """The outermost border (80 x 60 mm) and the edges between the tiles, without what belongs to this one."""
    cfg = tiler_config(project)
    for name, west, south in (("4", 0, 0), ("1", -40, -30)):         # where this tile's south-west corner lies from the middle of the map
        tile = read_tile(cfg, name)
        left, bottom = (tile.size_mm[0] - 40 if west else 0), (tile.size_mm[1] - 30 if south else 0)           # the rounded edge lies further out
        lines = tile.others - (left, bottom) + (west, south)
        assert np.abs(lines).max(axis=(0, 1)) == pytest.approx([40, 30], abs=0.3)
        # posts: where the two seams meet the border, but not at this tile's own corners
        assert sorted(np.round(tile.posts - (left, bottom) + (west, south), 1).tolist()) == ([[-40, 0], [0, -30]] if name == "4" else [[0, 30], [40, 0]])
        ends = np.abs(lines)
        on_border = (np.abs(ends[..., 0] - 40) < 0.3).all(axis=1) | (np.abs(ends[..., 1] - 30) < 0.3).all(axis=1)
        between = (ends[..., 0] < 0.3).all(axis=1) | (ends[..., 1] < 0.3).all(axis=1)
        long = np.hypot(*(lines[:, 1] - lines[:, 0]).T)
        assert (on_border | between).all() and long[on_border].sum() == pytest.approx(280 - 70, abs=1) and long[between].sum() == pytest.approx(70, abs=1)


@pytest.fixture(scope="module")
def layout_border(project):
    """2 mm inside the outermost border."""
    import geopandas as gpd
    cfg = tiler_config(project)
    sea = gpd.read_file(cfg.BORDER_PATH).to_crs(cfg.CRS)
    path = project.parent / "layout_border_of_test.gpkg"
    sea.geometry.buffer(-2 * cfg.MM_TO_M, join_style=2).to_file(path)
    return str(path)


def volumes(path):
    """Of everything in a 3MF, in mm3."""
    out = []
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            for m in ElementTree.fromstring(z.read(name)).iterfind(".//{*}mesh") if name.endswith(".model") else ():
                p = np.array([[float(v.get(k)) for k in "xyz"] for v in m.iterfind(".//{*}vertex")])
                a, b, c = np.moveaxis(p[[[int(t.get(k)) for k in ("v1", "v2", "v3")] for t in m.iterfind(".//{*}triangle")]], 1, 0)
                out.append((np.cross(a, b) * c).sum() / 6)
    return out


def test_the_keys_of_the_connectors(project, layout_border):
    """As many, as big and as thick as those in the file, on plates; those that go with the layout next to them."""
    solid = pytest.importorskip("tiler.ui.solid")
    cfg = tiler_config(project, OVERHANG_PATH=layout_border, OUTPUT_FOLDER=str(project.parent / "tiles_keys"))
    keys = tile_preview.read_keys(cfg)
    build_tiles.build(cfg, tiles=["bowties"])
    built = volumes(build_tiles.output_path(cfg, "bowties"))
    assert [f.name for f in (project.parent / "tiles_keys").iterdir()] == ["dovetail_keys.3mf"]
    assert keys.tile_keys == len(built) == 6 and 0 < keys.layout_keys <= 6 and keys.plates == 2 and keys.size_mm == pytest.approx((770, 320))

    def solid_volume(t, thickness):
        m = solid.mesh(t).astype(float)
        tri = (m[:, :3] + m[:, 3:4] * [0, 0, thickness]).reshape(-1, 3, 3)
        n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        n *= np.where((n * m[::3, 4:7]).sum(axis=1) < 0, -1, 1)[:, None]
        assert tri[..., 2].min() == 0
        return (tri.mean(axis=1) * n).sum() / 6
    one = sum(built) / 6 / keys.high_mm                              # they are all the same here
    assert solid_volume(keys, 0.0) == pytest.approx(sum(built), rel=1e-3)
    assert solid_volume(keys, 3.0) - solid_volume(keys, 0.0) == pytest.approx(3 * one * keys.layout_keys, rel=1e-3)
    assert keys.faces[..., 0].max() < 350 < 350 * 1.2 < keys.layout_faces[..., 0].min()          # each on its own plate
    assert tile_preview.read_keys(tiler_config(project, OVERHANG_PATH="")).layout_keys == 0
    assert (tile_preview.layout_picture(keys, (150, 150, 150), (20, 20, 20))[..., 3] > 0).any()


def test_the_layout(project, layout_border):
    """All sheets where they belong, with the shapes of the layout that is built, under the lines of all tiles."""
    solid = pytest.importorskip("tiler.ui.solid")
    cfg = tiler_config(project, OVERHANG_PATH=layout_border, MARK_ID_ENABLED=True, MARK_ARROW_ENABLED=True, OUTPUT_FOLDER=str(project.parent / "tiles_layout"))
    layout = tile_preview.read_layout(cfg)
    assert layout.sheets == 4 and layout.size_mm == pytest.approx((80, 60), abs=0.3)
    assert layout.faces.min(axis=(0, 1)) == pytest.approx([2, 2], abs=0.2) and layout.faces.max(axis=(0, 1)) == pytest.approx([78, 58], abs=0.2)
    assert sorted(np.round(layout.posts).tolist()) == [[0, 30], [40, 0], [40, 30], [40, 60], [80, 30]]

    def area(triangles):
        (x, y), (u, v) = (triangles[:, 1] - triangles[:, 0]).T, (triangles[:, 2] - triangles[:, 0]).T
        return np.abs(x * v - y * u).sum() / 2
    def quarter(i):                                                  # tile i + 1: from the south-west, row by row
        middle = layout.faces.mean(axis=1)
        return area(layout.faces[((middle[:, 0] > 40) == bool(i % 2)) & ((middle[:, 1] > 30) == bool(i // 2))])
    build_tiles.build(cfg, tiles=["layout"])
    built = sorted((v / cfg.TEMPLATES_HEIGHT_MM for v in volumes(build_tiles.output_path(cfg, "layout"))), reverse=True)[:4]          # the rest are the keys
    assert sorted(map(quarter, range(4)), reverse=True) == pytest.approx(built, rel=0.002)
    plain = tile_preview.read_layout(tiler_config(project, OVERHANG_PATH=layout_border, MARK_ID_ENABLED=False, MARK_ARROW_ENABLED=False))
    assert area(plain.faces) > area(layout.faces) + 10               # number and arrow are cut through
    alone = {key: area(tile_preview.read_layout(tiler_config(project, OVERHANG_PATH=layout_border, **{key: True, other: False})).faces)
             for key, other in (("MARK_ID_ENABLED", "MARK_ARROW_ENABLED"), ("MARK_ARROW_ENABLED", "MARK_ID_ENABLED"))}
    assert all(area(layout.faces) + 1 < a < area(plain.faces) - 1 for a in alone.values())       # each switch on its own
    cut = area(plain.faces) - area(layout.faces)
    assert sum(area(plain.faces) - a for a in alone.values()) >= 0.99 * cut                    # alone, each at least as big as together

    m = solid.mesh(layout)                                           # as drawn: from its thickness below the tiles up to them, closed all round
    assert set(m[:, 2]) == {0} and set(m[:, 3]) == {0, -1}
    tri = (m[:, :3] + m[:, 3:4] * [0, 0, 3.0]).reshape(-1, 3, 3).astype(float)
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    n *= np.where((n * m[::3, 4:7]).sum(axis=1) < 0, -1, 1)[:, None]           # outward
    assert (tri.mean(axis=1) * n).sum() / 6 == pytest.approx(3 * area(layout.faces), rel=0.001)
    heights = solid.lines(layout)
    assert heights[:, 2].max() == cfg.BASE_MM and (heights[:, 9] == solid.OUTLINE).sum() == 4 * len(layout.outlines)

    flat = tile_preview.layout_picture(layout, (150, 150, 150), (20, 20, 20))
    assert (flat[..., 0] == 150).mean() == pytest.approx(area(layout.faces) / 4800, abs=0.02) and (flat[..., 0] == 20).any() and flat[5, 5, 3] == 0


def test_one_filament_without_painting(project):
    tile = read_tile(tiler_config(project, OUTPUT_FORMAT="stl"), "4")
    assert set(np.unique(tile.material)) <= {0, tile_preview.SEA, tile_preview.UNPAINTED} and tile.highest_m > 0
    assert MATERIALS[tile_preview.UNPAINTED] == MATERIALS[tile_preview.SEA] and MATERIALS[tile_preview.UNMAPPED] == "UNMAPPED_FILAMENT"


def test_command_line(tmp_path):
    """For a Build Tiles node of a graph, from the results of the nodes before it."""
    tiles_graph(tmp_path)
    for node in ("paint", "dem", "holes"):                              # all that Build Tiles reads, but not itself
        run("tiler.core.graph", tmp_path, "--to", node)
    out = tmp_path / "t.npz"
    cmd = [sys.executable, "-m", "tiler.core.tile_preview", str(tmp_path), "--node", "build", "--out", str(out), "--tile"]
    subprocess.run([*cmd, "4"], cwd=ROOT, check=True, capture_output=True)
    cfg = graph_config(tmp_path, "build")
    a, b = tile_preview.load(out), read_tile(cfg, "4")
    assert all((x == y).all() if isinstance(x, np.ndarray) else x == y for x, y in zip(a, b)) and isinstance(a.pixel_mm, float)
    subprocess.run([*cmd, "layout"], cwd=ROOT, check=True, capture_output=True)
    a, b = tile_preview.load(out), tile_preview.read_layout(cfg)
    assert isinstance(a, tile_preview.LayoutPicture) and all((x == y).all() if isinstance(x, np.ndarray) else x == y for x, y in zip(a, b))
    subprocess.run([*cmd, "bowties"], cwd=ROOT, check=True, capture_output=True)
    assert isinstance(tile_preview.load(out), tile_preview.KeysPicture)
    bad = subprocess.run([*cmd, "9"], cwd=ROOT, capture_output=True, text=True)
    assert bad.returncode and "There is no tile '9'" in bad.stderr
