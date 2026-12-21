"""The outermost border and the tile grid: their geometry on simple shapes, and a map made without any of its own."""
import json
import subprocess
import sys
import zipfile
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import pytest
import shapely
import trimesh
from shapely.geometry import LineString, Point, Polygon, box

from synthetic import CENTRE, CRS, make_project
from test_pipeline import ROOT, run
from tiler.core.build_tiles import build
from tiler.core.config import load_config
from tiler.core.layout import bullnose_levels, check_grid, plate_check, tile_areas, unprinted_parts_mm2
from tiler.core.outline import map_outline
from tiler.core.tile_grid import largest_tile_mm, make_grid

SIZES = dict(margin=40_000, close=100_000, simplify=10_000, passes=4, tol=500)


def country(turn=0):
    """Wavy coasts in the west, north and south; a straight border in the east, as between Alaska and Canada."""
    t = np.linspace(0, 1, 60)
    wave = 15_000 * np.sin(t * 40)
    west, north = np.column_stack([wave, t * 900_000]), np.column_stack([t * 800_000, 900_000 + wave * t * (1 - t) * 4])
    south = np.column_stack([800_000 * (1 - t), wave * t * (1 - t) * 4])
    return shapely.affinity.rotate(Polygon(np.vstack([west, north[1:], south[:-1]])), turn, origin=(0, 0))


@pytest.mark.parametrize("turn", [0, 11, 20, 65, 90, 155, 200])
def test_outline_follows_a_straight_border(turn):
    line, report = map_outline(country(turn), min_straight=110_000, **SIZES)
    assert line.geom_type == "Polygon" and line.is_valid and not line.interiors and line.contains(country(turn)) and len(report["straight"]) == 1
    back = shapely.affinity.rotate(line, -turn, origin=(0, 0))
    edge = LineString([(840_000, 20_000), (840_000, 880_000)])        # dead straight at the full distance, up to the corners
    assert shapely.hausdorff_distance(edge, back.boundary.intersection(edge.buffer(5_000, cap_style="flat"))) < 2_000
    assert back.distance(Point(840_000, 910_000)) < 1_000 and back.distance(Point(840_000, -10_000)) < 1_000
    assert back.bounds[2] == pytest.approx(840_000, abs=500)
    rounded, report = map_outline(country(turn), min_straight=0, **SIZES)
    assert report["straight"] == [] and shapely.affinity.rotate(rounded, -turn, origin=(0, 0)).distance(Point(840_000, 930_000)) > 5_000


@pytest.mark.parametrize("turn", [0, 11, 20, 65, 90, 155, 200])
def test_no_notch_where_a_straight_border_ends(turn):
    """Other land joins at one end of the border, like the Alaskan panhandle: the exact line goes over into the smooth one without a dent."""
    land = shapely.affinity.rotate(shapely.union(country(), box(700_000, -60_000, 1_500_000, 90_000)), turn, origin=(0, 0))
    line, report = map_outline(land, min_straight=110_000, **SIZES)
    assert any(g.length > 600_000 for g in report["straight"]) and line.geom_type == "Polygon" and line.is_valid
    assert line.boundary.distance(land) > 0.75 * SIZES["margin"]
    c = shapely.get_coordinates(shapely.affinity.rotate(line, -turn, origin=(0, 0)).exterior)
    c = c[(c[:, 0] > 830_000) & (c[:, 0] < 900_000) & (c[:, 1] > 130_000) & (c[:, 1] < 800_000)]
    assert (np.diff(c[:, 0]) * np.sign(c[-1, 0] - c[0, 0]) >= -100).all()         # only ever outwards
    d = np.diff(c, axis=0)
    turns = np.abs((np.diff(np.degrees(np.arctan2(d[:, 1], d[:, 0]))) + 180) % 360 - 180)
    assert len(c) > 10 and turns.max() < 10                          # and no kink


@pytest.mark.parametrize("smooth", [5_000, 10_000])
def test_smoothing_never_cuts_into_the_land(smooth):
    """A margin small next to the smoothing (New York at 10 mm with 5 mm of smoothing lost its NE corner): the smoothing gives way."""
    land = Polygon([(0, 0), (500_000, 0), (500_000, 60_000), (420_000, 200_000), (300_000, 260_000), (60_000, 250_000), (0, 120_000)])
    line, report = map_outline(land, margin=10_000, close=55_000, simplify=smooth, passes=4, min_straight=0, tol=250)
    assert line.contains(land) and line.boundary.distance(land) >= 5_000 and report["smooth_share"] != 1.0
    wide, report = map_outline(land, margin=40_000, close=55_000, simplify=5_000, passes=4, min_straight=0, tol=250)
    assert report["smooth_share"] == 1.0                                          # room enough: as asked


def test_outline_bridges_bays_and_leaves_out_far_islands():
    land = country().difference(box(300_000, -50_000, 400_000, 400_000)).union(Point(-600_000, 400_000).buffer(20_000)).union(
        Point(-60_000, 400_000).buffer(8_000))
    line, report = map_outline(land, min_straight=110_000, min_part=0.05, **SIZES)
    assert line.contains(box(300_000, 0, 400_000, 400_000)) and line.contains(Point(-60_000, 400_000)) and not line.intersects(Point(-600_000, 400_000))
    assert len(report["dropped"]) == 1
    everything, _ = map_outline(land, min_straight=110_000, **SIZES)
    assert len(shapely.get_parts(everything)) == 2


def test_grid_covers_the_outline_and_fits():
    outline = Point(0, 0).buffer(1_000).union(box(0, -100, 2_300, 100))
    sizes = largest_tile_mm(300, 320, 5, 50)
    assert sizes == [(290, 260), (240, 310)]
    cells, held, graticule = make_grid(outline, sizes, 3, 0.1)
    assert not graticule
    assert shapely.union_all(cells).contains(outline.buffer(3)) and sum(c.area for c in cells) == pytest.approx(shapely.union_all(cells).area)
    for c, g in zip(cells, held):
        w, h = (g.bounds[2] - g.bounds[0], g.bounds[3] - g.bounds[1])
        assert any(min(w, h) <= min(s) + 1e-6 and max(w, h) <= max(s) + 1e-6 for s in sizes) and c.intersects(outline)
    one, *_ = make_grid(box(0, 0, 200, 200), sizes, 3, 0.1)
    assert len(one) == 1
    assert largest_tile_mm(50, 60, 5, 60) == []


def test_grid_leaves_room_for_the_prime_tower(tmp_path):
    """Every tile passes the check of the app and the tiler: the tower is as big as the Studio template says, and the tile at the turn the tiler picks."""
    path, _ = make_project(tmp_path)
    with zipfile.ZipFile(tmp_path / "template.3mf", "w") as z:
        z.writestr("Metadata/project_settings.config", json.dumps({"enable_prime_tower": "1", "prime_tower_width": "60", "prime_tower_brim_width": "-1"}))
    cfg = load_config(path, PRIME_TOWER_AUTOPLACE=True, BAMBU_TEMPLATE_3MF=str(tmp_path / "template.3mf"))
    mm = cfg.MM_TO_M
    outline = box(0, 0, 253 * mm, 253 * mm)                          # like the tiles of Iowa that got through
    problem = plate_check(cfg, outline)

    def problems(strip, printable):
        sizes = [(w * mm, d * mm) for w, d in largest_tile_mm(300, 320, 5, strip)]
        return [problem(c) for c in make_grid(outline, sizes, 3 * mm, 0, None, printable)[0]]
    old = problems(50, None)                                         # a strip for a tower of some size
    assert len(old) == 1 and "prime tower" in old[0]
    assert problems(0, lambda cell: not problem(cell)) == ["", ""]
    assert make_grid(outline, [(290 * mm, 310 * mm)], 3 * mm, 0, None, lambda cell: False) is None


def test_islands_close_together_are_one_group():
    """A coast drawn without a margin is many outlines close together (Norway: 66): islands less than two reaches apart stay with the land they lie
    off, or with each other, and no tile is left empty."""
    sizes = [(290, 260), (240, 310)]
    main = box(0, 0, 1_000, 800)
    skerries = [Point(1_004 + 7 * i, 400).buffer(2) for i in range(5)]          # 2 mm off the coast and 3 mm apart: reach 3
    far = [Point(-400, 500).buffer(60), Point(-400, 625).buffer(60)]            # two islands 5 mm apart, far off: a tile together
    cells, held, _ = make_grid(shapely.union_all([main, *skerries, *far]), sizes, 3, 0.1)
    assert all(not g.is_empty for g in held) and all(not c.is_empty for c in cells)
    assert sum(g.intersects(far[0]) for g in held) == 1 and next(g for g in held if g.intersects(far[0])).intersects(far[1])
    assert all(any(g.contains(s) for g in held) or sum(g.intersects(s) for g in held) > 1 for s in skerries)


def test_islands_get_their_own_tiles():
    sizes = [(290, 260), (240, 310)]
    main, near, far = box(0, 0, 1_000, 800), Point(-80, 400).buffer(60), Point(-400, 500).buffer(100)
    cells, held, _ = make_grid(shapely.union_all([main, near, far]), sizes, 3, 0.1)
    plain, *_ = make_grid(main, sizes, 3, 0.1)
    assert len(cells) == len(plain) + 2
    for island in (near, far):
        assert [c.covers(island) for c in cells].count(True) == 1 and sum(c.intersects(island) for c in cells) == 1
    assert not any(c.intersects(main) for c in cells[-2:]) and shapely.union_all(cells).covers(shapely.union_all([main, near, far]).buffer(3))
    assert sum(c.area for c in cells) == pytest.approx(shapely.union_all(cells).area) and all(len(shapely.get_parts(g)) == 1 for g in held)


def outline_at(lon, lat, crs, w=1_500_000, h=900_000):
    from pyproj import Transformer
    x, y = Transformer.from_crs(4326, crs, always_xy=True).transform(lon, lat)
    return shapely.affinity.scale(Point(x, y).buffer(1), w / 2, h / 2)


@pytest.mark.parametrize("lon, lat, crs", [
    (-150, 64, 3338), (-178, 60, 3338),                       # the second one crosses the 180th meridian
    (-93, 42, 26915), (25, -29, "+proj=laea +lat_0=-29 +lon_0=20 +units=m"), (20, 1, 3857),
    (40, 78, "+proj=stere +lat_0=90 +lon_0=0 +units=m"), (178, -41, "+proj=tmerc +lon_0=173 +units=m")])
def test_grid_follows_meridians_and_parallels(lon, lat, crs):
    """One grid: the same longitudes in every row, the same latitudes in every column, anywhere on Earth."""
    from pyproj import Transformer
    outline, sizes = outline_at(lon, lat, crs), [(290_000, 260_000), (240_000, 310_000)]
    cells, held, graticule = make_grid(outline, sizes, 3_000, 0, crs)
    assert graticule and shapely.union_all(cells).covers(outline)
    assert sum(c.area for c in cells) == pytest.approx(shapely.union_all(cells).area, rel=1e-6)
    back = Transformer.from_crs(crs, 4326, always_xy=True)
    lons, lats = set(), set()
    for c, g in zip(cells, held):
        assert len(c.exterior.coords) == 5                    # straight from corner to corner
        x, y = back.transform(*np.array(c.exterior.coords)[:-1].T)
        us, vs = sorted({round(v % 360, 5) for v in x}), sorted({round(v, 5) for v in y})
        assert len(us) == len(vs) == 2
        lons.update(us)
        lats.update(vs)
        assert min(np.ptp(shapely.get_coordinates(shapely.affinity.rotate(g, t)), axis=0).max() for t in np.arange(0, 180, 0.5)) <= 310_000 * 1.001
    assert (len(lons) - 1) * (len(lats) - 1) >= len(cells) > 6
    assert len(cells) < 2.5 * outline.area / (290_000 * 260_000)


def test_grid_around_a_pole_follows_the_map():
    crs = "+proj=stere +lat_0=90 +lon_0=0 +units=m"
    outline, sizes = Point(50_000, 0).buffer(700_000), [(290_000, 260_000), (240_000, 310_000)]
    cells, _, graticule = make_grid(outline, sizes, 3_000, 0.1, crs)
    assert not graticule and [c.equals(d) for c, d in zip(cells, make_grid(outline, sizes, 3_000, 0.1)[0])] == [True] * len(cells)


def test_map_without_border_and_grid(tmp_path):
    """Both are made from the land, the size of the print is right, and the tiler builds from them, a far-off island included."""
    cfg, prep = make_project(tmp_path, overrides={"paths": {"BORDER_PATH": "interim/outer_border.gpkg", "GRID_PATH": "interim/tile_grid.gpkg",
                                                            "OVERHANG_PATH": "interim/outer_border.gpkg"},
                                                  "plate_fitting": {"DUAL_W_MM": 100.0, "DUAL_D_MM": 90.0}})
    for name in ("outer_border", "tiles", "land_source"):
        (tmp_path / f"{name}.gpkg").unlink()
    cx, cy = CENTRE
    land = [Point(cx, cy).buffer(11_000), Point(cx - 33_000, cy).buffer(2_000)]
    gpd.GeoDataFrame(geometry=land, crs=CRS).to_file(tmp_path / "land_source.gpkg", driver="GPKG")
    text = prep.read_text(encoding="utf-8")
    prep.write_text(text + '''
[outer_border]
BORDER_MARGIN_MM = 8.0
BORDER_CLOSE_GAPS_MM = 2.0
BORDER_SMOOTH_MM = 0.5
BORDER_SMOOTH_PASSES = 3
BORDER_STRAIGHT_MIN_MM = 60.0
BORDER_MIN_PART_PERCENT = 0

[tile_grid]
GRID_TILE_MARGIN_MM = 2.0
GRID_JOIN_BELOW_PERCENT = 10.0
''', encoding="utf-8")
    assert "Land mask: waiting for Outermost border" in run("tiler.core.prep_inputs", prep, "--status")
    out = run("tiler.core.prep_inputs", prep)
    border, grid = (gpd.read_file(tmp_path / "interim" / f"{n}.gpkg") for n in ("outer_border", "tile_grid"))
    c = load_config(cfg)
    x0, y0, x1, y1 = border.total_bounds
    assert (x1 - x0) / c.MM_TO_M == pytest.approx(80) and (x1 - x0 - 46_000) / 2 / c.MM_TO_M == pytest.approx(8, abs=0.5), out
    assert list(grid.tile_id) == list(range(1, len(grid) + 1)) and grid.union_all().contains(border.union_all())
    assert len(border) == 2 and grid.geometry.iloc[-1].contains(land[1]) and not grid.geometry.iloc[:-1].intersects(land[1]).any()
    again = run("tiler.core.prep_inputs", prep)
    assert all(f"{s}: up to date" in again for s in ("Outermost border", "Land mask", "DEM", "Tile grid"))
    other = run("tiler.core.prep_inputs", prep, "--status", "--with", '{"PRINT_SIZE_MM": 70}')
    assert "Outermost border: out of date" in other and "Tile grid: out of date" in other
    build(c)
    assert len(list((tmp_path / "tiles").glob("*.3mf"))) == len(grid) > 1
    # Grid layout: written out as the default it changes nothing; rectangular cells are upright rectangles of the map
    text = prep.read_text(encoding="utf-8").replace("[tile_grid]\n", '[tile_grid]\nGRID_LINES = "latlon"\n')
    prep.write_text(text, encoding="utf-8")
    assert "Tile grid: up to date" in run("tiler.core.prep_inputs", prep, "--status")
    prep.write_text(text.replace('GRID_LINES = "latlon"', 'GRID_LINES = "rectangular"'), encoding="utf-8")
    assert "Tile grid: out of date" in run("tiler.core.prep_inputs", prep, "--status")
    out = run("tiler.core.prep_inputs", prep, "--only", "tile_grid")
    square = gpd.read_file(tmp_path / "interim" / "tile_grid.gpkg")
    assert "meridians and parallels" not in out and square.union_all().contains(border.union_all())
    island = square.geometry.iloc[-1]                     # the far-off island's own tile is cut out of its neighbours
    assert all(g.union(island).intersection(g.envelope).equals(g.envelope) for g in square.geometry.iloc[:-1]), out
    prep.write_text(text.replace('GRID_LINES = "latlon"', 'GRID_LINES = "diagonal"'), encoding="utf-8")
    r = subprocess.run([sys.executable, "-m", "tiler.core.prep_inputs", str(prep), "--status"], cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    assert r.returncode == 1 and "GRID_LINES must be one of" in r.stderr


def test_tile_status_without_border_or_grid(tmp_path):
    """Before those prep stages have run: one sentence about what is missing, no traceback."""
    cfg, _ = make_project(tmp_path)
    for name, text in (("tiles", "There is no tile grid yet"), ("outer_border", "There is no outermost border yet")):
        (tmp_path / f"{name}.gpkg").unlink()
        r = subprocess.run([sys.executable, "-m", "tiler.core.build_tiles", str(cfg), "--status"], cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        assert r.returncode == 1 and r.stderr.startswith(text) and "Traceback" not in r.stderr, r.stderr


def test_mismatched_path_is_reported(tmp_path):
    """The stage never writes a border that nothing uses."""
    _, prep = make_project(tmp_path)
    prep.write_text(prep.read_text(encoding="utf-8") + "\n[tile_grid]\nGRID_TILE_MARGIN_MM = 5.0\nGRID_JOIN_BELOW_PERCENT = 10.0\n", encoding="utf-8")
    out = run("tiler.core.prep_inputs", prep, "--status")
    assert "Tile grid: GRID_PATH in project.toml is tiles.gpkg" in out and "Land mask: not run yet" in out


def test_growing_in_pieces_gives_the_same_shape(monkeypatch, tmp_path):
    """Huge river systems are cut up before they are grown, and big sources are read in portions: both without a trace in the result."""
    from tiler.core import polygons, prep_inputs as prep, prep_tools
    river = shapely.LineString([(x, 3_000 * np.sin(x / 2_000)) for x in range(0, 60_000, 50)]).buffer(400)
    river = river.difference(Point(30_000, 3_000 * np.sin(15)).buffer(200))
    lake = Point(0, 20_000).buffer(3_000)
    whole = prep.buffer_parts([river, lake], 300, 5)
    monkeypatch.setattr(polygons, "PIECE_POINTS", 200)
    pieces = prep.cut_up([river, lake])
    assert len(pieces) > 8 and sum(p.area for p in pieces) == pytest.approx(river.area + lake.area)
    grown = prep.buffer_parts(pieces, 300, 5)
    assert len(grown) == len(whole) == 2
    assert shapely.union_all(grown).symmetric_difference(shapely.union_all(whole)).area < 1e-4 * sum(p.area for p in whole)

    wide = [p.buffer(400) for p in whole]
    shrunk, plain = prep.shrink_parts(wide, 600), [p.buffer(-600, quad_segs=4) for p in wide]
    joined = prep.join_touching(shrunk)
    assert len(shrunk) > 8 and len(joined.geoms) == len(plain) == 2 and joined.is_valid
    assert joined.symmetric_difference(shapely.union_all(plain)).area < 1e-4 * joined.area
    apart = [Point(0, 0).buffer(10), Point(100, 0).buffer(10), Point(15, 0).buffer(10)]
    assert sorted(p.area for p in prep.join_touching(apart).geoms) == pytest.approx(sorted(p.area for p in shapely.union_all(apart).geoms))

    dots = [Point(x, y).buffer(12) for x in range(0, 1_000, 20) for y in range(0, 1_000, 25)] + [Polygon()]      # enough for blocks
    one, blocks = shapely.union_all(dots), prep.union_in_blocks(dots)
    assert blocks.is_valid and blocks.symmetric_difference(one).area < 1e-6 * one.area and len(shapely.get_parts(blocks)) == len(shapely.get_parts(one))

    path = tmp_path / "lakes.gpkg"
    gpd.GeoDataFrame({"kind": ["a", "b"] * 5}, geometry=[Point(i * 3_000, 0).buffer(100 * (i + 1)) for i in range(10)], crs=CRS).to_file(path, driver="GPKG")
    read = [prep.read_union(path, CRS, where="kind = 'b'", min_km2=0.5)]
    for n in (1, 2, 5, 7):
        monkeypatch.setattr(prep_tools, "READ_FEATURES", n)
        read.append(prep.read_union(path, CRS, where="kind = 'b'", min_km2=0.5))
    assert read[0][1] == 4 and all(n == 4 and g.equals_exact(read[0][0]) for g, n in read)


# ---------------------------------------------------------------- the rounded edge and the cells
MM = 500.0                         # metres per mm of print
SEA = box(0, 0, 40_000, 30_000)


def quarters(past):
    """Four cells of SEA that reach this many metres past it."""
    xs, ys = (-past, 20_000, 40_000 + past), (-past, 15_000, 30_000 + past)
    return [box(xs[i], ys[j], xs[i + 1], ys[j + 1]) for j in (0, 1) for i in (0, 1)]


def tiles_of(cells, border=SEA, on=True):
    cfg = SimpleNamespace(BULLNOSE_ENABLED=on, BASE_MM=10.0, BULLNOSE_ROWS=10, MM_TO_M=MM)
    grid = gpd.GeoDataFrame(geometry=cells, crs=CRS)
    outline = border.buffer(bullnose_levels(cfg)[1] * MM, join_style=1) if on else border
    areas = tile_areas(cfg, grid, border)
    return [areas[i].intersection(outline) for i in grid.index], [areas[i] is c for i, c in grid.geometry.items()], unprinted_parts_mm2(cfg, grid, border)


def test_rounded_edge_grows_past_the_cells():
    """The tiles are the same wherever the cells end, on the border or far past it; the edges between them just go on."""
    far, untouched, _ = tiles_of(quarters(2_500))
    assert all(untouched)
    for past in (0, 250, -10):                                       # on the border, half a mm past it, drawn a hair too small
        tiles, _, left = tiles_of(quarters(past))
        assert not left
        for a, b in zip(tiles, far):
            assert a.is_valid and a.geom_type == "Polygon" and a.symmetric_difference(b).area < 1e-3 * MM ** 2
    assert all(tiles_of(quarters(0), on=False)[1])                   # no rounded edge: the cells as they are


def test_rounded_edge_where_the_map_goes_on():
    """Straight cuts where the next part of the map has no cell, and that part is reported, like an island without one."""
    tiles, _, left = tiles_of(quarters(0)[::2])
    whole = [t.intersection(box(-9e3, -9e3, 20_000, 9e4)) for t in tiles_of(quarters(2_500))[0][::2]]
    for a, b in zip(tiles, whole):
        assert a.symmetric_difference(b).area < 0.05 * MM ** 2
    assert left == pytest.approx([2_400])
    island = box(45_000, 0, 50_000, 5_000)
    tiles, _, left = tiles_of(quarters(0), SEA.union(island))
    assert left == pytest.approx([100]) and not any(t.intersects(island) for t in tiles)


def test_tiles_with_cells_on_the_border(tmp_path, capsys):
    """Built and checked for the plate as if the cells reached past the border."""
    made = {}
    for name, past in (("far", 2_500), ("on", 0)):
        path, _ = make_project(tmp_path / name, variant="stl", overrides={"top_edge": {"BULLNOSE_ENABLED": True}, "marks": {"MARK_ID_ENABLED": False, "MARK_ARROW_ENABLED": False}})
        run("tiler.core.prep_inputs", tmp_path / name / "prep.toml")
        gpd.GeoDataFrame({"tile_id": [1, 2, 3, 4]}, geometry=quarters(past), crs=CRS).to_file(tmp_path / name / "tiles.gpkg", driver="GPKG")
        cfg = load_config(path)
        build(cfg)
        out = capsys.readouterr().out
        assert "4 built" in out and "WARNING" not in out and "WATERTIGHT" not in out, out
        made[name] = [trimesh.load(f) for f in sorted((tmp_path / name / "tiles").glob("tile_*.stl"))]
        assert all(check_grid(cfg, gpd.read_file(cfg.GRID_PATH), cfg.BORDER_PATH).fits.values())
    assert len(made["on"]) == 4
    for a, b in zip(made["on"], made["far"]):
        assert np.allclose(a.extents, b.extents, atol=2e-3) and a.volume == pytest.approx(b.volume, rel=1e-4)
