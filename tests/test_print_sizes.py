"""Sizes of the painted layers on the print: where they come from, and what they do to narrow water, narrow land and specks."""
import geopandas as gpd
import pytest
import shapely
from shapely.geometry import Point, box

from synthetic import CENTRE, make_project, prepare, run
from test_nodes import COVER, add, read
from tiler.core import print_sizes
from tiler.core.polygons import close_parts, widen_narrow


def test_where_a_size_comes_from():
    """On the ground, else on the print, else from the nozzle; the later sizes are off next to sizes on the ground."""
    def water(scale=1_000_000, nozzle=0.4, **values):
        return print_sizes.resolve("water", values.get, nozzle, scale)
    assert water()["WATER_MIN_WIDTH_M"] == 250 and water(scale=500_000)["WATER_MIN_WIDTH_M"] == 125 and water(nozzle=0.2)["WATER_MIN_WIDTH_M"] == 125
    assert water()["WATER_MIN_SOURCE_KM2"] == pytest.approx(4.41) and water(scale=500_000)["WATER_MIN_SOURCE_KM2"] == pytest.approx(4.41 / 4, rel=1e-3)
    assert water(WATER_GROW_MM=0.3)["WATER_GROW_M"] == 300 and water(WATER_GROW_MM="")["WATER_GROW_M"] == 105
    ground = water(WATER_GROW_M=200.0, WATER_GROW_MM=0.3)
    assert ground["WATER_GROW_M"] == 200 and ground["WATER_MIN_WIDTH_M"] == 0 and ground["WATER_MIN_LAND_M"] == 0
    assert water(WATER_GROW_M=200.0, WATER_MIN_WIDTH_MM=0.5)["WATER_MIN_WIDTH_M"] == 500
    assert water(scale=None)["WATER_GROW_M"] is None
    for bad in ({"WATER_GROW_MM": -1}, {"WATER_GROW_M": "wide"}, {"WATER_MIN_LAND_MM": True}):
        with pytest.raises(SystemExit, match=next(iter(bad))):
            print_sizes.check("water", bad.get)


def test_widen_narrow():
    """A river comes out about as wide as asked, whatever its width was; what is wide enough keeps its outline."""
    for width in (30, 60, 90):
        river = box(0, 0, 10_000, width)
        out = shapely.union_all(widen_narrow([river], 100))
        across = out.intersection(box(5_000, -1_000, 5_001, 1_000)).area
        assert 99 <= across <= 130 and out.buffer(1).contains(river)
    lake = box(0, 0, 1_000, 1_000)
    assert shapely.union_all(widen_narrow([lake], 100)).symmetric_difference(lake).area < 1
    both = shapely.union_all(widen_narrow([lake.union(box(900, 480, 5_000, 520))], 100))
    assert both.intersection(box(-100, 900, 800, 1_100)).symmetric_difference(box(0, 900, 800, 1_000)).area < 1
    assert both.intersection(box(3_000, 0, 3_001, 1_000)).area >= 99


def test_close_parts():
    """Land narrower than twice the distance is filled, wider land stays."""
    closed = shapely.union_all(close_parts([box(0, 0, 5_000, 500), box(0, 590, 5_000, 1_000), box(0, 1_120, 5_000, 1_500)], 50))
    assert closed.contains(Point(2_500, 545)) and not closed.intersects(Point(2_500, 1_060))


def test_layers_with_print_sizes(tmp_path):
    """1 : 500,000, 0.4 mm nozzle, sizes left to the nozzle: thin channels get the thinnest line's width, the thin land between them goes, specks are
    dropped."""
    make_project(tmp_path, variant="veg")
    cx, cy = CENTRE
    lines = [box(cx - 8_000, cy + y, cx - 1_000, cy + y + 40) for y in (0, 225, 3_000)]        # two channels 185 m apart (too far for the gap closing), one far off
    gpd.GeoDataFrame({"kind": ["River"] * 3}, geometry=lines, crs=gpd.read_file(tmp_path / "lakes.gpkg").crs).to_file(tmp_path / "lakes.gpkg")
    g = prepare(tmp_path, now=False)
    add(g, "water_data", "lakes", {"extents": "land"}, files="lakes.gpkg")
    add(g, "surface_water", "water", {"data": "lakes", "extents": "land"}, min_source_mm2=0, min_area_mm2=0, grow_mm=0.0)
    add(g, "cover_data", "cover", {"extents": "land"}, files=["land_cover.tif"])
    add(g, "forest", "trees", {"data": "cover", "extents": "land"}, classes=[1])
    add(g, "glaciers", "ice", {"extents": "land"}, source="glaciers.gpkg")
    g.save()
    run("tiler.core.graph", tmp_path)
    scale = 500_000
    line = 0.25 * scale / 1000
    water, forest, ice = read(tmp_path, "water", "surface_water.gpkg"), read(tmp_path, "trees", "forest.gpkg"), read(tmp_path, "ice", "glaciers.gpkg")
    strip = water.union_all().intersection(box(cx - 4_000, cy - 2_000, cx - 3_999, cy + 5_000))
    parts = sorted(shapely.get_parts(strip), key=lambda p: p.bounds[1])
    assert len(parts) == 2 and 0.99 * line <= parts[1].area <= 1.3 * line                     # the two close ones are one now
    assert parts[0].area > 225 + 40 + 0.5 * line
    min_piece = 2 * 0.25 ** 2 * (scale / 1000) ** 2
    forest, ice = forest.explode(), ice.explode()
    assert len(forest) and forest.area.min() >= min_piece and len(ice) and ice.area.min() >= 0.99 * min_piece
    assert run("tiler.core.graph", tmp_path, "--to", "water").startswith("0 of")
