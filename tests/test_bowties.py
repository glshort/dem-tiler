"""The bow-tie connectors: where they go, the prep stage, hand-made ones, and the pockets and keys the tiler makes of them."""
import geopandas as gpd
import numpy as np
import pytest
import shapely
from shapely import affinity
from shapely.geometry import box

from synthetic import BOWTIES, make_project
from test_pipeline import run
from tiler.core.build_tiles import build, tile_status
from tiler.core.config import load_config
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
    cfg = load_config(make_project(tmp_path)[0])
    key = shapely.Polygon(bowtie_points_mm(B))
    on_map = [affinity.translate(affinity.rotate(affinity.scale(k, cfg.MM_TO_M, cfg.MM_TO_M, origin=(0, 0)), a), 9_000, 4_000)
              for k, a in ((key, 0), (key, 17), (key, 90), (box(-5, -9, 5, 9), 40), (key, 203))]
    shapes = key_shapes(cfg, on_map)
    assert [n for _, n in shapes] == [4, 1] and [round(s.area) for s, _ in shapes] == [350, 180]


def test_stage_hand_edits_and_tiles(tmp_path, capsys):
    """Made after the grid; a drawn connector gets a pocket and a key of its own shape; depth and clearance count for hand-made ones, too."""
    path, prep = make_project(tmp_path, overrides={"paths": {"BOWTIES_PATH": "interim/bowties.gpkg"}})
    section = "\n[bowties]\n" + "\n".join(f"{k} = {v}" for k, v in BOWTIES.items()) + "\nBOWTIE_TWO_FROM_WIDTHS = 0\n"
    prep.write_text(prep.read_text(encoding="utf-8") + section, encoding="utf-8")
    assert "4 connectors on 4 of 4 shared edges" in run("tiler.core.prep_inputs", prep)
    cfg, made = load_config(path), tmp_path / "interim" / "bowties.gpkg"
    keys, mm = gpd.read_file(made), cfg.MM_TO_M
    assert sorted(keys.tiles) == ["1/2", "1/3", "2/4", "3/4"] and set(keys["size"]) == {"full"}
    assert np.allclose([k.length / mm for k in keys.geometry], shapely.Polygon(bowtie_points_mm(Bowtie(8, 6, 8, 3))).length)

    mine = keys.geometry[0].centroid.buffer(5 * mm, quad_segs=2)     # one changed, one in the middle of a tile
    lone = affinity.translate(keys.geometry[0], 9 * mm, 4 * mm)
    gpd.GeoDataFrame(geometry=[mine, *keys.geometry[1:], lone], crs=keys.crs).to_file(made, layer="bowties", driver="GPKG")
    prep.write_text(prep.read_text(encoding="utf-8").replace("BOWTIE_LENGTH_MM = 8.0", "BOWTIE_LENGTH_MM = 7.0"), encoding="utf-8")
    assert "your hand-edited bowties.gpkg is kept" in run("tiler.core.prep_inputs", prep, "--only", "bowties")
    path.write_text(path.read_text(encoding="utf-8").replace("DOVETAIL_CLEARANCE_MM = 0.0", "DOVETAIL_CLEARANCE_MM = 0.1"), encoding="utf-8")
    cfg = load_config(path)
    pockets, used, without = bowtie_pockets(cfg, gpd.read_file(cfg.GRID_PATH), load_bowties(cfg))
    assert len(used) == 4 and len(without) == 1 and [len(p) for p in pockets.values()] == [2] * 4
    assert pockets[0][0].contains(used[0]) and pockets[0][0].boundary.distance(used[0]) == pytest.approx(0.1 * mm, rel=1e-3)
    build(cfg)
    out = capsys.readouterr().out
    assert "4 bow-tie connectors in 2 sizes" in out and "1 bow-tie connector in bowties.gpkg in fewer than two tiles" in out and "4 built" in out, out
    assert "WATERTIGHT" not in out and (tmp_path / "tiles" / "dovetail_keys.3mf").is_file()
    assert {t.state for t in tile_status(cfg)[0][:4]} == {"current"}
    path.write_text(path.read_text(encoding="utf-8").replace("DOVETAIL_HEIGHT_MM = 7.4", "DOVETAIL_HEIGHT_MM = 6.0"), encoding="utf-8")
    assert {t.state for t in tile_status(load_config(path))[0][:4]} == {"outdated"}


def test_settings_that_cannot_work(tmp_path):
    path, prep = make_project(tmp_path, variant="full")
    good = prep.read_text(encoding="utf-8")
    for old, new, why in (("WAIST_MM = 6.0", "WAIST_MM = 8.0", "BOWTIE_WAIST_MM"), ("LENGTH_MM = 8.0", "LENGTH_MM = 0", "BOWTIE_LENGTH_MM")):
        prep.write_text(good.replace(f"BOWTIE_{old}", f"BOWTIE_{new}"), encoding="utf-8")
        assert why in run("tiler.core.prep_inputs", prep, "--status")
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("DOVETAIL_HEIGHT_MM = 7.4", "DOVETAIL_HEIGHT_MM = 10.0"), encoding="utf-8")
    with pytest.raises(SystemExit, match="below BASE_MM"):
        load_config(path)


def test_old_project_is_not_built_without_them(tmp_path):
    """The on/off setting of before: no tiles without connectors by surprise."""
    path, _ = make_project(tmp_path)
    path.write_text(path.read_text(encoding="utf-8").replace("[dovetail]", "[dovetail]\nDOVETAIL_ENABLED = true\nDOVETAIL_WIDTH_MM = 20.0"), encoding="utf-8")
    assert "prep stage now" in tile_status(load_config(path))[1]
    path.write_text(path.read_text(encoding="utf-8").replace("DOVETAIL_ENABLED = true", "DOVETAIL_ENABLED = false"), encoding="utf-8")
    assert "prep stage now" not in tile_status(load_config(path))[1]
