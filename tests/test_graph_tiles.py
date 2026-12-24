"""Paint and Build Tiles: a graph's tiles, keys and layout against those of a project file with the same inputs, the order of the paint, building some
of the tiles, and the preview.

DEM_TILER_COMPARE = a checkout of `main`, which builds the project file's tiles: without it that comparison is skipped."""
import json
import os
import subprocess
import sys
import zipfile

import geopandas as gpd
import numpy as np
import pytest
from shapely.geometry import box

from synthetic import CRS, ROOT, make_project
from test_graph_layers import add, with_layers
from synthetic import in_main, run
from tiler.core import build_tiles, tile_preview
from tiler.core.graph import Graph
from tiler.core.nodes.tiles import graph_config
from tiler.core.runner import status

FIXED = ("fields", "veg", "trees", "water", "ice")                     # the order of a project file


def tiles_graph(folder, layers=FIXED, beyond=("veg", "water"), size=70.0, output="bambu_3mf", sheet_mm=None, **build):
    """A map with everything on it, in four tiles, written by an output node "out" of type `output` into tiles/ (None: no output). beyond: layers
    drawn on unmapped land, too."""
    make_project(folder, variant="veg")
    g = with_layers(folder)
    g.set("print", "size_mm", size)
    g.set("border", "margin_mm", 4.0)
    add(g, "heights_data", "heights", {"extents": "land"}, files=["dem_source.tif"])
    add(g, "dem", "dem", {"data": "heights", "extents": "land"}, fill_max_dist_km=5.0, fill_smoothing=0)
    add(g, "unmapped_land", "beyond", {"mapped_land": "land"}, source="neighbour.gpkg", where="name = 'neighbour'", min_island_km2=1.0)
    add(g, "cover_data", "cover", {"extents": "land"}, files=["land_cover.tif"])
    add(g, "water_data", "lakes", {"extents": "land"}, files="lakes.gpkg", where="kind IN ('Lake', 'River')")
    made = {"fields": ("cropland", {"data": "cover"}, {"classes": [9]}), "veg": ("all_vegetation", {"data": "cover"}, {"classes": [1, 2]}),
            "trees": ("forest", {"data": "cover"}, {"classes": [1]}), "water": ("surface_water", {"data": "lakes"}, {}), "ice": ("glaciers", {}, {"source": "glaciers.gpkg"})}
    for name in sorted(layers, key=FIXED.index):
        kind, links, settings = made[name]
        add(g, kind, name, {**links, "extents": ["land", "beyond"] if name in beyond else "land"}, **settings)
    x0, y0, x1, y1 = 0, 0, 40_000, 30_000
    xm, ym = (x0 + x1) / 2, (y0 + y1) / 2
    cells = [(-9e4, -9e4, xm, ym), (xm, -9e4, 9e4, ym), (-9e4, ym, xm, 9e4), (xm, ym, 9e4, 9e4)]
    gpd.GeoDataFrame({"tile_id": [1, 2, 3, 4]}, geometry=[box(*c) for c in cells], crs=CRS).to_file(folder / "cells.gpkg")
    add(g, "file", "grid", {}, kind="grid", path="cells.gpkg")
    add(g, "connectors", "keys", {"grid": "grid"}, width_mm=8.0, waist_mm=6.0, length_mm=8.0, clearance_mm=0.1)
    add(g, "layout_border", "sheet", {}, setback_mm=2.0)
    add(g, "mounting_holes", "holes", {"grid": "grid", "connectors": "keys", "sheet": "sheet"}, edge_mm=8.0, diameter_mm=5.0)
    add(g, "paint", "paint", {"layers": list(layers), "unmapped": "beyond"}, land_filament=4, unmapped_filament=8)
    add(g, "build_tiles", "build", {"heights": "dem", "mapped_land": "land", "paint": "paint", "grid": "grid", "connectors": "keys", "holes": "holes", "sheet": "sheet"},
        **{"vert_exag": 2.0, **build})
    if output:
        add(g, output, "out", {"tiles": "build"}, folder="tiles", **({"sheet_mm": sheet_mm} if sheet_mm else {}))
    g.save()
    return g


def as_project(folder, **values):
    """A project.toml that builds from the results of tiles_graph's nodes; returns its path."""
    make_project(folder / "other", overrides={"paint": {"PAINT_LEAF_MM": 0.05}})
    text = (folder / "other" / "project.toml").read_text(encoding="utf-8").splitlines()
    given = {"DEM_PATH": "dem/dem.tif", "LAND_MASK_PATH": "land/land_mask.gpkg", "BORDER_PATH": "border/outer_border.gpkg", "UNMAPPED_PATH": "beyond/unmapped_land.gpkg",
             "GRID_PATH": "grid/grid.gpkg", "OVERHANG_PATH": "sheet/layout_border.gpkg", "ALL_VEG_PATH": "veg/all_vegetation.gpkg", "FOREST_PATH": "trees/forest.gpkg",
             "CROPS_PATH": "fields/cropland.gpkg", "SURFACE_WATER_PATH": "water/surface_water.gpkg", "SURFACE_ICE_PATH": "ice/glaciers.gpkg"}
    given = {k: f"interim/{v}" for k, v in given.items()}
    given |= {"OUTPUT_FOLDER": "tiles_project", "PRINT_SIZE_MM": 70.0, "ALL_VEG_IN_UNMAPPED": True, "WATER_IN_UNMAPPED": True, "BAMBU_TEMPLATE_3MF": "", "TEMPLATES_BAMBU_TEMPLATE_3MF": "",
              "DOVETAIL_CLEARANCE_MM": 0.1, "MOUNT_HOLE_DIAMETER_MM": 5.0, "N_WORKERS": 4, **values}
    left = dict(given)
    lines = [f"{k} = {json.dumps(left.pop(k))}" if (k := ln.partition(" = ")[0]) in left else ln for ln in text]
    more = {"paths": {"BOWTIES_PATH": "interim/keys/connectors.gpkg", "MOUNT_POINTS_PATH": "interim/holes/mounting_holes.gpkg"}, "vegetation": {"CROPS_FILAMENT": 6},
            "unmapped": {"UNMAPPED_FILAMENT": 8}}
    for section, keys in more.items():
        lines[lines.index(f"[{section}]")] += "".join(f"\n{k} = {json.dumps(v)}" for k, v in keys.items())
    assert not left, left
    path = folder / "project.toml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def build_other(folder, **values):
    path = as_project(folder, **values)
    away = folder / "graph.away"
    os.rename(folder / "graph.toml", away)
    try:
        r = in_main("tiler.core.build_tiles", path, "--tiles", "1", "2", "3", "4", "bowties", "layout")
    finally:
        os.rename(away, folder / "graph.toml")
        for f in ("project.toml", "prep.toml"):
            (folder / f).unlink()
    assert r.returncode == 0 and "FAILED" not in r.stdout, r.stdout + r.stderr


def files(folder):
    """{file: what is in it}; of a 3MF its parts one by one, without the time each was packed at."""
    def parts(path):
        with zipfile.ZipFile(path) as z:
            return {n: z.read(n) for n in z.namelist()}
    return {p.relative_to(folder).as_posix(): parts(p) for p in folder.rglob("*") if p.is_file()}


# ---------------------------------------------------------------- against the project file
@pytest.mark.parametrize("slicer", ["bambu", "prusa"])
def test_tiles_like_the_project_files(tmp_path, slicer):
    g = tiles_graph(tmp_path, mark_id=True, coast_step_mm=0.32, sheet_mm=4.0, reference="lowest", height_curve=0.8, output=f"{slicer}_3mf")
    g.set("print", "rounded_edge", True)
    g.set("keys", "depth_mm", 6.0)
    bed = {}
    if slicer == "prusa":
        for k, v in (("printer", "other"), ("bed_w_mm", 250.0), ("bed_d_mm", 210.0)):
            g.set("print", k, v)
        bed = {"SLICER": "prusa", "BED_W_MM": 250.0, "BED_D_MM": 210.0, "DUAL_W_MM": 250.0, "DUAL_D_MM": 210.0}
    g.save()
    out = run("tiler.core.graph", tmp_path, "--workers", "4")
    assert "[build] " in out and "4 built" in out, out
    build_other(tmp_path, MARK_ID_ENABLED=True, COAST_STEP_MM=0.32, DOVETAIL_HEIGHT_MM=6.0, TEMPLATES_HEIGHT_MM=4.0, HEIGHTS_FROM_LOWEST_LAND=True, HEIGHT_CURVE=0.8,
                BULLNOSE_ENABLED=True, **bed)
    made, other = files(tmp_path / "tiles"), files(tmp_path / "tiles_project")
    assert set(made) == set(other) and len(made) >= 6
    assert [(n, part) for n in made for part in {*made[n], *other[n]} if made[n].get(part) != other[n].get(part)] == []
    assert "0 of" in run("tiler.core.graph", tmp_path)


# ---------------------------------------------------------------- order, preview, some of the tiles
def seen_from_above(cfg, tag, codes):
    """(x, y in mm from the tile's south-west corner, filament) of the land faces that have one colour: of the built tile."""
    V, F, _, paint = build_tiles.read_tile_3mf(build_tiles.output_path(cfg, tag))
    p = (V - [*V[:, :2].min(axis=0), 0])[F]
    up = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])[:, 2] > 0.02          # not the slivers
    code = np.array([codes.get(c, 0) for c in paint])
    keep = up & (p[:, :, 2].min(axis=1) > cfg.SEA_Z + 0.01) & (code > 0)
    return p[keep][:, :, :2].mean(axis=1), code[keep]


def agree(cfg, tag="tile_03"):
    """Share of the built land whose colour the preview shows, too, and the filaments there are."""
    tile = tile_preview.read_tile(cfg, tag)
    slots = {"BAMBU_SEA_FILAMENT": cfg.BAMBU_SEA_FILAMENT, "LAND_BASE_FILAMENT": cfg.LAND_BASE_FILAMENT, "UNMAPPED_FILAMENT": cfg.UNMAPPED_FILAMENT,
             **{la.key: la.filament for la in cfg.PAINT}}
    at, code = seen_from_above(cfg, tag, {build_tiles.paint_code(cfg.FILAMENTS.index(s) + 1): s for s in slots.values() if s in cfg.FILAMENTS})
    rows, cols = tile.material.shape
    c, r = np.clip((at[:, 0] / tile.pixel_mm).astype(int), 0, cols - 1), np.clip(rows - 1 - (at[:, 1] / tile.pixel_mm).astype(int), 0, rows - 1)
    shown = np.array([slots.get(m, 0) for m in tile.materials])[tile.material[r, c]]
    return (shown == code).mean(), set(code)


def test_order_preview_and_picked_tiles(tmp_path):
    g = tiles_graph(tmp_path, beyond=("water",))
    out = run("tiler.core.graph", tmp_path, "--to", "out", "--tiles", "3")
    assert "1 built" in out and "1 written" in out and [p.name for p in (tmp_path / "tiles").iterdir()] == ["tile_03.3mf"], out
    assert [p.name for p in (tmp_path / "interim" / "build" / "meshes").iterdir()] == ["tile_03.npz"]
    look = {s["node"]: s for s in status(g)}
    assert look["out"]["state"] == "outdated"                            # its Build Tiles is
    assert (look["build"]["state"], look["build"]["text"]) == ("outdated", "1 of 4 tiles built")
    said = run("tiler.core.graph", tmp_path, "--status", "--to", "out", "--tiles")
    assert "tile_03: up to date" in said and "tile_01: pending" in said and "layout: pending" in said
    assert "suggested vertical exaggeration" in run("tiler.core.graph", tmp_path, "--status", "--to", "build", "--tiles")
    out = run("tiler.core.graph", tmp_path, "--to", "out", "--tiles", "3", "layout")              # it is there already
    assert "All 1 tiles up to date" in out and "FAILED" not in out and (tmp_path / "tiles" / "layout.3mf").is_file(), out
    first = graph_config(tmp_path, "out")
    share, there = agree(first)
    assert share > 0.99 and {2, 3, 5, 6} <= there, (share, there)

    g.connect("ice", "paint", "layers", 0)                             # glaciers under everything
    g.connect("trees", "paint", "layers", 1)                           # forest under the vegetation it is part of: gone
    g.save()
    assert g.links("paint")["layers"] == ["ice", "trees", "fields", "veg", "water"]
    states = {s["node"]: s["state"] for s in status(g)}
    assert states["paint"] == "outdated" and states["trees"] == "current"
    run("tiler.core.graph", tmp_path, "--to", "paint")
    second = graph_config(tmp_path, "out")
    assert build_tiles.tile_signature(first) != build_tiles.tile_signature(second)
    assert {s["node"]: s["text"] for s in status(g)}["build"] == "out of date"
    before = seen_from_above(second, "tile_03", {build_tiles.paint_code(2): 2})[1]
    run("tiler.core.graph", tmp_path, "--to", "out", "--tiles", "3")
    after = seen_from_above(second, "tile_03", {build_tiles.paint_code(2): 2})[1]
    share, there = agree(second)
    assert share > 0.99 and len(before) > 100 and len(after) == 0, (share, there, len(before), len(after))


def test_what_keeps_tiles_from_being_built(tmp_path):
    g = tiles_graph(tmp_path)
    kind = lambda: g.problems("build")
    for node, key, value, why in (("build", "coast_step_mm", 0.2, "whole layers of 0.08 mm"), ("keys", "depth_mm", 10.0, "below the base's 10 mm"), ("holes", "hole_depth_mm", 10.0, "below the base's 10 mm"),
                                  ("print", "base_mm", 4.1, "whole layers of 0.2 mm, e.g. 4"),
                                  ("out", "folder", "..", "in the project folder"), ("out", "folder", "interim/x", "outside interim"),
                                  ("keys", "height_clearance_mm", 9.0, "must be below the depth, 7.4 mm")):
        was = g.settings(node)[key]
        g.set(node, key, value)
        assert any(why in p for p in g.problems(node)), (key, g.problems(node))
        g.set(node, key, was)
    assert kind() == [] and g.problems("out") == []
    two = g.add("prusa_3mf", folder="tiles")
    g.connect("build", two, "tiles")
    assert "has the same Output folder" in g.problems(two)[0] and "has the same Output folder" in g.problems("out")[0]
    g.set(two, "folder", "small")
    assert not g.problems(two) and not g.problems("out")
    g.set("print", "printer", "other")
    assert g.problems("out") == ["Print Settings has no Bambu printer: pick one"]
    g.set("out", "printer", "P1S")
    assert g.problems("out") == []
    assert {"trees", "paint", "beyond", "border"} <= set(g.deps("build")) and "cover" not in g.deps("build")      # the layers themselves, too
    r = subprocess.run([sys.executable, "-m", "tiler.core.graph", str(tmp_path), "--to", "paint", "--tiles", "3"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    assert r.returncode and "paint builds no tiles" in r.stderr


def test_a_file_says_what_a_node_would(tmp_path):
    """Clearance, hole sizes and setback come from the node a file stands in for, or from the File node."""
    g = tiles_graph(tmp_path)
    run("tiler.core.graph", tmp_path, "--to", "paint")
    run("tiler.core.graph", tmp_path, "--to", "holes")
    run("tiler.core.graph", tmp_path, "--to", "dem")
    cfg = graph_config(tmp_path, "build")
    assert (cfg.DOVETAIL_CLEARANCE_MM, cfg.MOUNT_HOLE_DIAMETER_MM, cfg.TEMPLATES_MOUNT_HOLE_DIAMETER_MM) == (0.1, 5.0, 4.5)
    assert g.kind("holes").params(g.ctx("holes")) == {"clearance_mm": 0.1, "setback_mm": 2.0}
    g.set("sheet", "setback_mm", 3.0)
    assert g.kind("holes").params(g.ctx("holes"))["setback_mm"] == 3.0
    add(g, "file", "mine", {}, kind="connectors", path="x.gpkg", clearance_mm=0.3)
    add(g, "file", "spots", {}, kind="holes", path="mount_points.gpkg", diameter_mm=3.0)
    g.connect("mine", "build", "connectors")
    g.connect("spots", "build", "holes")
    ctx = g.ctx("build")
    ctx.inputs |= {"connectors": None, "holes": None}
    cfg = g.kind("build").config(ctx)
    assert (cfg.DOVETAIL_CLEARANCE_MM, cfg.MOUNT_HOLE_DIAMETER_MM) == (0.3, 3.0)


# ---------------------------------------------------------------- the page about it
def test_citations_and_info(tmp_path):
    g = tiles_graph(tmp_path, layers=("veg", "trees", "water", "ice"))
    (tmp_path / "SOURCES.md").write_text("# Sources\n\n## elevation/x/\n- what: X\n", encoding="utf-8")
    add(g, "info", "page", {}, region="Test Island")
    g.save()
    assert "build" not in g.before("page") and {"trees", "paint", "grid", "dem"} <= g.before("page")
    out = run("tiler.core.graph", tmp_path, "--to", "page")
    assert "[build]" not in out and "no source recorded for" in out, out
    text = (tmp_path / "interim" / "page" / "info.md").read_text(encoding="utf-8")
    assert text.startswith("# Test Island: citations and info") and "printed as 4 tiles" in text and "Vertical exaggeration: x 2" in text
    for what, purpose in (("dem_source.tif", "terrain heights"), ("land_source.gpkg", "land and coastline"), ("land_cover.tif", "forest and other vegetation"),
                          ("lakes.gpkg", "lakes and rivers"), ("glaciers.gpkg", "glaciers"), ("neighbour.gpkg", "neighbouring land")):
        assert f"**{what}**, for {purpose}." in text, (what, text)
    order = next(ln for ln in text.splitlines() if ln.startswith("Painted in this order"))
    assert "bare land, all vegetation, forest, surface water, glaciers, neighbouring land." in order and "| 6 |" in text and "| 8 |" not in text and "cropland and pasture" not in text
    assert "0 of" in run("tiler.core.graph", tmp_path, "--to", "page")

    g.connect("ice", "paint", "layers", 0)
    g.set("ice", "filament", 9)
    g.save()
    run("tiler.core.graph", tmp_path, "--to", "page")
    text = (tmp_path / "interim" / "page" / "info.md").read_text(encoding="utf-8")
    assert "bare land, glaciers, all vegetation, forest, surface water, neighbouring land." in text and "| 6 |" in text and "| 9 |" not in text
    g.remove("build")
    assert g.problems("page") == ["there is no Build Tiles node to describe"]


def test_workers_start_without_a_console():
    """The app runs with pythonw: its tile workers have no stdout at all, and died while they started, with nothing to say why."""
    code = "import sys; sys.stdout = sys.stderr = None; import tiler.core.build_tiles"
    assert subprocess.run([sys.executable, "-c", code], cwd=ROOT).returncode == 0
