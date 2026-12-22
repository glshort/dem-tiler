"""What the prep nodes make of the synthetic map's sources: land mask, DEM, unmapped land, vegetation, glaciers, surface water, Print Settings.
(The same nodes against `main`'s prep stages: test_graph.py, test_graph_layers.py with DEM_TILER_COMPARE.)"""
import json
import subprocess
import sys

import geopandas as gpd
import numpy as np
import pytest
import rasterio
import rasterio.features
from shapely.geometry import Point, box

from synthetic import CENTRE, CRS, H_M, NODATA, ROOT, W_M, make_project, prepare, run
from tiler.core.graph import Graph
from tiler.core.runner import status

# sizes of the old prep stages' settings, on the print at 1 : 500,000
COVER = {"res_mm": 0.2, "min_cover": 0.5, "min_patch_mm2": 0.8, "close_gaps_mm": 0.4, "fill_holes_mm2": 12.0, "smooth_passes": 2}
WATER = {"min_source_mm2": 2.0, "close_gaps_mm": 0.2, "min_area_mm2": 4.0, "fill_holes_mm2": 4.0, "grow_mm": 0.1}


def add(g, type_, name, links, **settings):
    g.add(type_, name, **settings)
    for name_in, sources in links.items():
        for s in [sources] if isinstance(sources, str) else sources:
            g.connect(s, name, name_in)
    return name


def states(g):
    return {s["node"]: s["state"] for s in status(Graph.load(g.folder))}


def read(folder, node, file):
    return gpd.read_file(folder / "interim" / node / file)


def test_land_mask_and_heights(tmp_path):
    make_project(tmp_path)
    g = prepare(tmp_path, now=False)
    out = run("tiler.core.graph", tmp_path)
    assert "7 of 7 nodes run" in out, out
    land = read(tmp_path, "land", "land_mask.gpkg")
    assert land.area.sum() / 1e6 == pytest.approx(380, abs=2)
    dem = tmp_path / "interim" / "dem"
    with rasterio.open(dem / "dem_mosaic.tif") as before, rasterio.open(dem / "dem.tif") as after:
        assert after.res == (134.0, 134.0)               # 0.67 x 0.4 mm nozzle at 1 : 500,000
        raw, z = before.read(1), after.read(1)
        assert (raw == NODATA).any()
        border = gpd.read_file(tmp_path / "interim" / "border" / "outer_border.gpkg").geometry
        in_border = rasterio.features.geometry_mask(border, z.shape, after.transform, invert=True)
        assert np.isfinite(z).all() and ((z != NODATA) == in_border).all()       # clipped by cell centre, no holes left
        on_land = rasterio.features.geometry_mask(land.geometry, z.shape, after.transform, invert=True)
        assert (z[in_border & ~on_land] == 0).all()      # sea
        known = on_land & (raw != NODATA)
        assert (z[known] == raw[known]).all()            # real data untouched
        assert (z[on_land & (raw == NODATA)] > 0).all()  # hole on the slope filled
    assert run("tiler.core.graph", tmp_path).startswith("0 of") and set(states(g).values()) == {"current"}


def test_unmapped_land(tmp_path):
    """Neighbouring land is fitted to the land mask: overlap cut out, closed gap filled, inlet left open, islet and other features out."""
    make_project(tmp_path, variant="full")
    prepare(tmp_path, unmapped=True)
    land, near = read(tmp_path, "land", "land_mask.gpkg").union_all(), read(tmp_path, "beyond", "unmapped_land.gpkg").union_all()
    assert land.intersection(near).area < 1
    cx, cy = CENTRE
    assert near.contains(Point(cx + 11_100, cy))                      # the closed gap
    assert not near.intersects(Point(cx + 11_000, 2_200))             # the inlet
    assert not near.intersects(Point(2_250, 2_250)) and not near.intersects(Point(2_000, H_M - 2_000))
    assert len(gpd.read_file(tmp_path / "interim" / "beyond" / "unmapped_land_debug.gpkg", layer="filled_gaps")) == 1
    with rasterio.open(tmp_path / "interim" / "dem" / "dem.tif") as src:
        on_land = rasterio.features.geometry_mask([land, near], src.shape, src.transform, invert=True)
        assert (src.read(1)[~on_land & (src.read(1) != NODATA)] == 0).all()


def test_coast_step_is_eased(tmp_path):
    """Where the neighbour's coast stops short of the mapped one, the node eases it, says so and shows it; it can be turned off."""
    make_project(tmp_path, variant="full")
    cx, _ = CENTRE
    for name, shape, cols in (("land_source", box(0, 0, cx, 20_000), {}), ("neighbour", box(cx - 300, 0, W_M, 19_800), {"name": ["neighbour"]})):
        (tmp_path / f"{name}.gpkg").unlink()
        gpd.GeoDataFrame(cols, geometry=[shape], crs=CRS).to_file(tmp_path / f"{name}.gpkg", driver="GPKG")
    g = prepare(tmp_path, unmapped=True, now=False)
    out = run("tiler.core.graph", tmp_path, "--to", "beyond")
    assert "coast step of 200 m" in out and "added 0.200 km2" in out, out
    land, near = read(tmp_path, "land", "land_mask.gpkg").union_all(), read(tmp_path, "beyond", "unmapped_land.gpkg").union_all()
    assert near.contains(Point(cx + 100, 19_950)) and not near.intersects(Point(cx + 1_950, 19_950)) and land.intersection(near).area < 1
    assert land.equals(box(0, 0, cx, 20_000))
    eased = gpd.read_file(tmp_path / "interim" / "beyond" / "unmapped_land_debug.gpkg", layer="coast_eased")
    assert eased.step_m[0] == pytest.approx(200, abs=10)
    g.set("beyond", "ease_ratio", 0)
    g.save()
    assert "coast step" not in run("tiler.core.graph", tmp_path, "--to", "beyond")
    assert read(tmp_path, "beyond", "unmapped_land.gpkg").total_bounds[3] == pytest.approx(19_800)
    g.set("beyond", "ease_ratio", -1)
    assert g.problems("beyond")


def test_vegetation(tmp_path):
    """Land cover becomes two outlines: gaps closed, small holes filled, specks dropped, clipped to the land."""
    make_project(tmp_path, variant="veg")
    g = prepare(tmp_path, now=False)
    add(g, "cover_data", "cover", {"extents": "land"}, files=["land_cover.tif"])
    add(g, "all_vegetation", "veg", {"data": "cover", "extents": "land"}, classes=[1, 2], grow_mm=0.0, **COVER)
    add(g, "forest", "trees", {"data": "cover", "extents": "land"}, classes=[1], grow_mm=0.2, **COVER)
    g.save()
    run("tiler.core.graph", tmp_path)
    land, veg, forest = (read(tmp_path, n, f).union_all() for n, f in (("land", "land_mask.gpkg"), ("veg", "all_vegetation.gpkg"), ("trees", "forest.gpkg")))
    cx, cy = CENTRE
    assert veg.difference(land).area < 1 and forest.difference(land).area < 1
    assert veg.contains(Point(cx + 5_000, cy)) and veg.contains(Point(cx + 8_000, cy))      # small hole filled, gap closed
    assert not veg.intersects(Point(cx, cy + 5_000))                                        # big hole kept
    assert veg.area / 1e6 == pytest.approx(380.1 - 12.6, rel=0.01)
    assert forest.area / 1e6 == pytest.approx(np.pi * 2.6 ** 2, rel=0.02)                   # grown by 100 m, the speck is gone
    assert forest.centroid.distance(Point(cx - 4_000, cy)) < 20                             # in place after reprojection
    assert run("tiler.core.graph", tmp_path).startswith("0 of")
    for key, value in (("min_cover", 1.5), ("smooth_passes", 1.5), ("grow_mm", -1)):
        was = g.settings("trees")[key]
        g.set("trees", key, value)
        assert g.problems("trees"), key
        g.set("trees", key, was)


def test_layer_drawn_on_unmapped_land(tmp_path):
    """A glacier node whose extents take the unmapped land too keeps what lies there; with the land mask alone it is clipped to it."""
    cx, cy = CENTRE
    glacier = box(cx + 7_000, cy - 6_000, cx + 14_000, cy - 4_000)          # from the island onto the neighbour's mainland
    make_project(tmp_path, variant="full")
    gpd.GeoDataFrame(geometry=[glacier], crs=CRS).to_file(tmp_path / "glaciers.gpkg", driver="GPKG")
    g = prepare(tmp_path, unmapped=True, now=False)
    add(g, "glaciers", "ice", {"extents": "land"}, source="glaciers.gpkg", min_area_mm2=0.0)
    g.save()
    run("tiler.core.graph", tmp_path)
    near = read(tmp_path, "beyond", "unmapped_land.gpkg").union_all()
    first = read(tmp_path, "ice", "glaciers.gpkg").union_all()
    assert first.intersection(near).area < 1 and first.area > 1e6
    assert "beyond" not in g.deps("ice")
    g.connect("beyond", "ice", "extents")
    g.save()
    assert states(g)["ice"] == "outdated"
    run("tiler.core.graph", tmp_path)
    drawn = read(tmp_path, "ice", "glaciers.gpkg").union_all()
    assert drawn.contains(Point(cx + 12_000, cy - 5_000)) and drawn.intersection(near).area > 1e6
    assert drawn.difference(glacier).area < 1                                # never past the source, nor the land


def test_glaciers(tmp_path):
    """Glaciers are dissolved, small ones dropped, clipped to the land mask."""
    make_project(tmp_path, variant="veg")
    g = prepare(tmp_path, now=False)
    add(g, "glaciers", "ice", {"extents": "land"}, source="glaciers.gpkg", min_area_mm2=0.4)
    g.save()
    run("tiler.core.graph", tmp_path, "--to", "ice")
    land, ice = read(tmp_path, "land", "land_mask.gpkg").union_all(), read(tmp_path, "ice", "glaciers.gpkg")
    parts = ice.explode().area / 1e6
    assert len(parts) == 2 and parts.max() == pytest.approx(8.0)                            # 4 x 2 km, the overlap counted once
    assert ice.union_all().difference(land).area < 1 and parts.min() == pytest.approx(4.0, abs=0.1)     # cut at the coast
    assert len(gpd.read_file(tmp_path / "interim" / "ice" / "debug.gpkg", layer="dropped_small")) == 1


def test_surface_water(tmp_path):
    """Lakes and rivers are picked by type and size, joined up, small islands filled, widened; the river reaches the shore."""
    make_project(tmp_path, variant="veg")
    g = prepare(tmp_path, now=False)
    add(g, "water_data", "lakes", {"extents": "land"}, files="lakes.gpkg", where="kind IN ('Lake', 'River')")
    add(g, "surface_water", "water", {"data": "lakes", "extents": "land"}, **WATER)
    g.save()
    run("tiler.core.graph", tmp_path, "--to", "water")
    water = read(tmp_path, "water", "surface_water.gpkg").explode(index_parts=False).reset_index(drop=True)
    cx, cy = CENTRE
    assert len(water) == 2                                                                  # lake, and the river as one piece
    lake = water.geometry[water.contains(Point(cx + 3_200, cy + 2_200))].iloc[0]
    assert lake.contains(Point(cx + 3_750, cy + 2_750)) and not lake.intersects(Point(cx + 5_500, cy + 4_500))       # small / big island
    assert lake.area == pytest.approx(4_100 ** 2 - 1_900 ** 2, rel=0.001)                   # 50 m wider on every side
    river = water.geometry[water.contains(Point(cx - 9_050, cy))].iloc[0]
    assert river.contains(Point(cx - 10_980, cy)) and not water.intersects(Point(cx, cy - 3_000)).any()     # to the shore; no bay


def test_print_settings(tmp_path):
    """Another printer puts it out of date, and only it runs; another make (bed typed in): no template or printer."""
    make_project(tmp_path)
    g = prepare(tmp_path, now=False)
    run("tiler.core.graph", tmp_path)
    found = json.loads((tmp_path / "interim" / "print" / "print.json").read_text(encoding="utf-8"))
    assert found["printer"] == "H2D" and found["tile_zone_mm"] == [300, 320] and found["size_mm"] == 80
    g.set("print", "printer", "P1S")
    g.save()
    now = states(g)
    assert now["print"] == "outdated"
    assert "1 of 7 nodes run, 6 up to date" in run("tiler.core.graph", tmp_path)          # the border doesn't mind
    for k, v in (("printer", "other"), ("bed_w_mm", 250.0), ("bed_d_mm", 210.0)):
        g.set("print", k, v)
    g.save()
    run("tiler.core.graph", tmp_path, "--to", "print")
    found = json.loads((tmp_path / "interim" / "print" / "print.json").read_text(encoding="utf-8"))
    assert (found["slicer"], found["printer"], found["template"], found["tile_zone_mm"]) == ("prusa", None, None, [250, 210])
    assert states(g)["land"] == "current"


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows keeps open files from being replaced")
def test_result_open_in_another_program(tmp_path):
    """Said, and the node runs again next time."""
    make_project(tmp_path)
    g = prepare(tmp_path)
    with open(tmp_path / "interim" / "land" / "land_mask_debug.gpkg", "rb"):
        r = subprocess.run([sys.executable, "-m", "tiler.core.graph", str(tmp_path), "--to", "land", "--force"], cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
    assert "land_mask_debug.gpkg can't be replaced" in r.stdout + r.stderr and states(g)["land"] == "outdated", r.stdout + r.stderr
