"""The bow-tie connectors: where they go, the Connectors node, hand-made ones, and the pockets and keys the tiler makes of them."""
import geopandas as gpd
import numpy as np
import pytest
import shapely
from shapely import affinity
from shapely.geometry import box

import os
import time

from synthetic import make_project, prepare, project, run, tiler_config
from tiler.core.build_tiles import build, tile_status
from tiler.core.layout import Bowtie, bowtie_pockets, bowtie_points_mm, key_shapes, load_bowties, place_bowties

B = Bowtie(20, 15, 20, 3)


def placed(cells, border=None, b=B):
    """At 1 unit per mm."""
    grid = gpd.GeoDataFrame(geometry=cells)
    return place_bowties(1.0, b, grid, border or shapely.union_all(cells))


def test_where_they_go():
    (one,), unplaced, edges = placed([box(0, 0, 90, 80), box(90, 0, 200, 80)])
    assert (edges, unplaced, one.size, one.rows) == (1, [], "full", (0, 1))
    assert one.shape.bounds == pytest.approx((80, 30, 100, 50), abs=0.05)      # the middle of the edge, half in each
    two, _, _ = placed([box(0, 0, 90, 200), box(90, 0, 200, 200)])   # longer than 5 x the width
    assert [k.shape.centroid.y for k in two] == pytest.approx([50, 150], abs=0.05)
    assert len(placed([box(0, 0, 90, 200), box(90, 0, 200, 200)], b=B._replace(two_from=0))[0]) == 1
    (small,), _, _ = placed([box(0, 0, 90, 20), box(90, 0, 200, 20)])
    assert small.size == "0.5x" and small.shape.bounds == pytest.approx((85, 5, 95, 15), abs=0.05)
    assert placed([box(0, 0, 90, 8), box(90, 0, 200, 8)])[:2] == ([], [(0, 1)])
    assert placed([box(0, 0, 90, 20), box(90, 0, 200, 20)], b=B._replace(smaller=()))[1] == [(0, 1)]
    assert placed([box(0, 0, 50, 50), box(50, 50, 99, 99)])[2] == 0  # only a corner in common


def test_same_key_at_another_angle(tmp_path):
    cfg = tiler_config(project(tmp_path))
    key = shapely.Polygon(bowtie_points_mm(B))
    on_map = [affinity.translate(affinity.rotate(affinity.scale(k, cfg.MM_TO_M, cfg.MM_TO_M, origin=(0, 0)), a), 9_000, 4_000)
              for k, a in ((key, 0), (key, 17), (key, 90), (box(-5, -9, 5, 9), 40), (key, 203))]
    shapes = key_shapes(cfg, on_map)
    assert [n for _, n in shapes] == [4, 1] and [round(s.area) for s, _ in shapes] == [350, 180]


def test_node_hand_edits_and_tiles(tmp_path, capsys):
    """Made after the grid; a drawn connector gets a pocket and a key of its own shape; depth and clearance count for hand-made ones, too."""
    path, _ = make_project(tmp_path)
    g = prepare(tmp_path, connectors=True)
    g.set("keys", "two_from_widths", 0)
    g.save()
    assert "4 connectors on 4 of 4 shared edges" in run("tiler.core.graph", tmp_path, "--to", "keys")
    made = tmp_path / "interim" / "keys" / "connectors.gpkg"
    cfg = tiler_config(path, BOWTIES_PATH=str(made))
    keys, mm = gpd.read_file(made), cfg.MM_TO_M
    assert sorted(keys.tiles) == ["1/2", "1/3", "2/4", "3/4"] and set(keys["size"]) == {"full"}
    assert np.allclose([k.length / mm for k in keys.geometry], shapely.Polygon(bowtie_points_mm(Bowtie(8, 6, 8, 3))).length)

    mine = keys.geometry[0].centroid.buffer(5 * mm, quad_segs=2)     # one changed, one in the middle of a tile
    lone = affinity.translate(keys.geometry[0], 9 * mm, 4 * mm)
    gpd.GeoDataFrame(geometry=[mine, *keys.geometry[1:], lone], crs=keys.crs).to_file(made, layer="connectors", driver="GPKG")
    os.utime(made, (time.time() + 5, time.time() + 5))
    g.set("keys", "length_mm", 7.0)
    g.save()
    assert "edited by hand: kept" in run("tiler.core.graph", tmp_path, "--to", "keys")
    cfg = tiler_config(path, BOWTIES_PATH=str(made), DOVETAIL_CLEARANCE_MM=0.1)
    pockets, used, without = bowtie_pockets(cfg, gpd.read_file(cfg.GRID_PATH), load_bowties(cfg))
    assert len(used) == 4 and len(without) == 1 and [len(p) for p in pockets.values()] == [2] * 4
    assert pockets[0][0].contains(used[0]) and pockets[0][0].boundary.distance(used[0]) == pytest.approx(0.1 * mm, rel=1e-3)
    build(cfg)
    out = capsys.readouterr().out
    assert "4 bow-tie connectors in 2 sizes" in out and "1 bow-tie connector in connectors.gpkg in fewer than two tiles" in out and "4 built" in out, out
    assert "WATERTIGHT" not in out and (tmp_path / "tiles" / "dovetail_keys.3mf").is_file()
    assert {t.state for t in tile_status(cfg)[0][:4]} == {"current"}
    assert {t.state for t in tile_status(tiler_config(path, BOWTIES_PATH=str(made), DOVETAIL_CLEARANCE_MM=0.1, DOVETAIL_HEIGHT_MM=6.0))[0][:4]} == {"outdated"}


def test_settings_that_cannot_work(tmp_path):
    path, _ = make_project(tmp_path, variant="full")
    g = prepare(tmp_path, connectors=True, now=False)
    for key, value in (("waist_mm", 8.0), ("length_mm", 0)):
        was = g.settings("keys")[key]
        g.set("keys", key, value)
        assert g.problems("keys"), key
        g.set("keys", key, was)
    with pytest.raises(SystemExit, match="below BASE_MM"):
        tiler_config(path, DOVETAIL_HEIGHT_MM=10.0, BOWTIES_PATH=str(tmp_path / "x.gpkg"))


def test_old_project_is_not_built_without_them(tmp_path):
    """The on/off setting of before: no tiles without connectors by surprise."""
    path = project(tmp_path)
    assert "Connectors node" in tile_status(tiler_config(path, DOVETAIL_ENABLED=True))[1]
    assert "Connectors node" not in tile_status(tiler_config(path, DOVETAIL_ENABLED=False))[1]
