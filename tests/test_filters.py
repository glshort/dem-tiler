"""Filter nodes: each against the step it shares with a layer node, or against shapely itself; on layers, Paint still sees the layer they came from."""
import json

import geopandas as gpd
import pytest
import shapely
from shapely.geometry import Polygon

from synthetic import make_project, run
from test_graph_layers import add, with_layers
from tiler.core.graph import Graph, GraphError
from tiler.core.nodes.base import REGISTRY
from tiler.core.polygons import smooth_ring
from tiler.core.runner import status

ZERO = {k: 0.0 for k in ("min_source_mm2", "close_gaps_mm", "min_area_mm2", "fill_holes_mm2", "grow_mm", "min_width_mm", "min_land_mm")}


def shape(path):
    return shapely.union_all(gpd.read_file(path).geometry.values)


def alike(a, b, tol=1.0):
    """The same area, to `tol` m2 of difference (a union can start its rings elsewhere)."""
    assert not a.is_empty, "nothing was compared"
    assert a.symmetric_difference(b).area <= tol, f"{a.symmetric_difference(b).area:.3f} m2 apart"


def test_filters_like_surface_water(tmp_path):
    """Surface Water with one size set equals Surface Water with none, then the filter of that step."""
    make_project(tmp_path, variant="veg")
    g = with_layers(tmp_path)
    add(g, "water_data", "lakes", {"extents": "land"}, files="lakes.gpkg", where="kind IN ('Lake', 'River')")
    add(g, "surface_water", "w0", {"data": "lakes", "extents": "land"}, **ZERO)
    pairs = {"close_gaps_mm": ("close_gaps", "gap_mm", 0.3), "grow_mm": ("grow", "distance_mm", 0.2), "fill_holes_mm2": ("fill_holes", "fill_holes_mm2", 4.0),
             "min_area_mm2": ("drop_small", "min_piece_mm2", 4.0), "min_width_mm": ("widen_narrow", "width_mm", 0.5)}
    for key, (kind, own, value) in pairs.items():
        add(g, "surface_water", f"w_{kind}", {"data": "lakes", "extents": "land"}, **{**ZERO, key: value})
        add(g, kind, f"f_{kind}", {"in": "w0"}, **{own: value})
    g.save()
    out = run("tiler.core.graph", tmp_path)
    assert "16 of 16 nodes run" in out, out
    interim = tmp_path / "interim"
    for kind, *_ in pairs.values():
        alike(shape(interim / f"w_{kind}" / "surface_water.gpkg"), shape(interim / f"f_{kind}" / "result.gpkg"))
    assert shape(interim / "f_drop_small" / "result.gpkg").area < shape(interim / "w0" / "surface_water.gpkg").area      # it did something
    assert "0 of 16 nodes run" in run("tiler.core.graph", tmp_path)


def test_filters_like_shapely(tmp_path):
    make_project(tmp_path, variant="veg")
    g = with_layers(tmp_path)
    add(g, "water_data", "lakes", {"extents": "land"}, files="lakes.gpkg", where="kind IN ('Lake', 'River')")
    add(g, "surface_water", "w", {"data": "lakes", "extents": "land"}, **ZERO)
    add(g, "shrink", "shrunk", {"in": "w"}, distance_mm=0.1)
    add(g, "remove_narrow", "wide", {"in": "w"}, width_mm=0.3)
    add(g, "smooth", "smooth", {"in": "w"}, passes=3)
    add(g, "union", "both", {"in": ["w", "shrunk"]})
    add(g, "subtract", "rim", {"in": "w", "minus": ["shrunk"]})
    add(g, "intersect", "west", {"in": "land", "with": ["w"]})
    g.save()
    run("tiler.core.graph", tmp_path)
    i = tmp_path / "interim"
    w, land, shrunk = shape(i / "w" / "surface_water.gpkg"), shape(i / "land" / "land_mask.gpkg"), shape(i / "shrunk" / "result.gpkg")
    m = Graph.load(tmp_path).frame().scale / 1000                       # m on the ground per mm on the print
    alike(shrunk, w.buffer(-0.1 * m, quad_segs=4), tol=10)          # rounded corners of holes, cut in blocks
    alike(shape(i / "wide" / "result.gpkg"), w.buffer(-0.15 * m, quad_segs=5).buffer(0.15 * m, quad_segs=5), tol=50)
    alike(shape(i / "both" / "result.gpkg"), w)
    alike(shape(i / "rim" / "result.gpkg"), w.difference(shrunk))
    alike(shape(i / "west" / "result.gpkg"), land.intersection(w))
    smooth = shape(i / "smooth" / "result.gpkg")
    rounded = [Polygon(smooth_ring(p.exterior, 3), [smooth_ring(r, 3) for r in p.interiors]) for p in shapely.get_parts(w)]
    alike(smooth, shapely.union_all(rounded))


def test_filters_on_a_layer(tmp_path):
    """Forest -> Close Gaps -> Paint: painted as Forest. A filter on a mask gives a mask; one with nothing in it yet may go either way."""
    make_project(tmp_path, variant="veg")
    g = with_layers(tmp_path)
    add(g, "cover_data", "cover", {"extents": "land"}, files=["land_cover.tif"])
    add(g, "forest", "trees", {"data": "cover", "extents": "land"}, classes=[1], filament=4)
    add(g, "close_gaps", "closed", {"in": "trees"}, gap_mm=0.5)
    add(g, "paint", "paint", {"layers": ["closed"]})
    assert g.out("closed").type == "layer" and g.layer("closed").filament == 4 and g.layer("closed").name == "Forest"
    g.add("smooth", "loose")
    assert g.out("loose").type == "same" and not g.refusal("loose", "paint", "layers")
    g.connect("land", "loose", "in")
    assert g.out("loose").type == "mask" and "mask, layer is needed" in g.refusal("loose", "paint", "layers")
    with pytest.raises(GraphError):
        g.connect("loose", "paint", "layers")
    g.remove("loose")
    g.save()
    run("tiler.core.graph", tmp_path)
    found = json.loads((tmp_path / "interim" / "paint" / "paint.json").read_text(encoding="utf-8"))["layers"]
    assert [(la["node"], la["name"], la["filament"], la["cut"]) for la in found] == [("closed", "Forest", 4, 2)]
    assert found[0]["file"] == "interim/closed/result.gpkg"

    # a colour of the layer is still its own business, past the filter: only Paint runs again
    g = Graph.load(tmp_path)
    g.set("trees", "filament", 6)
    state = {s["node"]: s["state"] for s in status(g)}
    assert state["closed"] == "current" and state["paint"] == "outdated"

    # muted, a filter hands on what it gets
    g.set("closed", "muted", True)
    assert g.feeding("paint", "layers") == ["trees"] and not g.problems("paint")


def test_filters_in_the_menu():
    menu = {cls.label for cls in REGISTRY.values() if cls.menu == "Filters"}
    assert menu == {"Grow", "Shrink", "Close Gaps", "Remove Narrow Parts", "Widen Narrow Parts", "Drop Small Pieces", "Fill Holes", "Smooth", "Union", "Subtract", "Intersect"}
    assert all(cls.passes_on and cls.needs_frame for cls in REGISTRY.values() if cls.menu == "Filters")
