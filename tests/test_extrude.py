"""Cutters are closed solids, also where islands meet corner to corner (coastlines traced from a raster, like Greenland's GIMP mask)."""
import shapely
from shapely.geometry import Polygon, box

from tiler.core.build_tiles import extrude_local_mm


def test_rings_that_touch_at_a_point_still_make_a_solid():
    # sea around two square islands that meet at one corner, cut into 0.5 mm pieces as the coast cut does
    sea = shapely.segmentize(box(0, 0, 10, 10).difference(box(2, 2, 5, 5)).difference(box(5, 5, 8, 8)), 0.5)
    assert sea.geom_type == "Polygon" and len(sea.interiors) in (1, 2)
    m = extrude_local_mm(sea, 3.0, 10.0)
    assert m.is_watertight
    assert abs(m.volume - sea.area * 3.0) < 1e-3
    assert abs(m.bounds[0][2] - 10.0) < 1e-9 and abs(m.bounds[1][2] - 13.0) < 1e-9
    longest = max(e.length for e in map(shapely.LineString, zip(m.vertices[m.faces[:, 0], :2], m.vertices[m.faces[:, 1], :2])))
    assert longest < 15                                                  # the 0.5 mm points are still there (not one long side)


def test_plain_polygons_are_extruded_as_before():
    p = Polygon([(0, 0), (4, 0), (4, 3), (0, 3)], [[(1, 1), (2, 1), (2, 2), (1, 2)]])
    m = extrude_local_mm(p, 2.0, 0.0)
    assert m.is_watertight and abs(m.volume - p.area * 2.0) < 1e-9
    assert len(m.vertices) == 16                                         # nothing added
