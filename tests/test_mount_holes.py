"""Where the mounting holes go: the rule on simple shapes, then the Mounting Holes node and the tiler on the synthetic map."""
import os
import time

import geopandas as gpd
import pytest
import shapely
from shapely.geometry import LineString, MultiPoint, Point, Polygon, box

from synthetic import make_project, prepare, run, tiler_config
from test_nodes import add
from tiler.core.build_tiles import build
from tiler.core.layout import bowtie_pockets, load_bowties
from tiler.core.mount_holes import place_holes

NONE = Polygon()


def holes(shape, seam=None, taken=NONE):
    """With 30 mm from the edges, 40 mm of overhang, at 1 unit per mm. seam: none given = the whole edge."""
    return place_holes(shape, shape.boundary if seam is None else seam, taken, 30.0, 40.0, 6.0)


def near(points, places, within=2.0):
    return len(points) == len(places) and all(min(p.distance(Point(q)) for p in points) < within for q in places)


def test_one_in_each_corner():
    for w, h in ((300, 200), (200, 120)):
        found, without = holes(box(0, 0, w, h))
        assert not without and near(found, [(30, 30), (w - 30, 30), (30, h - 30), (w - 30, h - 30)])


def test_strip_has_one_at_each_end():
    strip = box(0, 0, 320, 64)                                        # like the tiles of the Aleutians: two seams, coast along both sides
    found, _ = holes(strip, shapely.union_all([LineString([(0, 0), (0, 64)]), LineString([(320, 0), (320, 64)])]))
    assert near(found, [(30, 32), (290, 32)], 5)
    narrow = box(0, 0, 320, 40)                                       # no room for 30 mm: the middle of the strip, still 30 mm from the seams
    found, _ = holes(narrow, shapely.union_all([LineString([(0, 0), (0, 40)]), LineString([(320, 0), (320, 40)])]))
    assert len(found) == 2 and all(12 <= p.y <= 28 and 29 <= p.x <= 291 for p in found) and abs(found[0].x - found[1].x) > 200


def test_round_tile_and_overhang():
    disc = Point(0, 0).buffer(120)
    found, _ = holes(disc)
    band = MultiPoint(found).convex_hull
    assert 3 <= len(found) <= 5 and all(Point(q).distance(band) <= 41 for q in shapely.get_coordinates(disc.buffer(-30)))


def test_small_tiles_and_separate_pieces():
    found, without = holes(box(0, 0, 60, 60))                         # 30 mm would leave one hole, around which it can turn
    assert len(found) == 2 and not without and all(box(0, 0, 60, 60).buffer(-10).contains(p) for p in found)
    assert holes(box(0, 0, 10, 10)) == ([], 1)
    found, without = holes(shapely.union_all([box(0, 0, 200, 200), box(300, 0, 400, 100), box(500, 0, 505, 5)]))
    assert without == 1 and sum(p.x > 250 for p in found) >= 2 and sum(p.x < 250 for p in found) == 4


def test_clear_of_the_connectors():
    key = box(20, 20, 45, 45)
    found, _ = holes(box(0, 0, 300, 200), taken=key)
    assert len(found) == 4 and not any(p.within(key) for p in found) and min(p.distance(Point(30, 30)) for p in found) < 25


def test_node_and_tiler(tmp_path, capsys):
    """Made after the grid and the connectors, clear of them, again when they change, never over moved points; the tiler drills them."""
    path, _ = make_project(tmp_path, variant="stl", overrides={"marks": {"MARK_ID_ENABLED": False, "MARK_ARROW_ENABLED": False}})
    g = prepare(tmp_path, connectors=True, now=False)
    for k, v in (("width_mm", 5.0), ("waist_mm", 3.0), ("length_mm", 5.0), ("wall_mm", 3.0)):
        g.set("keys", k, v)
    add(g, "mounting_holes", "holes", {"grid": "grid", "connectors": "keys"}, edge_mm=8.0, overhang_mm=10.0)
    g.save()
    out = run("tiler.core.graph", tmp_path)
    assert "16 holes in 4 tiles" in out, out
    assert run("tiler.core.graph", tmp_path).startswith("0 of")
    for node, name, there in (("land", "land_mask.gpkg", "land_mask.gpkg"), ("dem", "dem.tif", "dem.tif")):
        (tmp_path / "interim" / there).write_bytes((tmp_path / "interim" / node / name).read_bytes())
    made, keys = tmp_path / "interim" / "holes" / "mounting_holes.gpkg", tmp_path / "interim" / "keys" / "connectors.gpkg"
    cfg = tiler_config(path, MOUNT_POINTS_PATH=str(made), BOWTIES_PATH=str(keys))
    grid, points = gpd.read_file(cfg.GRID_PATH), gpd.read_file(made)
    assert sorted(points.tile) == sorted([str(t) for t in grid.tile_id] * 4)
    pockets = bowtie_pockets(cfg, grid, load_bowties(cfg))[0]
    r = cfg.MOUNT_HOLE_DIAMETER_MM / 2 + 3 - 0.01
    assert all(pockets.values()) and all(p.distance(k) >= r * cfg.MM_TO_M for p in points.geometry for found in pockets.values() for k in found)
    build(cfg)
    out = capsys.readouterr().out
    assert "4 built" in out and "collide" not in out and "WATERTIGHT" not in out, out

    grid.assign(geometry=[g.buffer(-500, join_style="mitre") for g in grid.geometry]).to_file(cfg.GRID_PATH, driver="GPKG")
    points.iloc[1:].to_file(made, layer="mounting_holes", driver="GPKG")
    os.utime(made, (time.time() + 5, time.time() + 5))
    assert "edited by hand: kept" in run("tiler.core.graph", tmp_path)
    assert len(gpd.read_file(made)) == 15
    run("tiler.core.graph", tmp_path, "--to", "holes", "--overwrite-edits-of", "holes")
    assert len(gpd.read_file(made)) == 16 and not set(gpd.read_file(made).geometry) <= set(points.geometry)

    g.set("holes", "edge_mm", 0)
    assert g.problems("holes")
