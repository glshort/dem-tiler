"""Region templates as graphs: the whole chain from Print Region to Build Tiles and Citations & Info, wired and laid out in columns, left to right
in the order things are made. The recipes (tiler/ui/us_states.py, greenland.py, svalbard.py, countries.py, custom_region.py) say what goes in;
this module puts it together. No Qt in here."""
import os
from pathlib import Path

from tiler.core.fetch import LIST
from tiler.core.graph import FILE, Graph, GraphError
from tiler.core.sources import ROOT, home_of, shared_folder

COLUMN, ROW = 264, 144                 # canvas units, on its grid of dots (24): one box width and a gap; a box with up to three sockets and a gap
LAYERS = ("cropland", "all_vegetation", "forest")   # land cover layers, in paint order: first = bottom


def chain(folder, size_mm, region, *, border=None, unmapped=None, cover=(), glaciers=None, water_data=None, water=None, info=None):
    """A new graph (not saved) for a map of `region`, from its land to its tiles.

    region: settings of Print Region. border: of Outer Border (only those that differ from its defaults). unmapped: None = no Unmapped Land Mask,
    else its settings ({} = the land around the region). cover: land cover layers to have (types in LAYERS), from one Land Cover Data node.
    glaciers: None, or settings of Glaciers. water_data: None = no surface water, else settings of Surface Water Data. water: of Surface Water.
    info: of Citations & Info.

    Heights and the unmapped land's colour cover the unmapped land; the layers stay on the mapped land (as "Draw on unmapped land" off)."""
    g = Graph(folder)
    at = lambda col, row: (col * COLUMN, round(row * ROW / 24) * 24)

    def node(kind, node_id, place, values=None, **links):
        g.add(kind, node_id, at=at(*place))
        for name, sources in links.items():                 # inputs first in the file, then the settings
            for source in sources if isinstance(sources, list) else [sources]:
                g.connect(source, node_id, name)
        for key, value in (values or {}).items():
            g.set(node_id, key, value)
        return node_id

    node("region", "region", (0, 0), region)
    node("print", "print", (0, 1), {"size_mm": float(size_mm)})
    node("border", "border", (1, 0), border, outline="region", print="print")
    node("land_mask", "land", (1, 1.25), outline="region")
    extents = ["land"]
    if unmapped is not None:
        node("unmapped_land", "unmapped", (1, 2.5), unmapped, mapped_land="land")
        extents.append("unmapped")
    node("heights_data", "heights", (2, 0), extents=extents)
    node("dem", "dem", (3, 0), data="heights", extents=extents)

    layers, row = [], 1.25
    cover = [k for k in LAYERS if k in cover]
    if cover:
        node("cover_data", "cover", (2, row), extents="land")
    for kind in cover:
        layers.append(node(kind, {"cropland": "crops", "all_vegetation": "veg", "forest": "forest"}[kind], (3, row), data="cover", extents="land"))
        row += 1
    if water_data is not None:
        node("water_data", "water_data", (2, row), water_data, extents="land")
        layers.append(node("surface_water", "water", (3, row), water, data="water_data", extents="land"))
        row += 1
    elif water:
        raise GraphError("Surface Water without Surface Water Data")
    if glaciers is not None:
        layers.append(node("glaciers", "ice", (3, row), glaciers, extents="land"))
        row += 1

    node("tile_grid", "grid", (4, 0))
    node("paint", "paint", (4, max(1.25, (1.25 + row - 1) / 2)), layers=layers, **({"unmapped": "unmapped"} if unmapped is not None else {}))
    node("build_tiles", "tiles", (5, 0), heights="dem", mapped_land="land", paint="paint", grid="grid")
    node("info", "info", (5, 2), info)
    return g


def empty(folder, size_mm=300.0):
    """An empty project: the chain without layers, for land of your own (Print Region's source, not set yet)."""
    return chain(folder, size_mm, {})


def source(folder, path):
    """A file below the shared sources folder as a setting of a project in `folder`: relative where both lie in one storage folder."""
    return as_setting(Path(folder).resolve(), shared_folder(folder) / path)


def as_setting(folder, path):
    """A file as it is written in the settings: relative to the project folder if it is inside it, or if both are in the repository or in the same
    DEM-Tiler folder (then a copy of that works anywhere), always with / ."""
    path = Path(path).resolve()
    if any(both and path.is_relative_to(both) and folder.is_relative_to(both) for both in (ROOT, home_of(folder))):
        return Path(os.path.relpath(path, folder)).as_posix()
    return (path.relative_to(folder) if path.is_relative_to(folder) else path).as_posix()


def save_new(graph, sources=None):
    """Writes a new project: its folder (which must not hold a project yet), graph.toml and, if given, the text of its SOURCES.md."""
    folder = Path(graph.folder)
    if (folder / FILE).exists():
        raise GraphError(f"{folder} holds a project already")
    folder.mkdir(parents=True, exist_ok=True)
    graph.save()
    if sources is not None:
        try:
            (folder / LIST).write_text(sources, encoding="utf-8", newline="\n")
        except OSError as e:
            raise GraphError(f"The list of sources can't be written: {e}")
    return folder
