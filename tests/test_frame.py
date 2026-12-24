"""Frame Picker: sizes of opening, terrain and backer, where the box lies, the flat rim and the raised map of the built tiles, and the swap with Outer Border."""
import json
import subprocess
import sys
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import pytest
import shapely
from pyproj import Transformer
from shapely.geometry import box

from synthetic import ROOT, make_project, run
from test_base import closed, mesh, states
from test_graph import synthetic_graph
from test_graph_layers import add
from test_graph_tiles import tiles_graph
from tiler.core import build_tiles, tile_preview
from tiler.core.graph import Graph, GraphError
from tiler.core.layout import plate_check
from tiler.core.nodes.grid import plate_settings, tower_strip
from tiler.core.nodes.tiles import graph_config
from tiler.core.tile_grid import largest_tile_mm

CRS = "EPSG:3338"


def framed(g, **settings):
    """The graph's Outer Border replaced with a Frame Picker, with 1 mm of clearance and no backer unless settings say otherwise."""
    g.swap("border", "frame_picker")
    for key, value in {"clearance_mm": 1.0, "backer_mm": 0.0, "raise_mm": 0.0, **settings}.items():
        g.set("border", key, value)
    g.save()
    return g


def bounds(folder):
    return gpd.read_file(folder / "interim/border/outer_border.gpkg").to_crs(CRS).total_bounds


def lat_lon(x, y):
    lon, lat = Transformer.from_crs(CRS, 4326, always_xy=True).transform(x, y)
    return f"{lat:.6f}, {lon:.6f}"


def test_sizes_and_place(tmp_path):
    make_project(tmp_path)
    g = framed(synthetic_graph(tmp_path), width_mm=100.0, height_mm=200.0)
    out = run("tiler.core.graph", tmp_path, "--to", "land")
    assert "terrain 98 x 198 mm" in out and "whole print 98 x 198 mm" in out, out
    x0, y0, x1, y1 = bounds(tmp_path)
    assert (y1 - y0) / (x1 - x0) == pytest.approx(198 / 98)
    land = gpd.read_file(tmp_path / "land_source.gpkg").to_crs(CRS).union_all()
    assert box(x0, y0, x1, y1).contains(land)                                     # no place given: all of the land
    frame = g.frame()
    assert frame.page.size_mm == 98 and frame.rim_m == 0 and frame.scale == pytest.approx((x1 - x0) * 1000 / 98)

    g.set("border", "center", lat_lon(22_000, 14_000))
    g.set("border", "ground_width_km", 9.8)
    g.set("border", "backer_mm", 5.0)
    g.save()
    out = run("tiler.core.graph", tmp_path, "--to", "land")
    assert "whole print 110 x 210 mm" in out, out
    assert bounds(tmp_path) == pytest.approx([22_000 - 5_500, 14_000 - 10_500, 22_000 + 5_500, 14_000 + 10_500], abs=1)
    frame = g.frame()
    assert (frame.page.size_mm, frame.page.rim_mm) == (110, 6) and frame.scale == pytest.approx(100_000)
    assert frame.terrain.bounds == pytest.approx([22_000 - 4_900, 14_000 - 9_900, 22_000 + 4_900, 14_000 + 9_900], abs=1)
    kept = gpd.read_file(tmp_path / "interim/land/land_mask.gpkg").to_crs(CRS).union_all()
    assert kept.area > 0 and frame.terrain.buffer(0.01).contains(kept)

    g.set("border", "width_mm", 200.0)                                            # another frame: same middle, same ground
    g.set("border", "backer_mm", 0.0)
    g.save()
    run("tiler.core.graph", tmp_path, "--to", "border")
    x0, y0, x1, y1 = bounds(tmp_path)
    assert (x0 + x1) / 2 == pytest.approx(22_000, abs=1) and x1 - x0 == pytest.approx(9_800, abs=1) and (y1 - y0) / (x1 - x0) == pytest.approx(1)


def test_what_it_says_is_wrong(tmp_path):
    make_project(tmp_path)
    g = synthetic_graph(tmp_path)
    g.set("print", "size_mm", 0.0)
    assert g.problems("print") == ["no print size set yet"]
    framed(g, width_mm=0.0)
    assert g.problems("print") == [] and "opening is not set" in g.problems("border")[0]
    g.set("border", "width_mm", 2.0)
    g.set("border", "height_mm", 50.0)
    assert "leaves nothing" in g.problems("border")[0]
    g.set("border", "width_mm", 40.0)
    g.set("border", "center", "north")
    assert "latitude, longitude" in g.problems("border")[0]
    g.set("border", "center", lat_lon(500_000, 500_000))
    g.set("border", "ground_width_km", 10.0)
    assert g.problems("border") == []
    g.save()
    r = subprocess.run([sys.executable, "-m", "tiler.core.graph", str(tmp_path), "--to", "border"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    assert "no land of the region in the box" in r.stdout + r.stderr
    with pytest.raises(GraphError, match="replace it instead"):
        g.add("border")
    with pytest.raises(GraphError, match="only one Frame Picker"):
        g.add("frame_picker")


def test_new_one_fills_the_plate(tmp_path):
    """Its opening is the biggest whose print, backer included, is one tile beside the prime tower."""
    make_project(tmp_path)
    g = synthetic_graph(tmp_path)
    border = lambda w, h: box(0, 0, w, h)                                          # 1 m = 1 mm
    wide = {}
    for printer in ("H2D", "A1 mini", "P1S", "other"):
        for rounded in (False, True):
            new = Graph(tmp_path, g.text)
            for key, value in {"printer": printer, "template": "", "bed_w_mm": 250.0, "bed_d_mm": 210.0, "rounded_edge": rounded}.items():
                new.set("print", key, value)
            new.swap("border", "frame_picker")
            s = new.settings("border")
            assert (s["clearance_mm"], s["backer_mm"], s["raise_mm"]) == (0, 5, 1) and new.problems("border") == []
            wide[printer, rounded] = s["width_mm"], s["height_mm"]
            cfg = plate_settings(tmp_path, SimpleNamespace(page=SimpleNamespace(**new.kind("print").made(new.ctx("print"))), crs=CRS, scale=1000.0))
            w, h = s["width_mm"] + 10, s["height_mm"] + 10
            assert plate_check(cfg, border(w, h))(border(w, h).buffer(50)) == "" and plate_check(cfg, border(w + 2, h + 2))(border(w + 2, h + 2).buffer(50)) != ""
            zone = [(a * 1.0, b * 1.0) for a, b in largest_tile_mm(cfg.DUAL_W_MM, cfg.DUAL_D_MM, 5.0, tower_strip(cfg, not printer == "other"))]
            assert any(sorted((w + 6, h + 6))[0] <= min(z) and sorted((w + 6, h + 6))[1] <= max(z) for z in zone)
    assert wide["H2D", False] == (215, 294) and wide["A1 mini", False] == (95, 154)

    g.set("print", "template", "")                                                # and the grid made for it is one tile
    g.swap("border", "frame_picker")
    add(g, "tile_grid", "cells", {}, lines="rectangular")
    g.save()
    run("tiler.core.graph", tmp_path, "--to", "cells")
    assert len(gpd.read_file(tmp_path / "interim/cells/tile_grid.gpkg")) == 1


def test_a_new_one_without_print_settings(tmp_path):
    g = Graph(tmp_path)
    g.add("frame_picker", "frame")
    assert g.settings("frame")["width_mm"] == 0 and g.settings("frame")["backer_mm"] == 5
    g.add("print", "print")
    g.connect("print", "frame", "print")
    assert (g.settings("frame")["width_mm"], g.settings("frame")["height_mm"]) == (215, 294)
    g.set("frame", "width_mm", 100.0)
    g.set("frame", "backer_mm", 0.0)
    g.connect("print", "frame", "print")                                          # what is set stays
    assert (g.settings("frame")["width_mm"], g.settings("frame")["backer_mm"]) == (100, 0)


def test_swap_and_back(tmp_path):
    g = tiles_graph(tmp_path, output=None)
    g.remove("grid")
    add(g, "tile_grid", "cells", {})
    before = g.text
    framed(g, width_mm=60.0, height_mm=50.0)
    assert g.links("border") == {"outline": ["region"], "print": ["print"]} and g.settings("cells")["lines"] == "rectangular"
    assert "margin_mm" not in g.raw("border") and g.problems("border") == []
    again = Graph(tmp_path, g.text)
    again.swap("border", "border")
    assert again.settings("border")["margin_mm"] == 4.0 and again.settings("cells")["lines"] == "latlon"
    assert again.raw("border") == Graph(tmp_path, before).raw("border") and again.raw("cells") == Graph(tmp_path, before).raw("cells")
    again.swap("border", "frame_picker")
    assert again.settings("border")["width_mm"] == 60.0
    again.remove("border")
    assert "border" not in again.doc.get("swapped", {})
    with pytest.raises(GraphError):
        g.swap("land", "frame_picker")


def flat_tops(V, F, z):
    """Area (mm2) of the faces that look up and lie at height z, and their corners."""
    t = V[F]
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    on = (n[:, 2] > 1e-9) & np.isclose(t[:, :, 2], z, atol=2e-3).all(axis=1)
    return n[on, 2].sum() / 2, on


def test_thinnest_base(tmp_path):
    """1 mm, with connectors and holes; a rounded edge, or a backer below a raised map."""
    g = tiles_graph(tmp_path, output=None)
    g.set("print", "base_mm", 0.8)
    assert "must be from 1 to 50" in g.problems("print")[0]
    g.set("print", "base_mm", 1.0)
    g.set("print", "rounded_edge", True)
    g.save()
    for backer in (False, True):
        if backer:
            g.set("print", "rounded_edge", False)
            framed(g, width_mm=62.0, height_mm=47.0, backer_mm=4.0, raise_mm=1.0, center=lat_lon(20_000, 15_000), ground_width_km=24.0)
            g.save()
        out = run("tiler.core.graph", tmp_path, "--to", "build", "--tiles", "3")
        assert "1 built" in out and "NOT WATERTIGHT" not in out, out
        cfg = graph_config(tmp_path, "build")
        assert (cfg.BASE_MM, cfg.SEA_Z, cfg.DOVETAIL_HEIGHT_MM, cfg.MOUNT_HOLE_DEPTH_MM) == (1, 1 + backer, 0.8, 0.8)
        V, F, _ = mesh(cfg)
        assert closed(F) and V[:, 2].min() == 0 and np.isclose(V[:, 2], 0.8, atol=1e-3).any()                                 # ends of pockets and holes


@pytest.mark.parametrize("up", [0.0, 3.05])
def test_backer_and_raised_map(tmp_path, up):
    g = tiles_graph(tmp_path, output=None)
    framed(g, width_mm=62.0, height_mm=47.0, backer_mm=4.0, raise_mm=up, center=lat_lon(20_000, 15_000), ground_width_km=24.0)      # smaller than the island: land up to the rim
    add(g, "grow", "wider", {"in": "water"}, distance_mm=3.0)
    g.disconnect("water", "paint", "layers")
    g.connect("wider", "paint", "layers")
    g.save()
    out = run("tiler.core.graph", tmp_path, "--to", "build", "--tiles", "1", "2", "3", "4")
    assert "4 built" in out and "NOT WATERTIGHT" not in out, out
    cfg = graph_config(tmp_path, "build")
    up = 3 if up else 0                                                                       # whole layers
    assert cfg.RIM_MM == 5 and cfg.SEA_Z == cfg.BASE_MM + up and (cfg.RAISE_MM or 0) == up
    x0, y0, x1, y1 = bounds(tmp_path)
    assert (x1 - x0, y1 - y0) == pytest.approx((70 * cfg.MM_TO_M, 55 * cfg.MM_TO_M))
    land = shapely.union_all([gpd.read_file(p).to_crs(CRS).union_all() for p in (cfg.LAND_MASK_PATH, cfg.UNMAPPED_PATH)]).area / cfg.MM_TO_M ** 2
    rim, sea, seen = 70 * 55 - 60 * 45, 60 * 45 - land, {}
    for tag in ("tile_01", "tile_02", "tile_03", "tile_04"):
        V, F, paint = mesh(cfg, tag)
        paint, low = np.asarray(paint, dtype=object), V[F][:, :, 2].max(axis=1) <= cfg.SEA_Z + 1e-3
        assert closed(F) and not any(paint[low] != "") and any(paint[~low] != "")             # backer, raised edge and sea: the sea's filament
        for z in {cfg.BASE_MM, cfg.SEA_Z}:
            seen[z] = seen.get(z, 0) + flat_tops(V, F, z)[0]
    assert seen == pytest.approx({cfg.BASE_MM: rim, cfg.SEA_Z: sea} if up else {cfg.BASE_MM: rim + sea}, rel=0.005)

    V, F, _ = mesh(cfg, "tile_03")
    tile = tile_preview.read_tile(cfg, "3")
    assert tile.raise_mm == up and tile.base_mm == cfg.BASE_MM and V[:, 2].max() - cfg.SEA_Z == pytest.approx(tile.highest_mm(cfg.VERT_EXAG), abs=0.05)      # land as high above its sea
    layers = {(round(z, 6), round(h, 6)) for z, h in build_tiles.layer_profile_pairs(cfg, V[:, 2].max())}
    assert {(cfg.SEA_Z, 0.2), (cfg.SEA_Z, 0.08)} <= layers
    ys, xs = np.nonzero(tile.material > tile_preview.SEA)                                     # tile 3 is the map's north-west: rim at its left and top, then 1 km of sea on the left
    assert xs.min() * tile.pixel_mm == pytest.approx(7.5, abs=0.2) and ys.min() * tile.pixel_mm == pytest.approx(5, abs=0.2)
    from tiler.ui import solid
    points = solid.mesh(tile)
    assert np.isfinite(points).all() and np.isclose(points[:, 2], cfg.SEA_Z).any()
    if up:
        a, b = tile.flat[:, 1] - tile.flat[:, 0], tile.flat[:, 2] - tile.flat[:, 0]
        assert np.abs(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]).sum() / 2 == pytest.approx(flat_tops(V, F, cfg.BASE_MM)[0], rel=0.01)

def test_all_nodes_with_a_frame(tmp_path):
    """Automatic grid, sheets, holes, a slicer's files and Citations & Info behind a Frame Picker, without a print size."""
    g = tiles_graph(tmp_path, layers=("veg",))
    g.remove("grid")
    add(g, "tile_grid", "cells", {})
    for node, name in (("keys", "grid"), ("holes", "grid"), ("build", "grid")):
        g.connect("cells", node, name)
    g.set("print", "size_mm", 0.0)
    framed(g, width_mm=72.0, height_mm=62.0, backer_mm=4.0, raise_mm=1.0)
    add(g, "info", "info", {})
    g.save()
    out = run("tiler.core.graph", tmp_path)
    assert "NOT WATERTIGHT" not in out and "problem" not in states(g).values(), out
    assert json.loads((tmp_path / "interim/border/frame.json").read_text(encoding="utf-8")) == {"size_mm": 80, "height_mm": 70, "rim_mm": 5, "raise_mm": 1}
    text = (tmp_path / "interim/info/info.md").read_text(encoding="utf-8")
    assert "80" in text and "70" in text
    assert set(states(g).values()) == {"current"}
    land = shapely.union_all(gpd.read_file(tmp_path / "interim/land/land_mask.gpkg").to_crs(CRS).geometry.values)
    assert g.frame().terrain.buffer(0.01).contains(land)
