"""Sizes of the painted layers on the print: where they come from, and what they do to narrow water, narrow land and specks."""
import geopandas as gpd
import pytest
import shapely
from shapely.geometry import Point, box

from synthetic import CENTRE, make_project
from test_pipeline import run
from tiler.core import print_sizes
from tiler.core.prep_inputs import close_parts, load_config, widen_narrow


def sizes_on_the_print(prep, **values):
    """Take the sizes on the ground out of a prep.toml; values: sizes to set instead."""
    ground = tuple(s.ground for sizes in print_sizes.SIZES.values() for s in sizes)
    lines = [ln for ln in prep.read_text(encoding="utf-8").splitlines() if ln.split(" = ")[0] not in ground]
    for k, v in values.items():
        lines.insert(lines.index(f"[{k.split('_')[0].lower()}]") + 1, f"{k} = {v}")
    prep.write_text("\n".join(lines) + "\n", encoding="utf-8")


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
    """1 : 400,000 to 500,000, 0.4 mm nozzle: thin channels get the thinnest line's width, the thin land between them goes, specks are dropped."""
    _, prep = make_project(tmp_path, variant="veg")
    cx, cy = CENTRE
    lines = [box(cx - 8_000, cy + y, cx - 1_000, cy + y + 40) for y in (0, 225, 3_000)]        # two channels 185 m apart (too far for WATER_CLOSE_GAPS_MM), one far off
    gpd.GeoDataFrame({"kind": ["River"] * 3}, geometry=lines, crs=gpd.read_file(tmp_path / "lakes.gpkg").crs).to_file(tmp_path / "lakes.gpkg")
    sizes_on_the_print(prep, WATER_MIN_SOURCE_MM2=0, WATER_MIN_AREA_MM2=0, WATER_GROW_MM=0.0)
    C = load_config(prep)
    line = 0.25 * C["SCALE"] / 1000
    assert C["WATER_MIN_WIDTH_M"] == pytest.approx(line, rel=1e-3)
    out = run("tiler.core.prep_inputs", prep)
    assert "on the print: WATER_MIN_SOURCE_KM2" in out
    water, forest, ice = (gpd.read_file(tmp_path / "interim" / f"{n}_mask.gpkg") for n in ("water", "forest", "ice"))
    strip = water.union_all().intersection(box(cx - 4_000, cy - 2_000, cx - 3_999, cy + 5_000))
    parts = sorted(shapely.get_parts(strip), key=lambda p: p.bounds[1])
    assert len(parts) == 2 and 0.99 * line <= parts[1].area <= 1.3 * line                     # the two close ones are one now
    assert parts[0].area > 225 + 40 + 0.5 * line
    min_piece = 2 * 0.25 ** 2 * (C["SCALE"] / 1000) ** 2
    assert len(forest) and forest.area.min() >= min_piece and len(ice) and ice.area.min() >= 0.99 * min_piece
    assert "Surface water: up to date" in run("tiler.core.prep_inputs", prep, "--only", "water")
