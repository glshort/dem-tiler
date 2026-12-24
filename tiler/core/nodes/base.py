"""What every node type is made of. A new type is one class in this package, registered by having a `type`; the editor's Add menu is made from REGISTRY.

A node knows its own settings and inputs, never another node's name or files: it gets paths from its `ctx`, and hands its results back to it."""
import json
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

import geopandas as gpd
import shapely
from rasterio.crs import CRS as RioCRS
from tomlkit.items import Whitespace

from tiler.core import prep_tools, print_sizes
from tiler.core.common import cell_size_m, parse_crs, print_scale
from tiler.core.prep_tools import parts_gdf, polys_only, read_union, write_layers

# what can go through a noodle (node_editor_spec.md, section 2)
TYPES = ("outline", "print", "frame", "mask", "heights", "dataset.heights", "dataset.cover", "dataset.water", "dataset.glaciers", "layer", "grid", "connectors", "holes", "sheet",
         "tiles", "files", "paint", "info")
MENUS = ("Map", "Data Sources", "Layers", "Filters", "Terrain", "Tiles", "Outputs")      # the groups of the Add menu, in order
REGISTRY = {}                      # {type: class}
SAME = "same"                      # an output's type: that of what comes into the node's first input (filters: mask in, mask out; layer in, layer out)


class In(NamedTuple):
    name: str
    type: str
    many: bool = False             # a list of nodes
    required: bool = True
    ordered: bool = False          # the order of a list matters (Paint)
    accepts: tuple = ()            # other types it takes besides `type`

    def takes(self, kind):
        return kind == self.type or kind in self.accepts


class Out(NamedTuple):
    name: str
    type: str
    file: str                      # in the node's folder


class Node:
    type = ""                      # as in graph.toml
    label = ""
    menu = ""                      # where it is in the Add menu: one of MENUS
    about = ""
    version = 1                    # raised when the same input gives another result, or a default changes
    inputs = ()
    was = {}                       # {input: its old name}: graph files with the old name still read, and signatures keep it (nothing goes out of date)
    outputs = ()
    others = ()                    # files next to the results that only have to exist
    settings = ()
    keep = True                    # on disk after the run; a node's own `keep` in graph.toml wins
    needs_frame = False            # gets the graph's one frame without a noodle
    editable = False               # its result is meant to be edited by hand: such a file is kept when the node is out of date
    passes_on = False              # muted: a filter hands on its first input; anything else is left out
    read_in_params = ()            # inputs of which only the part in params() counts, not the whole file
    hands_on = False               # its result only names the files of its inputs: the nodes after it read those, too
    whole_graph = False            # about the map as a whole: runs after all that goes into its tiles, without noodles
    purpose = ""                   # what its sources are used for, for the citations
    pages = False                  # its result is a text to read, not a map
    for_others = ()                # settings only the nodes after it read (a layer's filament): they don't put its own result out of date
    in_params = ()                 # those of them that params() reads as well: they do
    builds_tiles = False           # has a list of tiles to pick from (Build Tiles, the outputs): --tiles, the tile page
    sizes_print = False            # makes the frame and sets the print size itself (Frame Picker): Print Settings' own then counts for nothing
    suits = {}                     # {node type: {setting: value}}: what goes well with it, set in nodes left at their default when it is swapped in (Graph.swap)
    gone = ()                      # settings it no longer has: dropped when a graph is read
    notes = ()                     # keys the program keeps with its settings in graph.toml, which are none themselves

    @classmethod
    def upgrade(cls, node):
        """A node as an older graph file has it (tomlkit table) brought up to date, in place: settings in `gone` dropped."""
        for key in cls.gone:
            node.pop(key, None)

    @classmethod
    def upgrade_links(cls, node, nodes):
        """The same for settings that moved to other nodes: called after upgrade() of all. nodes: {id: node}, as in the file."""

    def prefill(self, graph, node_id, connected=None):
        """{setting: value} written into a new node (Graph.add, Graph.swap), or into one whose input `connected` was just connected."""
        return {}

    def before_set(self, graph, node_id, key, value):
        """Called before a setting is changed (Graph.set): to keep its notes right."""

    @property
    def may_drop(self):
        """Whether `keep` means anything. Small files and the border always stay: every look at the nodes after it needs those."""
        return not self.editable and all(not o.file.endswith(".json") and o.type != "frame" for o in self.outputs)

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        if cls.__dict__.get("type"):
            REGISTRY[cls.type] = cls

    def set_up(self, raw):
        """This node with what depends on its settings (`raw`: as in the file) filled in, e.g. a File node's output; returns itself."""
        return self

    @classmethod
    def start_with(cls, wanted):
        """{setting: value} for a new node that has to give `wanted` (a type)."""
        return {}

    def ground(self, ctx):
        """{name: m or km2} of its sizes on the print, on the ground: close_gaps_mm -> close_gaps_m. One that isn't set comes from the nozzle."""
        frame = ctx.frame
        return {print_sizes.ground_name(s.key): print_sizes.on_the_ground(s, getattr(ctx.s, s.key), frame.page.nozzle_mm, frame.scale)
                for s in self.settings if s.kind == "size"}

    def sized(self, ctx):
        """Its settings, with the sizes on the ground, too."""
        return SimpleNamespace(**vars(ctx.s), **self.ground(ctx))

    def size_note(self, ctx):
        """What its sizes are on the print and on the ground, for the log."""
        out, frame = [], ctx.frame
        for (name, value), s in zip(self.ground(ctx).items(), (s for s in self.settings if s.kind == "size")):
            if not value:
                continue
            mm = getattr(ctx.s, s.key)
            mm = mm if print_sizes.is_set(mm) else print_sizes.nozzle_size(s, frame.page.nozzle_mm)
            out.append(f"{s.label} {mm:.2g} {'mm2 = ' if name.endswith('_km2') else 'mm = '}{value:g} {'km2' if name.endswith('_km2') else 'm'}")
        return "  sizes: " + ", ".join(out)

    def problems(self, ctx):
        """[text] of what is wrong with its settings, before anything has run. Changes nothing."""
        return []

    def sources(self, ctx):
        """Raw files and folders it reads, which have to be there first (listed ones are downloaded); part of the signature."""
        return []

    def brings(self, ctx):
        """Files and folders its finished result names, to be downloaded with it (dataset nodes)."""
        return []

    def uses(self, ctx):
        """[(what for, a data node's plan or None, files)] of the sources behind its result, to be cited; read once the nodes before it have run."""
        if not self.purpose:
            return []
        plans = [ctx.inputs[i.name] for i in self.inputs if i.type.startswith("dataset.") and i.name in ctx.inputs]
        if not plans:
            return [(self.purpose, None, self.sources(ctx))]
        return [(self.purpose, p, [ctx.path(f) for f in prep_tools.as_list(json.loads(Path(p).read_text(encoding="utf-8")).get("files") or [])]) for p in plans]

    def listing(self, ctx):
        """Entries in the form of a SOURCES.md for the sources it knows itself; read without anything having run."""
        return ""

    def params(self, ctx):
        """{name: value} of what else its result depends on, besides settings, inputs and frame."""
        return {}

    def page(self, ctx, page):
        """Of the node that makes the frame: put its own print size (size_mm, axis), rim (rim_mm) and raise_mm into the page of Print Settings."""

    def has_sea(self, ctx, masks):
        """Of the node that makes the frame: is there sea on the map? masks: the files with its land."""
        return True

    def run(self, ctx):
        """Make the results. Returns what went wrong if they count all the same (some tiles failed, the others are fine); nothing otherwise."""
        raise NotImplementedError

    def left_to_do(self, ctx):
        """What a finished run left out, in words, though nothing has changed since: "3 of 12 tiles built"; "" = nothing."""
        return ""

    def preview(self, ctx):
        """What to draw: [(kind, path)]. Kind mask, outline, lines, connectors, holes or raster: the file itself; grid: tiles that fit the plate or
        don't, as its fits() says; land, tiles or plate: the node's own land(), areas(), or the print's plate."""
        kinds = {"mask": "mask", "layer": "mask", SAME: "mask", "frame": "outline", "heights": "raster", "grid": "grid", "connectors": "connectors", "holes": "holes",
                 "sheet": "outline"}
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
    def rim_m(self):
        """Width of the flat rim inside the border (a backer), on the ground; 0 = none."""
        return getattr(self.page, "rim_mm", 0.0) * self.scale / 1000.0

    @property
    def terrain(self):
        """Where there can be land: the border's shape, or what a rim leaves of it."""
        if not self.rim_m:
            return self.shape
        x0, y0, x1, y1 = self.shape.bounds
        return shapely.box(x0 + self.rim_m, y0 + self.rim_m, x1 - self.rim_m, y1 - self.rim_m)

    def cut(self, polygons):
        """Polygons cut to the terrain, if there is a rim; else as they are."""
        if not self.rim_m:
            return polygons
        cut = (shapely.intersection(g, self.terrain) for g in polygons)
        return [p for g in cut for p in shapely.get_parts(polys_only(g)) if not p.is_empty]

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
        self.wish = {}                                     # what this one run is about: {"tiles": names or None, "workers": tiles side by side, "again": also those up to date}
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

    def of(self, name, key, default=None):
        """A setting of the node an input comes from, so it is set there and nowhere else, e.g. the clearance of the connectors; default: without
        such a node."""
        source = self.graph.source_of(self.id, name) if self.graph else None
        return self.graph.settings(source).get(key, default) if source else default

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
        self.write_table(file, parts_gdf(geoms, self.crs))

    def write_table(self, file, gdf):
        """One layer, called like the file."""
        out = self.out(file)
        write_layers(out, {out.stem: gdf}, gdf.crs, put=self.put)

    def write_debug(self, file, layers):
        write_layers(self.out(file), layers, self.crs)


def insert_key(table, key, value):
    """A new key of a node's table, after the last one, before the empty lines that end it."""
    body, spare = table.value.body, []
    while body and isinstance(body[-1][1], Whitespace):
        spare.insert(0, body.pop())
    table.add(key, value)
    body += spare


def polygons_of(path, crs):
    return [g for g in gpd.read_file(path).to_crs(crs).geometry.values if g is not None]
