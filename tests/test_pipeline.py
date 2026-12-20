"""End-to-end runs on the synthetic map: prep stages, then the tiler."""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile

import geopandas as gpd
import numpy as np
import pytest
import rasterio
import rasterio.features
import shapely
from shapely.geometry import MultiPolygon, Point, box

from synthetic import CENTRE, CRS, H_M, NODATA, ROOT, W_M, make_project
from tiler.core import build_tiles, prep_inputs
from tiler.core.build_tiles import build
from tiler.core.common import KEYS, LAYOUT
from tiler.core.config import load_config
from tiler.core.prep_inputs import load_config as load_prep_config


def run(module, *args):
    r = subprocess.run([sys.executable, "-m", module, *map(str, args)], cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout


def project(folder, **kw):
    build_cfg, prep_cfg = make_project(folder, **kw)
    run("tiler.core.prep_inputs", prep_cfg)
    return build_cfg, prep_cfg


def contents(folder):
    """{file name: {zip entry: bytes}} of every 3mf in a folder (zip timestamps left out)."""
    out = {}
    for p in sorted(folder.glob("*.3mf")):
        with zipfile.ZipFile(p) as z:
            assert z.testzip() is None
            out[p.name] = {n: z.read(n) for n in z.namelist()}
    return out


TILES = [f"tile_{i:02d}.3mf" for i in (1, 2, 3, 4)]


def test_prep_outputs(tmp_path):
    _, prep = project(tmp_path)
    land = gpd.read_file(tmp_path / "interim" / "land_mask.gpkg")
    assert land.area_km2.sum() == pytest.approx(380, abs=2)
    with rasterio.open(tmp_path / "interim" / "dem_mosaic.tif") as before, rasterio.open(tmp_path / "interim" / "dem.tif") as after:
        assert after.res == (134.0, 134.0)               # 0.67 x 0.4 mm nozzle at 1 : 500,000
        raw, z = before.read(1), after.read(1)
        assert (raw == NODATA).any()
        border = gpd.read_file(tmp_path / "outer_border.gpkg").geometry
        in_border = rasterio.features.geometry_mask(border, z.shape, after.transform, invert=True)
        assert np.isfinite(z).all() and ((z != NODATA) == in_border).all()       # clipped by cell centre, no holes left
        on_land = rasterio.features.geometry_mask(land.geometry, z.shape, after.transform, invert=True)
        assert (z[in_border & ~on_land] == 0).all()      # sea
        known = on_land & (raw != NODATA)
        assert (z[known] == raw[known]).all()            # real data untouched
        assert (z[on_land & (raw == NODATA)] > 0).all()  # hole on the slope filled
    again = run("tiler.core.prep_inputs", prep)
    assert "Land mask: up to date" in again and "DEM: up to date" in again


def test_unmapped_land(tmp_path):
    """Neighbouring land is fitted to the land mask: overlap cut out, closed gap filled, inlet left open, islet and other features out."""
    _, prep = project(tmp_path, variant="full")
    interim = tmp_path / "interim"
    land, near = (gpd.read_file(interim / f"{n}.gpkg").union_all() for n in ("land_mask", "unmapped_mask"))
    assert land.intersection(near).area < 1
    cx, cy = CENTRE
    assert near.contains(Point(cx + 11_100, cy))                      # the closed gap
    assert not near.intersects(Point(cx + 11_000, 2_200))             # the inlet
    assert not near.intersects(Point(2_250, 2_250)) and not near.intersects(Point(2_000, H_M - 2_000))
    assert len(gpd.read_file(interim / "unmapped_mask_debug.gpkg", layer="filled_gaps")) == 1
    with rasterio.open(interim / "dem.tif") as src:
        on_land = rasterio.features.geometry_mask([land, near], src.shape, src.transform, invert=True)
        assert (src.read(1)[~on_land & (src.read(1) != NODATA)] == 0).all()
    again = run("tiler.core.prep_inputs", prep)
    assert "Unmapped land: up to date" in again and "DEM: up to date" in again


def test_layer_drawn_on_unmapped_land(tmp_path):
    """ICE_IN_UNMAPPED (project.toml): the glacier stage keeps what lies on the unmapped land instead of clipping it to the land mask; off again,
    the result is the one from before. Off, the stage doesn't wait for the unmapped land."""
    cx, cy = CENTRE
    glacier = box(cx + 7_000, cy - 6_000, cx + 14_000, cy - 4_000)          # from the island onto the neighbour's mainland
    build, prep = make_project(tmp_path, variant="full", overrides={"paths": {"SURFACE_ICE_PATH": "interim/ice_mask.gpkg"}})
    gpd.GeoDataFrame(geometry=[glacier], crs=CRS).to_file(tmp_path / "glaciers.gpkg", driver="GPKG")
    prep.write_text(prep.read_text(encoding="utf-8") + '[ice]\nICE_SOURCE = "glaciers.gpkg"\nICE_MIN_AREA_KM2 = 0.0\n', encoding="utf-8")
    run("tiler.core.prep_inputs", prep)
    interim = tmp_path / "interim"
    near = gpd.read_file(interim / "unmapped_mask.gpkg").union_all()
    first = gpd.read_file(interim / "ice_mask.gpkg").union_all()
    assert first.intersection(near).area < 1 and first.area > 1e6

    C = load_prep_config(prep)
    stage = next(s for s in prep_inputs.STAGES if s.name == "ice")
    assert "unmapped" not in prep_inputs.stage_reads(C, stage)
    assert next(s for s in prep_inputs.stage_status(C) if s["stage"] == "ice")["after"] == ["outer_border", "land_mask"]

    text = build.read_text(encoding="utf-8")
    assert text.count("ICE_IN_UNMAPPED = false") == 1                         # from defaults.toml
    build.write_text(text.replace("ICE_IN_UNMAPPED = false", "ICE_IN_UNMAPPED = true"), encoding="utf-8")
    C = load_prep_config(prep)
    assert prep_inputs.reads_unmapped(C, "ice") and "unmapped" in prep_inputs.stage_reads(C, stage)
    assert "unmapped" in next(s for s in prep_inputs.stage_status(C) if s["stage"] == "ice")["after"]
    out = run("tiler.core.prep_inputs", prep)
    assert "Glaciers: up to date" not in out and "unmapped land" in out
    drawn = gpd.read_file(interim / "ice_mask.gpkg").union_all()
    assert drawn.contains(Point(cx + 12_000, cy - 5_000)) and drawn.intersection(near).area > 1e6
    assert drawn.difference(glacier).area < 1                                # never past the source, nor the land
    assert load_config(build).ICE_IN_UNMAPPED is True

    build.write_text(text, encoding="utf-8")
    run("tiler.core.prep_inputs", prep)
    assert gpd.read_file(interim / "ice_mask.gpkg").union_all().equals(first)


def test_coast_step_is_eased(tmp_path):
    """Where the neighbour's coast stops short of the mapped one, the stage eases it, says so and shows it; it can be turned off."""
    _, prep = make_project(tmp_path, variant="full")
    cx, _ = CENTRE
    for name, shape, cols in (("land_source", box(0, 0, cx, 20_000), {}), ("neighbour", box(cx - 300, 0, W_M, 19_800), {"name": ["neighbour"]})):
        (tmp_path / f"{name}.gpkg").unlink()
        gpd.GeoDataFrame(cols, geometry=[shape], crs=CRS).to_file(tmp_path / f"{name}.gpkg", driver="GPKG")
    out = run("tiler.core.prep_inputs", prep, "--only", "land_mask,unmapped")
    assert "coast step of 200 m" in out and "added 0.200 km2" in out, out
    interim = tmp_path / "interim"
    land, near = (gpd.read_file(interim / f"{n}.gpkg").union_all() for n in ("land_mask", "unmapped_mask"))
    assert near.contains(Point(cx + 100, 19_950)) and not near.intersects(Point(cx + 1_950, 19_950)) and land.intersection(near).area < 1
    assert land.equals(box(0, 0, cx, 20_000))
    assert gpd.read_file(interim / "unmapped_mask_debug.gpkg", layer="coast_eased").step_m[0] == pytest.approx(200, abs=10)

    text = prep.read_text(encoding="utf-8")
    prep.write_text(text.replace("[unmapped]", "[unmapped]\nUNMAPPED_EASE_RATIO = 0"), encoding="utf-8")
    assert "coast step" not in run("tiler.core.prep_inputs", prep, "--only", "unmapped")
    assert gpd.read_file(interim / "unmapped_mask.gpkg").total_bounds[3] == pytest.approx(19_800)
    prep.write_text(text.replace("[unmapped]", "[unmapped]\nUNMAPPED_EASE_RATIO = -1"), encoding="utf-8")
    with pytest.raises(SystemExit, match="UNMAPPED_EASE_RATIO"):
        load_prep_config(prep)


def test_hand_edits(tmp_path):
    """The edits file changes the land mask on every run; a result edited by hand is used, but never overwritten unasked."""
    _, prep = make_project(tmp_path)
    with open(prep, encoding="utf-8") as fh:
        text = fh.read().replace("[land_mask]", '[land_mask]\nLAND_EDITS = "land_edits.gpkg"')
    prep.write_text(text, encoding="utf-8")
    mask, edits = tmp_path / "interim" / "land_mask.gpkg", tmp_path / "land_edits.gpkg"
    cx, cy = CENTRE
    islet, bite = box(2_000, 2_000, 4_000, 4_000), box(cx - 1_000, cy - 1_000, cx + 1_000, cy + 1_000)

    assert "Created" in run("tiler.core.prep_inputs", prep)           # empty: no effect
    before = gpd.read_file(mask)
    assert set(gpd.list_layers(edits).name) == {"add", "remove"}
    for layer, shape in (("add", islet), ("remove", bite)):
        gpd.GeoDataFrame({"note": ["x"]}, geometry=[MultiPolygon([shape])], crs=before.crs).to_file(edits, layer=layer, driver="GPKG", mode="a")
    out = run("tiler.core.prep_inputs", prep)
    assert "hand edits added 4.000 km2 and removed 4.000 km2" in out and "DEM: up to date" not in out
    land = gpd.read_file(mask)
    assert land.union_all().contains(islet.centroid) and not land.union_all().intersects(bite.centroid)

    os.utime(mask, (1, 1))                                            # touched (as by opening it in QGIS) is not edited
    assert "hand-edited" not in run("tiler.core.prep_inputs", prep)
    land.geometry = land.buffer(-100)
    land.to_file(mask, layer="land_mask", driver="GPKG")              # edited: used, but not overwritten
    assert "hand-edited land_mask.gpkg" in run("tiler.core.prep_inputs", prep)
    r = subprocess.run([sys.executable, "-m", "tiler.core.prep_inputs", str(prep), "--force"], cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    assert r.returncode != 0 and "--overwrite-edits" in r.stderr
    assert gpd.read_file(mask).area.sum() == pytest.approx(land.area.sum())
    run("tiler.core.prep_inputs", prep, "--overwrite-edits")
    assert gpd.read_file(mask).union_all().contains(islet.centroid) and gpd.read_file(mask).area.sum() > land.area.sum()


def test_quick_changes_are_noticed(tmp_path):
    """A result changed within the same second, to the same size, still makes the later stages run again (seen on a fast computer)."""
    _, prep = project(tmp_path)
    mask = tmp_path / "interim" / "land_mask.gpkg"
    before, land = mask.stat(), gpd.read_file(mask)
    land.geometry = land.translate(1_000)
    land.to_file(mask, layer="land_mask", driver="GPKG")
    second = before.st_mtime_ns // 10**9 * 10**9
    os.utime(mask, ns=(second, second if before.st_mtime_ns != second else second + 10**6))
    assert (mask.stat().st_size, int(mask.stat().st_mtime)) == (before.st_size, int(before.st_mtime))
    out = run("tiler.core.prep_inputs", prep)
    assert "hand-edited land_mask.gpkg" in out and "DEM: up to date" not in out
    os.utime(mask)                                                    # only a new time: nothing to do
    assert "DEM: up to date" in run("tiler.core.prep_inputs", prep)


def test_vegetation(tmp_path):
    """Land cover becomes two outlines: gaps closed, small holes filled, specks dropped, clipped to the land, hand edits applied."""
    cfg, prep = project(tmp_path, variant="veg")
    interim = tmp_path / "interim"
    land, veg, forest = (gpd.read_file(interim / f"{n}.gpkg").union_all() for n in ("land_mask", "all_veg_mask", "forest_mask"))
    cx, cy = CENTRE
    assert veg.difference(land).area < 1 and forest.difference(land).area < 1
    assert veg.contains(Point(cx + 5_000, cy)) and veg.contains(Point(cx + 8_000, cy))      # small hole filled, gap closed
    assert not veg.intersects(Point(cx, cy + 5_000))                                        # big hole kept
    assert veg.area / 1e6 == pytest.approx(380.1 - 12.6, rel=0.01)
    assert forest.area / 1e6 == pytest.approx(np.pi * 2.6 ** 2, rel=0.02)                   # grown by 100 m, the speck is gone
    assert forest.centroid.distance(Point(cx - 4_000, cy)) < 20                             # in place after reprojection
    again = run("tiler.core.prep_inputs", prep)
    assert "All vegetation: up to date" in again and "Forest: up to date" in again

    added = box(cx + 9_000, cy - 1_000, cx + 14_000, cy + 1_000)                            # reaches into the sea
    gpd.GeoDataFrame({"note": ["x"]}, geometry=[MultiPolygon([added])], crs=land_crs(interim)).to_file(
        tmp_path / "forest_edits.gpkg", layer="add", driver="GPKG", mode="a")
    out = run("tiler.core.prep_inputs", prep)
    assert "All vegetation: up to date" in out and "forest_cover.tif: unchanged, used again" in out
    forest = gpd.read_file(interim / "forest_mask.gpkg").union_all()
    assert forest.contains(Point(cx + 10_000, cy)) and forest.difference(land).area < 1

    out = run("tiler.core.build_tiles", cfg)
    assert "4 built" in out and "FAILED" not in out, out


def test_cropland(tmp_path):
    """A third land cover layer: made by its own stage, painted under all vegetation and forest; a project without it keeps its signature."""
    cfg, prep = project(tmp_path, variant="veg")
    before = build_tiles.tile_signature(load_config(cfg))
    with open(prep, "a", encoding="utf-8") as fh:
        fh.write('[crops]\nCROPS_SOURCE = "land_cover.tif"\nCROPS_CLASSES = [2]\nCROPS_MIN_COVER = 0.5\nCROPS_SMOOTH_PASSES = 2\n')
    text = cfg.read_text(encoding="utf-8").replace('CROPS_PATH = ""', 'CROPS_PATH = "interim/crops_mask.gpkg"')
    cfg.write_text(text.replace("[vegetation]\n", "[vegetation]\nCROPS_FILAMENT = 5\n"), encoding="utf-8")
    out = run("tiler.core.prep_inputs", prep)
    assert "Cropland from land_cover.tif: classes 2" in out and "classes 2 are in ALL_VEG_CLASSES too" in out
    land, crops = (gpd.read_file(tmp_path / "interim" / f"{n}.gpkg").union_all() for n in ("land_mask", "crops_mask"))
    assert crops.difference(land).area < 1 and crops.contains(Point(CENTRE[0] + 2_000, CENTRE[1]))
    c = load_config(cfg)
    assert 5 in c.PAINT_SLOTS and build_tiles.tile_signature(c) != before

    # order on one flat piece of land: cropland everywhere, all vegetation on the left half, forest on the left quarter
    z = c.SEA_Z + 1.0
    n = 40                                                                # cells of 0.25 mm, like terrain
    xy = np.stack(np.meshgrid(np.linspace(0, 10, n + 1), np.linspace(0, 10, n + 1)), axis=-1).reshape(-1, 2)
    v = np.arange((n + 1) ** 2).reshape(n + 1, n + 1)[:-1, :-1].ravel()
    faces = np.concatenate([np.stack([v, v + 1, v + n + 2], 1), np.stack([v, v + n + 2, v + n + 1], 1)])
    mesh = build_tiles.trimesh.Trimesh(np.column_stack([xy, np.full(len(xy), z)]), faces, process=False)
    cut, codes, _ = build_tiles.paint_tile(c, mesh, allveg_final=box(-1, -1, 5, 11), forest_final=box(-1, -1, 2.5, 11), crops_final=box(-1, -1, 11, 11))
    seen, whole = {}, {build_tiles.paint_code(s) for s in range(1, 19)}
    for x, code in zip(np.asarray(cut.vertices)[np.asarray(cut.faces)].mean(axis=1)[:, 0], codes):
        if code in whole:                                                 # faces an outline crosses are painted as trees
            seen.setdefault("forest" if x < 2.5 else "veg" if x < 5 else "crops", set()).add(code)
    assert seen == {"forest": {build_tiles.paint_code(c.FOREST_FILAMENT)}, "crops": {build_tiles.paint_code(5)},
                    "veg": {build_tiles.paint_code(c.ALL_VEG_FILAMENT)}}


def test_coast_walls_coloured_down_to_the_sea(tmp_path):
    """A wall that faces the sea takes the colour on top all the way down; a seam wall only WALL_COLOR_DEPTH_MM down, stone below."""
    cfg, _ = make_project(tmp_path)
    c = load_config(cfg)
    lo, hi = c.SEA_Z, c.SEA_Z + 5.0                                       # a block of land 10 x 10 mm, 5 mm above the sea
    mesh = build_tiles.trimesh.creation.box(bounds=[[0, 0, lo], [10, 10, hi]])
    cut, codes, _ = build_tiles.paint_tile(c, mesh, forest_final=box(-50, -50, 60, 60), sea_final=box(10, -1, 12, 11))   # sea to the east
    tri = np.asarray(cut.vertices)[np.asarray(cut.faces)]
    centres, forest, stone = tri.mean(axis=1), build_tiles.paint_code(c.FOREST_FILAMENT), build_tiles.paint_code(c.LAND_BASE_FILAMENT)
    east, west = [[i for i, (x, _, _) in enumerate(centres) if side(x)] for side in (lambda x: x > 9.999, lambda x: x < 1e-3)]
    assert east and {codes[i] for i in east} == {forest}                  # coast: one colour, top to bottom
    # seam: cut along the line WALL_COLOR_DEPTH_MM under the top, forest above it and stone below, each piece one colour
    line = hi - c.WALL_COLOR_DEPTH_MM
    assert west and {codes[i] for i in west} == {forest, stone}
    area = lambda i: np.linalg.norm(np.cross(tri[i, 1] - tri[i, 0], tri[i, 2] - tri[i, 0])) / 2
    for i in west:
        assert (tri[i, :, 2].min() >= line - 1e-6) if codes[i] == forest else (tri[i, :, 2].max() <= line + 1e-6)
    assert sum(area(i) for i in west if codes[i] == forest) == pytest.approx(10 * c.WALL_COLOR_DEPTH_MM)


def test_tall_walls_are_cut_not_painted_as_deep_trees(tmp_path):
    """A tall, narrow seam wall (Greenland's ice sheet: 0.27 mm wide, several mm high) gets no paint trees: it is cut along the colour line."""
    cfg, _ = make_project(tmp_path)
    c = load_config(cfg)
    lo, hi = c.SEA_Z, c.SEA_Z + 8.0
    mesh = build_tiles.trimesh.creation.box(bounds=[[0, 0, lo], [0.27, 10, hi]])
    cut, codes, note = build_tiles.paint_tile(c, mesh, forest_final=box(-50, -50, 60, 60), sea_final=box(5, -1, 6, 11))   # no sea at the walls
    whole = {build_tiles.paint_code(s) for s in range(1, 19)} | {""}
    assert set(codes) <= whole, note                                      # no trees anywhere


def test_glaciers(tmp_path):
    """Glaciers are dissolved, small ones dropped, clipped to the land mask; hand edits can't reach past it."""
    _, prep = make_project(tmp_path, variant="veg")
    run("tiler.core.prep_inputs", prep, "--only", "land_mask,ice")
    interim = tmp_path / "interim"
    land, ice = gpd.read_file(interim / "land_mask.gpkg").union_all(), gpd.read_file(interim / "ice_mask.gpkg")
    cx, cy = CENTRE
    assert len(ice) == 2 and ice.area_km2.max() == pytest.approx(8.0)                       # 4 x 2 km, the overlap counted once
    assert ice.union_all().difference(land).area < 1 and ice.area_km2.min() == pytest.approx(4.0, abs=0.1)     # cut at the coast
    assert len(gpd.read_file(interim / "ice_mask_debug.gpkg", layer="dropped_small")) == 1
    assert "Glaciers: up to date" in run("tiler.core.prep_inputs", prep, "--only", "ice")
    for layer, shape in (("remove", box(cx - 500, cy + 8_000, cx + 2_000, cy + 14_000)), ("add", box(cx + 9_000, cy, cx + 14_000, cy + 1_000))):
        gpd.GeoDataFrame({"note": ["x"]}, geometry=[MultiPolygon([shape])], crs=ice.crs).to_file(
            tmp_path / "ice_edits.gpkg", layer=layer, driver="GPKG", mode="a")
    assert "hand edits added" in run("tiler.core.prep_inputs", prep, "--only", "ice")
    ice = gpd.read_file(interim / "ice_mask.gpkg").union_all()
    assert ice.contains(Point(cx + 10_000, cy + 500)) and not ice.intersects(Point(cx, cy + 10_000)) and ice.difference(land).area < 1


def test_surface_water(tmp_path):
    """Lakes and rivers are picked by type and size, joined up, small islands filled, widened; the river reaches the shore."""
    _, prep = make_project(tmp_path, variant="veg")
    run("tiler.core.prep_inputs", prep, "--only", "land_mask,water")
    interim = tmp_path / "interim"
    water = gpd.read_file(interim / "water_mask.gpkg")
    cx, cy = CENTRE
    assert len(water) == 2                                                                  # lake, and the river as one piece
    lake = water.geometry[water.contains(Point(cx + 3_200, cy + 2_200))].iloc[0]
    assert lake.contains(Point(cx + 3_750, cy + 2_750)) and not lake.intersects(Point(cx + 5_500, cy + 4_500))       # small / big island
    assert lake.area == pytest.approx(4_100 ** 2 - 1_900 ** 2, rel=0.001)                   # 50 m wider on every side
    river = water.geometry[water.contains(Point(cx - 9_050, cy))].iloc[0]
    assert river.contains(Point(cx - 10_980, cy)) and not water.intersects(Point(cx, cy - 3_000)).any()     # to the shore; no bay
    assert "Surface water: up to date" in run("tiler.core.prep_inputs", prep, "--only", "water")
    gpd.GeoDataFrame({"note": ["x"]}, geometry=[MultiPolygon([box(cx - 1_000, cy - 8_000, cx + 1_000, cy - 7_000)])], crs=water.crs).to_file(
        tmp_path / "water_edits.gpkg", layer="add", driver="GPKG", mode="a")
    assert "hand edits added 2.000 km2" in run("tiler.core.prep_inputs", prep, "--only", "water")


def land_crs(interim):
    return gpd.read_file(interim / "land_mask.gpkg").crs


@pytest.mark.parametrize("key, value", [("FOREST_CLASSES", []), ("FOREST_RES_M", 0), ("FOREST_MIN_COVER", 1.5), ("FOREST_SMOOTH_PASSES", 1.5),
                                        ("FOREST_GROW_M", -1)])
def test_bad_vegetation_settings(tmp_path, key, value):
    _, prep = make_project(tmp_path, variant="veg")
    lines = prep.read_text(encoding="utf-8").splitlines()
    prep.write_text("\n".join(f"{key} = {value}" if ln.startswith(key + " ") else ln for ln in lines), encoding="utf-8")
    with pytest.raises(SystemExit, match=key):
        load_prep_config(prep)


def test_command_line_with_workers(tmp_path):
    """With colour borders as fine as in a real project; most other tests have coarser ones, to save time."""
    cfg, _ = project(tmp_path, n_workers=2, fine_paint=True)
    out = run("tiler.core.build_tiles", cfg)
    assert "4 built" in out and "FAILED" not in out and "NOT WATERTIGHT" not in out, out
    tiles = contents(tmp_path / "tiles")
    assert list(tiles) == TILES
    assert all(b"paint_color" in t["3D/3dmodel.model"] for t in tiles.values())


def test_every_optional_feature(tmp_path, capsys):
    """Dovetails, back marks, bullnose, mounting holes, unmapped land, layout templates, prime tower; then resume."""
    cfg, _ = project(tmp_path, variant="full")
    build(load_config(cfg))
    out = capsys.readouterr().out
    assert "4 built" in out and "WARNING" not in out, out
    first = contents(tmp_path / "tiles")
    assert list(first) == ["dovetail_keys.3mf"] + TILES
    assert b'name" value="marks"' in first["tile_01.3mf"]["Metadata/model_settings.config"]
    build(load_config(cfg))
    assert "4 already built" in capsys.readouterr().out
    assert contents(tmp_path / "tiles") == first


def test_fine_colour_borders(tmp_path):
    """A tile with every feature, as fine as in a real project: more paint than with coarse borders, on the same mesh."""
    models = []
    for fine in (False, True):
        cfg, _ = project(tmp_path / str(fine), variant="full", fine_paint=fine)
        out = run("tiler.core.build_tiles", cfg, "--tiles", "4")
        assert "1 built" in out and "FAILED" not in out and "WARNING" not in out, out
        models.append(contents(tmp_path / str(fine) / "tiles")["tile_04.3mf"]["3D/3dmodel.model"])
    coarse, fine = ([sum(map(len, re.findall(rb'paint_color="(\w+)"', m))), re.findall(rb"<vertex [^>]*>", m)] for m in models)
    assert fine[0] > 2 * coarse[0] > 0 and fine[1] == coarse[1]


def test_layout(tmp_path, capsys):
    """Built on its own, without what only the tiles need; out of date by itself; in the way of nothing."""
    cfg, _ = project(tmp_path, variant="full")
    (tmp_path / "forest.gpkg").unlink()
    path = tmp_path / "tiles" / "layout.3mf"

    def state():
        layout = build_tiles.tile_status(load_config(cfg))[0][-1]
        return layout.tag, layout.label, layout.state
    assert state() == (LAYOUT, "Layout", "new")
    build(load_config(cfg), tiles=[LAYOUT])
    out = capsys.readouterr().out
    assert "WARNING" not in out and "FAILED" not in out and os.listdir(tmp_path / "tiles") == ["layout.3mf"], out
    model = contents(tmp_path / "tiles")["layout.3mf"]["Metadata/model_settings.config"].decode()
    assert all(f"tile_0{i}_template" in model for i in (1, 2, 3, 4)) and "template_key" in model
    assert state()[2] == "current"
    stamp = path.stat().st_mtime_ns
    assert "Layout: up to date" in run("tiler.core.build_tiles", cfg, "--tiles", "layout") and path.stat().st_mtime_ns == stamp

    text = cfg.read_text(encoding="utf-8")
    cfg.write_text(text.replace("TEMPLATES_HEIGHT_MM = 5.0", "TEMPLATES_HEIGHT_MM = 3.0"), encoding="utf-8")
    assert state()[2] == "outdated"
    old = path.read_bytes()
    build(load_config(cfg), tiles=[LAYOUT])
    assert state()[2] == "current" and path.read_bytes() != old
    key = re.search(r"(?m)^OVERHANG_PATH.*\n", text)[0]
    cfg.write_text(text.replace(key, ""), encoding="utf-8")
    assert state()[2] == "off"
    with pytest.raises(SystemExit, match="layout_border"):
        build(load_config(cfg), tiles=[LAYOUT])


def test_numbers_of_the_layout_are_stencils():
    """Nothing in them comes loose when they are cut through, at any size; the letters keep their shape otherwise."""
    for text, height in (("0123456789", 12), ("ABDOPQR", 12), ("468", 4)):
        plain = build_tiles.id_text_mm(text, height, mirror=False)
        assert any(p.interiors for p in shapely.get_parts(plain))
        cut = build_tiles.stencil(plain, max(0.1 * height, 1.0))
        assert not any(p.interiors for p in shapely.get_parts(cut)) and cut.bounds == pytest.approx(plain.bounds, abs=0.3)
        assert 0.7 * plain.area < cut.area < plain.area and cut.difference(plain).area < 1e-3
        sheet = plain.envelope.buffer(5).difference(cut)
        assert sheet.geom_type == "Polygon" and sheet.buffer(-0.3).geom_type == "Polygon"          # in one piece, and not by a thread
    assert build_tiles.stencil(one := build_tiles.id_text_mm("17", 12, mirror=False), 1.0).equals(one)


def test_keys_of_the_connectors(tmp_path, capsys):
    """Built on their own or with all tiles, with a state of their own; not with some tiles unless asked for."""
    cfg, _ = project(tmp_path, variant="full")
    def state():
        return {t.tag: (t.label, t.state) for t in build_tiles.tile_status(load_config(cfg))[0]}.get(KEYS)
    assert state() == ("Bowties", "new")
    build(load_config(cfg), tiles=[KEYS])
    path = tmp_path / "tiles" / "dovetail_keys.3mf"
    assert "6 keys on 1 plate" in capsys.readouterr().out and os.listdir(tmp_path / "tiles") == [path.name] and state()[1] == "current"
    stamp = path.stat().st_mtime_ns
    build(load_config(cfg), tiles=[KEYS, LAYOUT])
    assert "Bow-tie keys: up to date" in capsys.readouterr().out and path.stat().st_mtime_ns == stamp
    assert sorted(os.listdir(tmp_path / "tiles")) == [path.name, "layout.3mf"]
    text = cfg.read_text(encoding="utf-8")
    cfg.write_text(text.replace("DOVETAIL_HEIGHT_MM = 7.4", "DOVETAIL_HEIGHT_MM = 6.0"), encoding="utf-8")
    assert state()[1] == "outdated"
    build(load_config(cfg), tiles=["1"])
    assert state()[1] == "outdated" and path.stat().st_mtime_ns == stamp
    (tmp_path / "interim" / "bowties.gpkg").unlink()
    assert state()[1] == "unavailable"
    cfg.write_text(re.sub(r"(?m)^BOWTIES_PATH.*\n", "", text), encoding="utf-8")
    assert state() is None
    with pytest.raises(SystemExit, match="no bow-tie connectors"):
        build(load_config(cfg), tiles=[KEYS])


def test_holes_at_the_edge_of_the_layout(tmp_path, capsys):
    """A warning for those too close to it and for those outside, only if there are holes."""
    cfg, _ = project(tmp_path, overrides={"paths": {"OVERHANG_PATH": "inner.gpkg"}})
    c = load_config(cfg)
    border, mm = gpd.read_file(c.BORDER_PATH), c.MM_TO_M
    inner = border.buffer(-5 * mm)
    inner.to_file(tmp_path / "inner.gpkg")
    build(c, tiles=[LAYOUT])
    assert "mounting hole" not in capsys.readouterr().out
    x, _, _, _ = inner.total_bounds
    y = inner.union_all().centroid.y + 8 * mm
    places = gpd.GeoSeries([Point(x + d * mm, y + k * 2 * mm) for k, d in enumerate((20, 6, 4, -1))], crs=border.crs)
    r = c.TEMPLATES_MOUNT_HOLE_DIAMETER_MM / 2
    places.to_file(tmp_path / "holes.gpkg")
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("[paths]", '[paths]\nMOUNT_POINTS_PATH = "holes.gpkg"'), encoding="utf-8")
    edge = [inner.union_all().boundary.distance(p) / mm - r if inner.union_all().contains(p) else -9 for p in places]
    build(load_config(cfg), tiles=[LAYOUT])
    out = capsys.readouterr().out
    for n, what in ((sum(0 < e < 3 for e in edge), "less than 3 mm from the edge of the layout"), (sum(e <= 0 for e in edge), "cut off by the edge")):
        assert n == 1 and f"1 mounting hole {what}" in out, (edge, out)


def test_layout_border_and_tiles(tmp_path, capsys):
    """The prep stage sets the outline back by so many mm on the print; tiles and layout in one run, each out of date on its own."""
    cfg, prep = make_project(tmp_path, overrides={"paths": {"OVERHANG_PATH": "interim/layout_border.gpkg"}})
    prep.write_text(prep.read_text(encoding="utf-8") + "\n[layout_border]\nLAYOUT_SETBACK_MM = 4.0\n", encoding="utf-8")
    assert "Layout border 4 mm inside" in run("tiler.core.prep_inputs", prep)
    c = load_config(cfg)
    inner, border = (gpd.read_file(p).union_all() for p in (c.OVERHANG_PATH, c.BORDER_PATH))
    assert inner.within(border) and inner.boundary.distance(border.boundary) == pytest.approx(4 * c.MM_TO_M, rel=1e-3)
    build(c, tiles=["1", LAYOUT])
    out = capsys.readouterr().out
    assert "1 built" in out and "Building the layout" in out and "FAILED" not in out, out
    assert sorted(os.listdir(tmp_path / "tiles")) == ["layout.3mf", "tile_01.3mf"]
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("TEMPLATES_HEIGHT_MM = 5.0", "TEMPLATES_HEIGHT_MM = 3.0"), encoding="utf-8")
    assert tile_states(cfg) == ["current", "new", "new", "new"]
    build(load_config(cfg))                                          # an old layout doesn't stop a run for the tiles
    assert tile_states(cfg) == ["current"] * 4
    prep.write_text(prep.read_text(encoding="utf-8").replace("SETBACK_MM = 4.0", "SETBACK_MM = 500"), encoding="utf-8")
    with pytest.raises(AssertionError, match="lower LAYOUT_SETBACK_MM"):
        run("tiler.core.prep_inputs", prep, "--only", "layout_border")


def test_moved_project_and_rebuild(tmp_path, capsys):
    """A copied project (folder names outside the system's usual alphabet, new file times) keeps its tiles; changed settings or inputs
    never delete tiles unless asked to."""
    project(tmp_path / "here")
    build(load_config(tmp_path / "here" / "project.toml"))
    first = contents(tmp_path / "here" / "tiles")
    moved = tmp_path / "déjà 地図"
    shutil.copytree(tmp_path / "here", moved)
    again = run("tiler.core.prep_inputs", moved / "prep.toml")
    assert "Land mask: up to date" in again and "DEM: up to date" in again and "déjà 地図" in again
    for f in moved.rglob("*"):
        if f.suffix in (".gpkg", ".tif"):
            os.utime(f, (1, 1))
    assert "4 already built" in run("tiler.core.build_tiles", moved / "project.toml")
    assert contents(moved / "tiles") == first

    cfg = moved / "project.toml"
    text = cfg.read_text(encoding="utf-8")
    forest = gpd.read_file(moved / "forest.gpkg")
    for change in ("input", "setting"):
        if change == "input":
            forest.assign(geometry=forest.buffer(-500)).to_file(moved / "forest.gpkg", driver="GPKG")
        else:
            forest.to_file(moved / "forest.gpkg", driver="GPKG")          # back to the old shape: the same input again
            build(load_config(cfg))
            cfg.write_text(text.replace("PRINT_SIZE_MM = 80.0", "PRINT_SIZE_MM = 60.0"), encoding="utf-8")
        with pytest.raises(SystemExit, match="--rebuild"):
            build(load_config(cfg))
        assert contents(moved / "tiles") == first
    out = run("tiler.core.build_tiles", cfg, "--rebuild")
    assert "4 built" in out and contents(moved / "tiles") != first


def test_projects_do_not_affect_each_other(tmp_path):
    """Build A, then B (other scale and settings), then A again from scratch, in ONE process: both A builds must be identical."""
    a, _ = project(tmp_path / "a")
    b, _ = project(tmp_path / "b", overrides={"print": {"PRINT_SIZE_MM": 60.0}, "terrain": {"BASE_MM": 6.0}, "marks": {"MARK_ID_ENABLED": True, "MARK_ARROW_ENABLED": True}})
    cfg_a, cfg_b = load_config(a), load_config(b)
    assert (cfg_a.SCALE, cfg_b.SCALE) == pytest.approx((500_000, 666_667), rel=1e-5)
    build(cfg_a)
    first = contents(tmp_path / "a" / "tiles")
    build(cfg_b)
    for t in (tmp_path / "a" / "tiles").glob("*.3mf"):
        t.unlink()
    build(cfg_a)
    assert contents(tmp_path / "a" / "tiles") == first
    assert contents(tmp_path / "b" / "tiles") != first


# ---------------------------------------------------------------- state of the prep stages, stopped runs
def states(prep):
    """{stage: (state, edited)} as --status gives it."""
    return {s["stage"]: (s["state"], s["edited"]) for s in prep_inputs.stage_status(load_prep_config(prep))}


def test_status_changes_nothing_and_agrees_with_a_run(tmp_path):
    _, prep = make_project(tmp_path, variant="full")
    text = prep.read_text(encoding="utf-8").replace("[land_mask]", '[land_mask]\nLAND_EDITS = "land_edits.gpkg"')
    prep.write_text(text + '[ice]\nICE_SOURCE = ""\nICE_MIN_AREA_KM2 = 0.0\n\n[info]\n', encoding="utf-8")       # info: on only with its section
    files = sorted(tmp_path.rglob("*"))
    waiting, new, off, problem, current =(("waiting", False), ("new", False), ("off", False), ("problem", False), ("current", False))
    assert states(prep) == {"print": new, "land_mask": new, "unmapped": waiting, "dem_collect": off, "dem": waiting, "cover_collect": off, "all_veg": off, "crops": off, "forest": off, "ice": problem, "water_collect": off, "water": off,
                            "outer_border": off, "tile_grid": off, "bowties": new, "mount_points": off, "layout_border": off, "info": waiting}
    out = run("tiler.core.prep_inputs", prep, "--status")
    assert "Land mask: not run yet" in out and "DEM: waiting for Land mask" in out and "Glaciers: ICE_SOURCE is not set" in out
    assert sorted(tmp_path.rglob("*")) == files                       # no edits file, no interim folder

    run("tiler.core.prep_inputs", prep, "--only", "land_mask,unmapped,dem")
    assert [states(prep)[s] for s in ("land_mask", "unmapped", "dem")] == [current] * 3
    from tiler.core import gpkg_extent
    assert gpkg_extent.extent(tmp_path / "land_edits.gpkg")          # empty layers, but an extent for QGIS (the border's)
    (tmp_path / "land_edits.gpkg").unlink()                          # a run would make an empty one: no change
    assert states(prep)["land_mask"] == current

    mask = tmp_path / "interim" / "land_mask.gpkg"
    land = gpd.read_file(mask)
    land.assign(geometry=land.buffer(-100)).to_file(mask, layer="land_mask", driver="GPKG")
    assert states(prep) | {"ice": None} == {"print": new, "land_mask": ("current", True), "unmapped": ("outdated", False), "dem_collect": off, "dem": ("outdated", False),
                                            "cover_collect": off, "all_veg": off, "crops": off, "forest": off, "ice": None, "water_collect": off, "water": off,
                                            "outer_border": off, "tile_grid": off, "bowties": new, "mount_points": off, "layout_border": off,
                                            "info": new}
    prep.write_text(prep.read_text(encoding="utf-8").replace("LAND_CLIP_PAD_KM = 20.0", "LAND_CLIP_PAD_KM = 10.0"), encoding="utf-8")
    assert states(prep)["land_mask"] == ("outdated", True)
    run("tiler.core.prep_inputs", prep, "--only", "land_mask", "--overwrite-edits-of", "land_mask")
    assert states(prep)["land_mask"] == current


def test_print_and_printer(tmp_path):
    """The first stage: its problems make the others wait; a new printer or template puts it out of date, and only it."""
    cfg, prep = make_project(tmp_path)
    run("tiler.core.prep_inputs", prep)
    assert states(prep)["print"] == states(prep)["land_mask"] == ("current", False)
    found = json.loads((tmp_path / "interim" / "print.json").read_text(encoding="utf-8"))
    assert found["printer"] == "H2D" and found["tile_zone_mm"] == [300, 320] and found["print_size_mm"] == 80
    text = cfg.read_text(encoding="utf-8")
    cfg.write_text(text.replace('TARGET_PRINTER = "H2D"', 'TARGET_PRINTER = "P1S"'), encoding="utf-8")
    assert states(prep)["print"] == ("outdated", False) and states(prep)["land_mask"] == ("current", False)
    for wrong, says in (("CRS = 3338", 'CRS = ""'), ("CRS = 3338", "CRS = 4326"), ("PRINT_SIZE_MM = 80.0", 'PRINT_SIZE_MM = ""')):
        cfg.write_text(text.replace(*(wrong, says)), encoding="utf-8")
        status = {s["stage"]: s for s in prep_inputs.stage_status(load_prep_config(prep))}
        assert status["print"]["state"] == "problem" and status["land_mask"]["state"] == "waiting", says
        assert status["land_mask"]["text"] == "waiting for Print and printer"
    assert "not projected" in prep_inputs.print_problem({**load_prep_config(prep)["BUILD"], "PRINT_SIZE_MM": 80.0, "CRS": 4326})
    with pytest.raises(AssertionError, match="Land mask: waiting for Print and printer"):
        run("tiler.core.prep_inputs", prep, "--only", "land_mask")


def test_print_for_prusaslicer(tmp_path):
    """PrusaSlicer: no Studio template and no printer, the bed as typed in; only the print stage goes out of date."""
    cfg, prep = make_project(tmp_path)
    run("tiler.core.prep_inputs", prep)
    text = cfg.read_text(encoding="utf-8")
    prusa = text.replace('SLICER = "bambu"', 'SLICER = "prusa"')
    for key, value in (("BED_W_MM", 250.0), ("BED_D_MM", 210.0), ("DUAL_W_MM", 250.0), ("DUAL_D_MM", 210.0)):
        prusa = re.sub(rf"(?m)^{key} = [0-9.]+", f"{key} = {value}", prusa)
    cfg.write_text(prusa, encoding="utf-8")
    assert load_config(cfg).BAMBU_TEMPLATE_3MF is None
    assert states(prep)["print"] == ("outdated", False) and states(prep)["land_mask"] == ("current", False)
    run("tiler.core.prep_inputs", prep, "--only", "print")
    found = json.loads((tmp_path / "interim" / "print.json").read_text(encoding="utf-8"))
    assert (found["slicer"], found["printer"], found["slicer_template"], found["tile_zone_mm"]) == ("PrusaSlicer", None, None, [250, 210])
    cfg.write_text(prusa.replace('SLICER = "prusa"', 'SLICER = "cura"'), encoding="utf-8")
    with pytest.raises(SystemExit, match="SLICER must be one of"):
        load_config(cfg)


PRUSA_BED = {"SLICER": "prusa", "BED_W_MM": 250.0, "BED_D_MM": 210.0, "DUAL_W_MM": 250.0, "DUAL_D_MM": 210.0, "DUAL_X_MM": ""}


def test_tiles_for_prusaslicer(tmp_path):
    """PrusaSlicer's way: one mesh per object with its parts as triangle ranges, its paint attribute, its layer-height file, settings on the object,
    no printer settings. Switching to Bambu Studio only re-fits the tiles, with the same shape and paint."""
    cfg, _ = project(tmp_path, overrides={"plate_fitting": PRUSA_BED, "marks": {"MARK_ID_ENABLED": True, "MARK_ARROW_ENABLED": True}})
    build(load_config(cfg))
    tile = tmp_path / "tiles" / "tile_02.3mf"
    with zipfile.ZipFile(tile) as z:
        names, model = z.namelist(), z.read("3D/3dmodel.model").decode()
        settings = z.read("Metadata/Slic3r_PE_model.config").decode()
        assert z.read("Metadata/Slic3r_PE_layer_heights_profile.txt").startswith(b"object_id=1|")
        assert b'bed_idx="0"' in z.read("Metadata/Prusa_Slicer_wipe_tower_information.xml")
    assert not {"Metadata/project_settings.config", "Metadata/model_settings.config"} & set(names)
    assert "slic3rpe:mmu_segmentation=" in model and "paint_color" not in model and model.count("<object ") == 1
    assert 'key="perimeter_generator" value="arachne"' in settings and 'value="ParameterModifier"' in settings
    assert 'key="top_fill_pattern" value="concentric"' in settings and 'key="external_perimeters_first" value="1"' in settings
    V, F, inlay, paint = build_tiles.read_tile_3mf(tile)
    assert isinstance(inlay, tuple) and paint is not None and len(paint) == len(F) and F.max() == len(V) - 1
    assert inlay[1].min() == 0 and inlay[1].max() == len(inlay[0]) - 1
    build(load_config(cfg), tiles=[LAYOUT])                           # several plates: a folder with a project per plate, each on the first bed
    sheets = sorted(p.name for p in (tmp_path / "tiles" / "layout").iterdir())
    assert sheets == [f"tile_0{i}_template.3mf" for i in range(1, 5)] and not (tmp_path / "tiles" / "layout.3mf").exists()
    assert all(zipfile.ZipFile(tmp_path / "tiles" / "layout" / s).read("3D/3dmodel.model").count(b"<item ") == 1 for s in sheets)
    states, _ = build_tiles.tile_status(load_config(cfg))
    assert states[-1].tag == LAYOUT and states[-1].state == "current"
    build(load_config(cfg), tiles=[LAYOUT], rebuild=True)             # replaced as a whole
    assert sorted(p.name for p in (tmp_path / "tiles" / "layout").iterdir()) == sheets

    text = cfg.read_text(encoding="utf-8")
    cfg.write_text(text.replace('SLICER = "prusa"', 'SLICER = "bambu"'), encoding="utf-8")
    assert tile_states(cfg) == ["refit"] * 4
    build(load_config(cfg))
    V2, F2, inlay2, paint2 = build_tiles.read_tile_3mf(tile)
    assert np.allclose(V, V2, atol=1e-5) and (F == F2).all() and list(paint) == list(paint2)
    assert np.allclose(inlay[0], inlay2[0], atol=1e-5) and (inlay[1] == inlay2[1]).all()
    assert "paint_color=" in zipfile.ZipFile(tile).read("3D/3dmodel.model").decode()


@pytest.mark.parametrize("moment", ["before the result is in place", "after the result is in place"])
def test_stopped_run(tmp_path, monkeypatch, moment):
    """A stage stopped at its worst moments runs again next time, and what it left is not taken for a hand edit. Hand edits still are."""
    _, prep = project(tmp_path)
    mask, original = tmp_path / "interim" / "land_mask.gpkg", prep.read_text(encoding="utf-8")
    prep.write_text(original.replace("[land_mask]", '[land_mask]\nLAND_EDITS = "land_edits.gpkg"'), encoding="utf-8")
    config = load_prep_config(prep)
    config["OVERWRITE_EDITS"] = []
    prep_inputs.plan_land_mask(config, create=True)                   # makes the edits file
    gpd.GeoDataFrame({"note": ["x"]}, geometry=[MultiPolygon([box(2_000, 2_000, 4_000, 4_000)])], crs=CRS).to_file(
        tmp_path / "land_edits.gpkg", layer="add", driver="GPKG", mode="a")

    class Stopped(Exception):
        pass

    def stop(*a):
        raise Stopped
    real = prep_inputs.replace_file
    if moment.startswith("before"):
        monkeypatch.setattr(prep_inputs, "replace_file", lambda tmp, out: real(tmp, out) if str(tmp) == str(out) else stop())
    else:
        monkeypatch.setattr(prep_inputs, "stage_done", stop)
    with pytest.raises(Stopped):
        prep_inputs.stage_land_mask(config, False)
    monkeypatch.undo()
    (tmp_path / "interim" / "land_mask.gpkg.part.gpkg-journal").write_bytes(b"left over")
    assert states(prep)["land_mask"] == ("outdated", False)
    prep.write_text(original, encoding="utf-8")                       # back to the settings of the last finished run: the file may be another
    assert states(prep)["land_mask"] == ("outdated", False)
    kept = mask.read_bytes()
    land = gpd.read_file(mask)
    land.assign(geometry=land.buffer(-100)).to_file(mask, layer="land_mask", driver="GPKG")
    assert states(prep)["land_mask"] == ("outdated", True)
    mask.write_bytes(kept)
    assert "up to date" not in run("tiler.core.prep_inputs", prep, "--only", "land_mask")
    assert states(prep)["land_mask"] == ("current", False)
    assert gpd.read_file(mask).area.sum() / 1e6 == pytest.approx(380, abs=2)


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows keeps open files from being replaced")
def test_result_open_in_another_program(tmp_path):
    """Said before the work starts, not after it."""
    _, prep = project(tmp_path)
    with open(tmp_path / "interim" / "land_mask_debug.gpkg", "rb"):
        r = subprocess.run([sys.executable, "-m", "tiler.core.prep_inputs", str(prep), "--force"], cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
    assert r.returncode != 0 and "land_mask_debug.gpkg can't be replaced" in r.stderr and "Reading" not in r.stdout
    assert states(prep)["land_mask"] == ("current", False)


# ---------------------------------------------------------------- some tiles, and what is up to date
def tile_states(cfg):
    tiles, problem = build_tiles.tile_status(load_config(cfg))
    assert not problem
    assert tiles.pop().tag == LAYOUT
    return [t.state for t in tiles]


def test_only_some_tiles(tmp_path):
    """Tiles built one by one are those of a whole run; after a change the others stay, and every tile knows whether it is up to date."""
    cfg, _ = project(tmp_path / "a")
    whole, _ = project(tmp_path / "b")
    build(load_config(whole))
    want = contents(tmp_path / "b" / "tiles")
    tiles, text = tmp_path / "a" / "tiles", cfg.read_text(encoding="utf-8")
    assert tile_states(cfg) == ["new"] * 4 and not tiles.exists() and not list((tmp_path / "a").glob("*.json"))
    with pytest.raises(SystemExit, match="no tile '7'.*1, 2, 3, 4"):
        build(load_config(cfg), tiles=["7"])
    assert "Building 2 tiles" in run("tiler.core.build_tiles", cfg, "--tiles", 1, "tile_03")
    assert tile_states(cfg) == ["current", "new", "current", "new"]

    cfg.write_text(text.replace("VERT_EXAG = 2.0", "VERT_EXAG = 3.0"), encoding="utf-8")
    assert tile_states(cfg) == ["outdated", "new", "outdated", "new"]
    with pytest.raises(SystemExit, match="2 of the 2 tiles"):
        build(load_config(cfg))
    build(load_config(cfg), tiles=["1", "2"])
    assert tile_states(cfg) == ["current", "current", "outdated", "new"]
    now = contents(tiles)
    assert now["tile_03.3mf"] == want["tile_03.3mf"] and now["tile_01.3mf"] != want["tile_01.3mf"]

    cfg.write_text(text, encoding="utf-8")                            # back again: only what is out of date now
    assert tile_states(cfg) == ["outdated", "outdated", "current", "new"]
    stamp = (tiles / "tile_03.3mf").stat().st_mtime_ns
    assert "Building 2 tiles (1 already built)" in run("tiler.core.build_tiles", cfg, "--tiles", 1, 2, 3)
    assert (tiles / "tile_03.3mf").stat().st_mtime_ns == stamp
    build(load_config(cfg))
    assert contents(tiles) == want and tile_states(cfg) == ["current"] * 4
    build(load_config(cfg), tiles=["3"], rebuild=True)                # up to date, but asked for
    assert (tiles / "tile_03.3mf").stat().st_mtime_ns != stamp and contents(tiles) == want

    cfg.write_text(text.replace("PLATE_MARGIN_MM = 5.0", "PLATE_MARGIN_MM = 6.0"), encoding="utf-8")
    assert tile_states(cfg) == ["refit"] * 4                          # nothing is built again, only these are put on their plates
    out = run("tiler.core.build_tiles", cfg, "--tiles", 4)
    assert "Re-fitting 1 existing" in out and tile_states(cfg) == ["refit"] * 3 + ["current"]
    (tmp_path / "a" / "forest.gpkg").unlink()
    states, problem = build_tiles.tile_status(load_config(cfg))
    assert "FOREST_PATH not found" in problem and {t.state for t in states if t.tag != LAYOUT} == {"unknown"}


def test_build_stopped_at_a_bad_moment(tmp_path):
    """Between putting a tile in place and writing that down: the file counts as what it is."""
    cfg = load_config(make_project(tmp_path)[0])
    (tmp_path / "tiles").mkdir()
    for tag in ("tile_01", "tile_02"):
        (tmp_path / "tiles" / f"{tag}.3mf").write_bytes(b"old")
    record = build_tiles.TileRecord(cfg)
    assert record.there(["tile_01"]) == ["tile_01.3mf"]
    record.done("tile_01", "a", "a")
    record.done("tile_02", "a", "a")
    record.starts(["tile_01", "tile_02", "tile_03"], "b", "b")
    (tmp_path / "tiles" / "tile_01.3mf").write_bytes(b"new one")
    again = build_tiles.TileRecord(cfg)
    assert [again.of(f"tile_0{i}").get("sig") for i in (1, 2, 3)] == ["b", "a", None]


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows keeps open files from being replaced")
def test_tile_open_in_another_program(tmp_path):
    cfg, _ = project(tmp_path)
    build(load_config(cfg), tiles=["1"])
    with open(tmp_path / "tiles" / "tile_01.3mf", "rb"), pytest.raises(SystemExit, match="tile_01.3mf can't be replaced"):
        build(load_config(cfg), tiles=["1"], rebuild=True)
    assert tile_states(cfg)[0] == "current"


def alive(pid):
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True
    import ctypes
    handle = ctypes.windll.kernel32.OpenProcess(0x100000, False, pid)          # may wait for it
    running = bool(handle) and ctypes.windll.kernel32.WaitForSingleObject(handle, 0) == 0x102
    if handle:
        ctypes.windll.kernel32.CloseHandle(handle)
    return running


def test_workers_end_with_the_main_process(tmp_path):
    """Stopped in any way, even killed: the workers don't go on by themselves."""
    cfg, _ = project(tmp_path, n_workers=2, variant="full")             # its tile 2 takes a while
    p = subprocess.Popen([sys.executable, "-m", "tiler.core.build_tiles", str(cfg), "--tiles", "2", "4", "--events"], cwd=ROOT, stdout=subprocess.PIPE,
                         text=True, encoding="utf-8")
    pids, at_work = [], set()
    for line in p.stdout:
        if line.startswith("\x1e"):
            event = json.loads(line[1:])
            if event["event"] == "worker":
                pids.append(event["pid"])
            elif event["event"] == "tile":
                at_work.add(event["tag"])
            if len(pids) == 2 and len(at_work) == 2:
                break
    assert len(pids) == 2 and all(map(alive, pids))
    p.kill()
    p.wait()
    p.stdout.close()
    end = time.time() + 60
    while any(map(alive, pids)):
        assert time.time() < end
        time.sleep(0.2)
    assert not list((tmp_path / "tiles").glob("tile_02.3mf"))
