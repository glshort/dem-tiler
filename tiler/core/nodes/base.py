"""What every node type is made of. A new type is one class in this package, registered by having a `type`; the editor's Add menu is made from REGISTRY.

A node knows its own settings and inputs, never another node's name or files: it gets paths from its `ctx`, and hands its results back to it."""
import json
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

import geopandas as gpd
from rasterio.crs import CRS as RioCRS

from tiler.core import prep_tools
from tiler.core.common import cell_size_m, parse_crs, print_scale
from tiler.core.prep_tools import parts_gdf, read_union, write_layers

# what can go through a noodle (node_editor_spec.md, section 2)
TYPES = ("outline", "print", "frame", "mask", "heights", "dataset.heights", "dataset.cover", "dataset.water", "layer", "grid", "connectors", "holes", "sheet",
         "tiles", "paint", "info")
REGISTRY = {}                      # {type: class}


class In(NamedTuple):
    name: str
    type: str
    many: bool = False             # a list of nodes
    required: bool = True
    ordered: bool = False          # the order of a list matters (Paint)


class Out(NamedTuple):
    name: str
    type: str
    file: str                      # in the node's folder


class Node:
    type = ""                      # as in graph.toml
    label = ""
    menu = ""                      # where it is in the Add menu
    about = ""
    version = 1                    # raised when the same input gives another result, or a default changes
    inputs = ()
    outputs = ()
    others = ()                    # files next to the results that only have to exist
    settings = ()
    keep = True                    # on disk after the run; a node's own `keep` in graph.toml wins
    needs_frame = False            # gets the graph's one frame without a noodle
    editable = False               # its result is meant to be edited by hand: such a file is kept when the node is out of date
    passes_on = False              # muted: a filter hands on its first input; anything else is left out
    read_in_params = ()            # inputs of which only the part in params() counts, not the whole file

    @property
    def may_drop(self):
        """Whether `keep` means anything. Small files and the border always stay: every look at the nodes after it needs those."""
        return not self.editable and all(not o.file.endswith(".json") and o.type != "frame" for o in self.outputs)

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        if cls.__dict__.get("type"):
            REGISTRY[cls.type] = cls

    def problems(self, ctx):
        """[text] of what is wrong with its settings, before anything has run. Changes nothing."""
        return []

    def sources(self, ctx):
        """Raw files and folders it reads, which have to be there first (listed ones are downloaded); part of the signature."""
        return []

    def brings(self, ctx):
        """Files and folders its finished result names, to be downloaded with it (dataset nodes)."""
        return []

    def listing(self, ctx):
        """Entries in the form of a SOURCES.md for the sources it knows itself; read without anything having run."""
        return ""

    def params(self, ctx):
        """{name: value} of what else its result depends on, besides settings, inputs and frame."""
        return {}

    def run(self, ctx):
        raise NotImplementedError

    def preview(self, ctx):
        """What to draw: [(kind, path)]. Kind mask, outline or raster: the file itself; land, tiles or plate: the node's own land(), areas(),
        or the print's plate."""
        kinds = {"mask": "mask", "layer": "mask", "frame": "outline", "heights": "raster"}
        return [(kinds[o.type], ctx.folder / o.file) for o in self.outputs if o.type in kinds]


class Frame:
    """The map on the print: outermost border, projection, scale and mesh cell, from the results of the Border node and what goes into it. The
    scale follows from the border file as it is now, edited by hand or not."""

    def __init__(self, path, crs, page):
        self.path, self.page, self.crs = Path(path), page, parse_crs(crs)
        self.scale = print_scale(self.path, self.crs, page.size_mm, page.axis)
        self.cell_m = cell_size_m(self.scale, page.nozzle_mm, page.cell_nozzle_ratio)
        self._shape = None

    @property
    def shape(self):
        if self._shape is None:
            self._shape = read_union(str(self.path), self.crs)[0]
        return self._shape

    @property
    def mask_cell(self):
        """Cell a raster source is traced on: half the mesh cell, so its edge sits finer than the terrain's."""
        return self.cell_m / 2.0


class Ctx:
    """All a node sees while it is checked or run: its settings (`s`), the paths of its inputs, its own folder, and the frame.
    inputs: {input name: path, or a list of them}; frame: a function that gives the Frame."""

    def __init__(self, project, node_id, settings, inputs=None, frame=None, interim=None, graph=None):
        self.project, self.id, self.s = Path(project), node_id, SimpleNamespace(**settings)
        self.interim = Path(interim or self.project / "interim")
        self.folder = self.interim / node_id
        self.inputs, self._frame, self._made, self._crs, self.graph = inputs or {}, frame, None, None, graph
        self.record = prep_tools.Record(self.folder / "node.json")
        self.only = {}                                     # {folder of tiles: the files in it that are this node's}, set by sources() or brings()

    @property
    def frame(self):
        if self._made is None:
            self._made = self._frame()
        return self._made

    @property
    def crs(self):
        """The map's projection; the Border node, which has no frame yet, sets it from its outline."""
        if self._crs is None:
            self._crs = self.frame.crs
        return self._crs

    @crs.setter
    def crs(self, crs):
        self._crs = crs

    @property
    def base(self):
        """What prep_tools asks for to find, download and unpack sources."""
        return {"_PROJECT": self.project, "INTERIM_FOLDER": self.interim, "ONLY": self.only}

    @property
    def C(self):
        """The same with the map's projection, to read them."""
        crs = self.crs
        return self.base | {"CRS": crs, "RIO_CRS": RioCRS.from_wkt(crs.to_wkt())}

    def path(self, setting):
        """A path as written in a setting: relative to the project folder."""
        return str((self.project / setting).resolve())

    def json(self, name):
        """What the file of an input holds."""
        return json.loads(Path(self.inputs[name]).read_text(encoding="utf-8"))

    # ---- results
    def out(self, file):
        return self.folder / file

    def put(self, tmp, out):
        self.record.put(tmp, out)

    def write_json(self, file, value):
        out = self.out(file)
        tmp = out.with_name(out.name + ".part")
        tmp.write_text(json.dumps(value, indent=1, sort_keys=True), encoding="utf-8")
        self.put(tmp, out)

    def write_polygons(self, file, geoms):
        out = self.out(file)
        write_layers(out, {out.stem: parts_gdf(geoms, self.crs)}, self.crs, put=self.put)

    def write_debug(self, file, layers):
        write_layers(self.out(file), layers, self.crs)


def polygons_of(path, crs):
    return [g for g in gpd.read_file(path).to_crs(crs).geometry.values if g is not None]
