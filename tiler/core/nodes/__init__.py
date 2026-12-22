"""Node types of the graph (graph.py), one module each. Importing this package fills base.REGISTRY."""
from tiler.core.nodes import region, border, frame, land, unmapped, file, heights, cover, water, dem, ice, grid, joints, print_, paint, tiles, outputs, about_map, filters  # noqa: F401
from tiler.core.nodes.base import REGISTRY, Ctx, Frame, In, Node, Out  # noqa: F401
