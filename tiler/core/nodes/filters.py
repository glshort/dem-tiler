"""Filters: a mask in, a mask out (a layer in, a layer out, painted as the layer it came from). Each does one step that the layer nodes also do inside,
with the same code (polygons.py), so a filter gives what that step gives there. Sizes are on the print, as in the layers."""
import numpy as np
import shapely
from shapely.geometry import Polygon

from tiler.core.nodes.base import SAME, In, Node, Out
from tiler.core.polygons import _pieces, buffer_parts, close_parts, join_touching, read_area, shrink_parts, smooth_ring, subtract_parts, widen_narrow
from tiler.core.prep_tools import info, polys_only
from tiler.core.settings import Setting

FILE = "result.gpkg"
SHAPES = ("mask", "layer")


def _size(key, label, help_, lines, area=False, thin=False, zero="none"):
    return Setting(key, label, "size", help_, "mm\u00b2" if area else "mm", zero, "", 1e4, lines=lines, thin=thin)


def parts_of(paths, crs):
    """The polygons of mask files, joined: pieces that don't overlap."""
    return _pieces(read_area(paths, crs))


# ---------------------------------------------------------------- the steps, on lists of polygons that don't overlap; d, w in m, areas in m2
def grow(parts, d):
    return buffer_parts(parts, d, 5) if d else list(parts)            # as Surface Water widens


def shrink(parts, d):
    return _pieces(shapely.union_all(shrink_parts(parts, d))) if d and parts else list(parts)


def close_gaps(parts, d):
    return close_parts(parts, d)


def remove_narrow(parts, w):
    """What is left after shrinking by half of w and growing back: parts narrower than w go (as widen_narrow finds what is wide enough)."""
    return buffer_parts(shrink_parts(parts, w / 2, 5), w / 2, 5) if w and parts else list(parts)


def widen(parts, w):
    return widen_narrow(parts, w) if w and parts else list(parts)


def drop_small(parts, min_area):
    """(kept, dropped)."""
    return [p for p in parts if p.area >= min_area], [p for p in parts if p.area < min_area]


def fill_holes(parts, below):
    """(polygons, holes filled): holes smaller than `below` filled, as land mask, land cover and water do it."""
    out, filled = [], []
    for p in parts:
        keep = []
        for r in p.interiors:
            h = Polygon(r)
            if h.area < below:
                filled.append(h)
            else:
                keep.append(r)
        out.append(Polygon(p.exterior, keep))
    return out, filled


def smooth(parts, passes):
    """Chaikin corner cutting of every ring, made valid and joined where pieces now touch: as land cover's outlines."""
    if not passes or not parts:
        return list(parts)
    done = [Polygon(smooth_ring(p.exterior, passes), [smooth_ring(r, passes) for r in p.interiors]) for p in parts]
    valid = [q for g in shapely.make_valid(np.asarray(done, dtype=object)) for q in _pieces(g)]
    return list(shapely.get_parts(join_touching(valid))) if valid else []


# ---------------------------------------------------------------- the nodes
class Filter(Node):
    menu = "Filters"
    needs_frame = True
    passes_on = True
    inputs = (In("in", "mask", accepts=SHAPES),)
    outputs = (Out("result", SAME, FILE),)

    def step(self, ctx, parts, s):
        """The result of this filter on `parts`; s: its settings, sizes on the ground too."""
        raise NotImplementedError

    def run(self, ctx):
        s = self.sized(ctx)
        parts = parts_of([ctx.inputs["in"]], ctx.crs)
        if any(x.kind == "size" for x in self.settings):
            info(self.size_note(ctx))
        made = [p for p in self.step(ctx, parts, s) if not p.is_empty]
        ctx.write_polygons(FILE, made)
        info(f"  {len(parts):,} polygons, {sum(p.area for p in parts) / 1e6:,.2f} km2 -> {len(made):,} polygons, {sum(p.area for p in made) / 1e6:,.2f} km2")


class Grow(Filter):
    type, label = "grow", "Grow"
    about = "Outlines grown outward by a distance."
    settings = (_size("distance_mm", "Distance", "Outward, on each side", 0.5),)

    def step(self, ctx, parts, s):
        return grow(parts, s.distance_m)


class Shrink(Filter):
    type, label = "shrink", "Shrink"
    about = "Outlines moved inward by a distance; parts narrower than twice that go."
    settings = (_size("distance_mm", "Distance", "Inward, on each side", 0.5),)

    def step(self, ctx, parts, s):
        return shrink(parts, s.distance_m)


class CloseGaps(Filter):
    type, label = "close_gaps", "Close Gaps"
    about = "Gaps and inlets narrower than twice the distance filled: grown, then shrunk back."
    settings = (_size("gap_mm", "Close gaps", "Gaps ≤ 2× this", 0.38),)

    def step(self, ctx, parts, s):
        return close_gaps(parts, s.gap_m)


class RemoveNarrow(Filter):
    type, label = "remove_narrow", "Remove Narrow Parts"
    about = "Parts narrower than a width removed: shrunk by half of it, then grown back."
    settings = (_size("width_mm", "Min. width", "Narrower parts removed", 1.0, thin=True),)

    def step(self, ctx, parts, s):
        return remove_narrow(parts, s.width_m)


class WidenNarrow(Filter):
    type, label = "widen_narrow", "Widen Narrow Parts"
    about = "Parts narrower than a width widened to about that width; the rest keeps its outline."
    settings = (_size("width_mm", "Min. width", "Narrower parts widened to this", 1.0, thin=True),)

    def step(self, ctx, parts, s):
        return widen(parts, s.width_m)


class DropSmall(Filter):
    type, label = "drop_small", "Drop Small Pieces"
    about = "Pieces smaller than an area removed."
    settings = (_size("min_piece_mm2", "Min. piece", "Smaller pieces removed", 2.5, area=True, zero="keep all"),)

    def step(self, ctx, parts, s):
        kept, dropped = drop_small(parts, s.min_piece_km2 * 1e6)
        info(f"  dropped {len(dropped):,} pieces")
        return kept


class FillHoles(Filter):
    type, label = "fill_holes", "Fill Holes"
    about = "Holes smaller than an area filled."
    settings = (_size("fill_holes_mm2", "Fill holes below", "Smaller holes filled", 3.3, area=True),)

    def step(self, ctx, parts, s):
        out, filled = fill_holes(parts, s.fill_holes_km2 * 1e6)
        info(f"  filled {len(filled):,} holes")
        return out


class Smooth(Filter):
    type, label = "smooth", "Smooth"
    about = "Corners rounded by Chaikin corner cutting."
    settings = (Setting("passes", "Smoothing passes", "whole", "Each doubles the vertices", "", "none", 2, 5),)

    def step(self, ctx, parts, s):
        return smooth(parts, int(s.passes))


class Union(Filter):
    type, label = "union", "Union"
    about = "All inputs as one mask. Layers: painted as the first."
    inputs = (In("in", "mask", many=True, accepts=SHAPES),)

    def run(self, ctx):
        joined = parts_of(ctx.inputs["in"], ctx.crs) if ctx.inputs["in"] else []
        ctx.write_polygons(FILE, joined)
        info(f"  {len(ctx.inputs['in'])} inputs -> {len(joined):,} polygons, {sum(p.area for p in joined) / 1e6:,.2f} km2")


class Subtract(Filter):
    type, label = "subtract", "Subtract"
    about = "The input without what the others cover."
    inputs = (In("in", "mask", accepts=SHAPES), In("minus", "mask", many=True, required=False, accepts=SHAPES))

    def step(self, ctx, parts, s):
        return subtract_parts(parts, parts_of(ctx.inputs["minus"], ctx.crs)) if ctx.inputs.get("minus") else parts


class Intersect(Filter):
    type, label = "intersect", "Intersect"
    about = "Only what lies inside the others too, e.g. clipped to a land mask."
    inputs = (In("in", "mask", accepts=SHAPES), In("with", "mask", many=True, accepts=SHAPES))

    def step(self, ctx, parts, s):
        if not parts:
            return []
        return _pieces(polys_only(shapely.union_all(np.asarray(parts, dtype=object)).intersection(read_area(ctx.inputs["with"], ctx.crs))))
