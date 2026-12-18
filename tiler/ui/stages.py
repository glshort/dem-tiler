"""The prep stages as the Prep tab shows them: what each one does, its files and its settings. No Qt in here.

Only names and texts: what the settings do is in tiler/core/prep_inputs.py, starting values are in configs/prep_*.toml."""
from typing import NamedTuple

from tiler.core import cover_catalog
from tiler.core.print_sizes import SIZES, is_set


class Setting(NamedTuple):
    key: str
    label: str
    kind: str                      # vector, vectors (one or a list), raster, rasters (a list), mask / masks (vectors or rasters), edits, text, layers, number, whole, classes or one of CHOICES or RADIOS
    help: str = ""
    unit: str = ""
    zero: str = ""                 # what 0 means, shown instead of it
    default: float = 0.0           # what the stage uses when the setting is not in the file
    maximum: float = 1e6
    section: str = ""              # of project.toml, for a setting the tiler reads itself; empty = in prep.toml


class Stage(NamedTuple):
    name: str                      # as on the command line, and its section in prep.toml
    label: str
    about: str
    result: str                    # files in INTERIM_FOLDER
    changes: str                   # empty = none
    settings: tuple
    after: tuple = ("outer_border", "land_mask")   # stages whose results it reads
    optional: bool = True
    own: str = ""                  # setting in project.toml for a file of your own, used when the stage is not
    own_needed: bool = True        # the tiler can't do without
    meant_to_be_edited: bool = False   # a hand-edited result is kept when the stage is out of date


CHOICES = {"resampling": ("average", "bilinear", "cubic", "cubic_spline", "lanczos", "nearest", "med", "mode", "min", "max"),
           "dem_kind": ("automatic", "bare ground", "surface"), "cover_provider": cover_catalog.PROVIDERS, "cover_year": (cover_catalog.LATEST, *map(str, cover_catalog.ALL_YEARS))}
RADIOS = {"grid_lines": (("latlon", "Latitude / longitude"), ("rectangular", "Rectangular"))}     # (value in the file, text); the first when not set


def _layer(prefix):
    return Setting(f"{prefix}_SOURCE_LAYER", "Layer", "layers",
                   "Name of the layer, for a file with several; more than one: separate them with commas; empty = the first one")


def _where(prefix, example=""):
    return Setting(f"{prefix}_WHERE", "Filter", "text", example or "SQL filter on the attributes, e.g. kind IN ('Lake', 'River'); empty = everything")


def _values(prefix, what, example):
    return (Setting(f"{prefix}_SOURCE_VALUES", "Raster values", "classes", f"Only for a raster: the cell values that are {what}, separated by commas, "
                    f"{example}. A cell of the map counts when at least half of it has one. Traced on cells half the DEM's"),
            Setting(f"{prefix}_SOURCE_CELLS", "Cell sizes", "classes", "Only for a raster that comes in several cell sizes, with {cell} in its path "
                    "(e.g. .../{cell}m/): the sizes there are, in m. The coarsest that is fine enough for the print is used, and only it is downloaded"))


def _edits(prefix, more=""):
    return Setting(f"{prefix}_EDITS", "Hand edits", "edits",
                   "Your own changes, applied on every run: polygons in the add and remove layers of this file. " + more)


_SIZE = {s.ground: s for sizes in SIZES.values() for s in sizes}


def _size(ground, label, help_, zero="none", default=0.0):
    """The two settings of a size, on the ground and on the print (see tiler/core/print_sizes.py); `shown` picks one."""
    area = ground.endswith("_KM2")
    more = "" if ground.endswith("_RES_M") else f" 0 = {zero}."
    return (Setting(ground, label, "number", help_, "km²" if area else "m", zero, default),
            Setting(_SIZE[ground].print, label, "number", f"{help_}. On the print.{more}", "mm²" if area else "mm", maximum=1e4))


def shown(stage, project):
    """The settings to show for a project: each size on the print, unless its prep.toml has it on the ground."""
    hide = {s.print if is_set(project.get(s.ground, which="prep")) else s.ground for s in SIZES.get(stage.name, ())}
    return tuple(s for s in stage.settings if s.key not in hide)


def _cover(prefix):
    return (Setting(f"{prefix}_SOURCE", "Land cover", "raster", "Raster with a class number in every cell, or a folder of its tiles; empty = what the stage "
                    "Collect land cover found"),
            Setting(f"{prefix}_CLASSES", "Classes", "classes", "Numbers of the classes that count, separated by commas; empty = those of Collect land cover"),
            *_size(f"{prefix}_RES_M", "Cell size", "The land cover is averaged to cells of this size", "", 250),
            Setting(f"{prefix}_MIN_COVER", "Share of a cell", "number", "A cell counts when at least this share of it is covered (0.5 = half)",
                    default=0.5, maximum=1),
            *_size(f"{prefix}_MIN_PATCH_KM2", "Smallest patch", "Smaller patches, and smaller gaps in them, are dropped", "keep all"),
            *_size(f"{prefix}_CLOSE_GAPS_M", "Close gaps", "Gaps up to twice this wide are closed"),
            *_size(f"{prefix}_GROW_M", "Grow", "Then the outlines are grown by this much"),
            *_size(f"{prefix}_FILL_HOLES_KM2", "Fill holes below", "Smaller holes are filled"),
            *_size(f"{prefix}_MIN_PIECE_KM2", "Smallest piece", "At the end, smaller pieces are dropped: too small to print", "keep all"),
            Setting(f"{prefix}_SMOOTH_PASSES", "Smoothing passes", "whole", "Each pass rounds the corners and doubles the points", "", "none", maximum=5),
            _edits(prefix, "Nothing is added outside the land mask."))


STAGES = (
    Stage("print", "Print and printer", "What the map is printed on and how big: the projection, the size of the print, the printer, its nozzle, and the "
          "slicer template whose printer, filament and print settings go into every tile file. Nearly everything after depends on these; a new "
          "print size counts in the list at once, even before it is saved.",
          "print.json", "",
          (Setting("CRS", "Projection", "crs", "A projected coordinate system in metres that suits the area: an EPSG number or a PROJ string", section="print"),
           Setting("PRINT_SIZE_MM", "Print size", "number", "Of the whole map (the outermost border's bounding box)", "mm", "not set", section="print"),
           Setting("PRINT_SIZE_AXIS", "Along the", "axis", "The longer side, the width (east-west) or the height (north-south)", section="print"),
           Setting("SLICER", "Slicer", "slicer", "Bambu Studio (pick the printer) or PrusaSlicer (type in the bed's size)", section="plate_fitting"),
           Setting("TARGET_PRINTER", "Target printer", "printer", "Sets the size of the plate the tiles have to fit", section="plate_fitting"),
           Setting("NOZZLE_MM", "Nozzle", "number", "The detail is sized for it", "mm", section="print"),
           Setting("BAMBU_TEMPLATE_3MF", "Slicer template", "template", "A project saved in Bambu Studio; empty = the one that comes with this app for the "
                   "target printer", section="plate_fitting")),
          after=(), optional=False),
    Stage("outer_border", "Outermost border", "The outline of the whole map: a smooth line around the land polygons of the land mask's source file (not the land "
          "mask itself), which bridges bays and follows straight land borders exactly. You can change the result by hand. Sizes are on the print. "
          "The print is scaled so that this outline has the size set in Print and printer: a bigger or smaller border changes the scale of everything.",
          "outer_border.gpkg", "outer_border_debug.gpkg",
          (Setting("BORDER_MARGIN_MM", "Distance from the coast", "number",
                   "None: the land's own outline is the border (a state, a country without a coast); of the settings below only those that start with Outline count then",
                   "mm", "none, the land's outline"),
           Setting("BORDER_JOIN_ISLANDS_MM", "Outline: join islands", "number", "Only without a distance from the coast: water up to twice this wide between "
                   "islands, or in a bay, becomes part of the map. Neighbouring land in the same file never does", "mm", "none"),
           Setting("BORDER_MIN_PART_MM2", "Outline: smallest piece", "number", "Only without a distance from the coast: smaller separate pieces are left out",
                   "mm²", "keep all"),
           Setting("BORDER_SEA_MM", "Outline: strip of sea", "number", "Only without a distance from the coast: sea this wide along the coasts. It stops at "
                   "neighbouring land, and half way to it across a strait", "mm", "none"),
           Setting("BORDER_NEIGHBOURS", "Outline: neighbours", "vector", "Land polygons of the neighbouring countries, so the strip of sea stays off them. The "
                   "rest of the land polygons' own file counts anyway. Optional"),
           _where("BORDER_NEIGHBOURS", "SQL filter that leaves out the map's own country, e.g. ADM0_A3 <> 'USA'; empty = everything"),
           Setting("BORDER_CLOSE_GAPS_MM", "Bridge bays", "number", "Bays and straits up to twice this wide are bridged", "mm", "none"),
           Setting("BORDER_SMOOTH_MM", "Even out bends below", "number", "Smaller bends in the line disappear", "mm", "none"),
           Setting("BORDER_SMOOTH_PASSES", "Smoothing passes", "whole", "Each pass rounds the corners and doubles the points", "", "none", maximum=6),
           Setting("BORDER_STRAIGHT_MIN_MM", "Follow straight borders from", "number",
                   "Where the land ends in a straight line at least this long, the border runs exactly parallel to it, with sharp corners", "mm", "never"),
           Setting("BORDER_MIN_PART_PERCENT", "Leave out parts below", "number", "Far-off islands with less than this share of the land are left out",
                   "% of the land", "keep all", maximum=100),
           _edits("BORDER")), after=("print",), own="BORDER_PATH", meant_to_be_edited=True),
    Stage("land_mask", "Land mask", "What is land and what is sea: the land polygons, clipped to the outermost border.",
          "land_mask.gpkg", "land_mask_debug.gpkg",
          (Setting("LAND_SOURCE", "Land", "mask", "Polygons: a coastline file, or the area itself for a map without a coast. Or a raster (a file, or a "
                   "folder of its tiles) whose cells say what is land: then set Raster values"),
           *_values("LAND", "land", "e.g. 0 in an ocean mask whose ocean is 1"),
           _layer("LAND"), _where("LAND", "SQL filter on the attributes, e.g. STUSPS = 'IA' for one state of a national file; empty = everything"),
           Setting("LAND_MIN_ISLAND_KM2", "Smallest island", "number", "Smaller islands are dropped", "km²", "keep all"),
           Setting("LAND_FILL_HOLES_KM2", "Fill holes below", "number", "Smaller holes (lagoons, lakes) are filled", "km²", "none"),
           Setting("LAND_CLIP_PAD_KM", "Margin", "number", "Land is kept up to this far outside the outermost border", "km"),
           _edits("LAND")), after=("outer_border",), optional=False),
    Stage("unmapped", "Unmapped land", "Neighbouring land that is on the map but not its subject: real terrain in one plain colour. It is fitted "
          "to the land mask, which wins where the two overlap.",
          "unmapped_mask.gpkg", "unmapped_mask_debug.gpkg",
          (Setting("UNMAPPED_SOURCE", "Land polygons", "vectors", "Land of the neighbouring countries or states; several files count as one"),
           _layer("UNMAPPED"),
           Setting("UNMAPPED_WHERE", "Filter", "filters", "SQL filter on the attributes; with several files one for all, or one per file "
                   "separated by ; (empty = all of that file)"),
           Setting("UNMAPPED_MIN_ISLAND_KM2", "Smallest island", "number", "Smaller islands are dropped", "km²", "keep all"),
           Setting("UNMAPPED_EASE_RATIO", "Ease coast steps over", "number",
                   "Where the two coasts don't meet at the border, the unmapped one is bent to the mapped one over this many times the step (2 or more)",
                   "x the step", "off", 10),
           Setting("UNMAPPED_EASE_MAX_M", "Biggest step to ease", "number", "Bigger steps are reported and left alone", "m", default=1000),
           _edits("UNMAPPED", "The land mask still wins."))),
    Stage("dem_collect", "Collect source DEMs", "Finds height rasters just fine enough for the print, for the land on the map, and downloads them: "
          "cells at most half the DEM's. Bare ground (the ground itself) first where trees would show on the print, a surface model (tops of trees "
          "and buildings) where they wouldn't; Copernicus fills what the others leave. Not used while the DEM stage has height rasters of its own.",
          "dem_plan.json", "",
          (Setting("DEM_KIND", "Kind", "dem_kind", "Automatic: bare ground where 30 m of trees would be more than 0.08 mm on the print at the default "
                   "exaggeration (x 2), i.e. at scales finer than 1 : 750,000; a surface model at coarser ones. Bare ground and surface: always that kind "
                   "first"),),
          after=("outer_border", "land_mask", "unmapped")),
    Stage("dem", "DEM", "The terrain: the height rasters on one grid, 0 m at sea, holes on land filled.",
          "dem.tif", "dem_debug.gpkg",
          (Setting("DEM_SOURCES", "Height rasters", "rasters",
                   "Files, or folders of tiles (subfolders and packed downloads in them count too). The first one with data wins; the next ones fill its gaps. "
                   "Empty: those of the stage Collect source DEMs"),
           Setting("DEM_RES_M", "Cell size", "number", "Normally worked out from the print size and the nozzle", "m", "from the print size"),
           Setting("DEM_RESAMPLING", "Resampling", "resampling", "Average is best when the source is finer than the print"),
           Setting("DEM_FILL_MAX_DIST_KM", "Fill holes up to", "number", "Holes are filled up to this far from the nearest data", "km"),
           Setting("DEM_FILL_SMOOTHING", "Smoothing passes", "whole", "Over the filled cells only; none leaves streaks in big holes", "", "none", maximum=100)),
          after=("outer_border", "land_mask", "unmapped", "dem_collect"), optional=False),
    Stage("cover_collect", "Collect land cover", "Finds land cover for the land on the map and downloads it, with the classes each layer needs: NLCD (30 m) "
          "for the lower 48 or Alaska, NRCan (30 m) for Canada, ESA WorldCover (10 m) anywhere else, or Esri's 10 m map; the most recent year unless you pick one. Used by All vegetation, Forest and Cropland when their "
          "land cover is left empty.",
          "cover_plan.json", "",
          (Setting("COVER_PROVIDER", "Provider", "cover_provider", "Automatic: the national source whose data covers the whole map (NLCD in the lower 48, NLCD Alaska, "
                   "NRCan in Canada), else ESA WorldCover. Esri's 10 m map only when picked here"),
           Setting("COVER_YEAR", "Year", "cover_year", "latest = the provider's most recent. "
                   + "; ".join(f"{k}: {', '.join(map(str, y))}" for k, y in cover_catalog.YEARS.items()))),
          after=("outer_border", "land_mask")),
    Stage("all_veg", "All vegetation", "Everything green, as smooth patches from a land cover raster. Forest is painted over it; it is painted over cropland.",
          "all_veg_mask.gpkg", "all_veg_mask_debug.gpkg", _cover("ALL_VEG"), after=("outer_border", "land_mask", "cover_collect")),
    Stage("crops", "Cropland", "Fields as smooth patches from a land cover raster, painted under the other vegetation: leave the crop classes out of All vegetation.",
          "crops_mask.gpkg", "crops_mask_debug.gpkg", _cover("CROPS"), after=("outer_border", "land_mask", "cover_collect")),
    Stage("forest", "Forest", "Forest as smooth patches from a land cover raster, painted over the other vegetation.",
          "forest_mask.gpkg", "forest_mask_debug.gpkg", _cover("FOREST"), after=("outer_border", "land_mask", "cover_collect")),
    Stage("ice", "Glaciers", "Glacier outlines, clipped to the land mask.",
          "ice_mask.gpkg", "ice_mask_debug.gpkg",
          (Setting("ICE_SOURCE", "Glaciers", "masks", "Glacier polygons, or a raster (a file, or a folder of its tiles) whose cells say what is ice: "
                   "then set Raster values. Several count as one"),
           *_values("ICE", "ice", "e.g. 1 in an ice mask"),
           _layer("ICE"),
           *_size("ICE_CLOSE_GAPS_M", "Close gaps", "Glaciers are joined across gaps up to twice this wide", "none, the outlines stay exact"),
           *_size("ICE_MIN_AREA_KM2", "Smallest glacier", "Smaller ones are dropped; glaciers less than the thinnest printed line apart count as one, "
                   "so a field of small ones stays", "keep all"),
           _edits("ICE", "Nothing is added outside the land mask."))),
    Stage("water", "Surface water", "Lakes and rivers big enough to print, joined up and widened.",
          "water_mask.gpkg", "water_mask_debug.gpkg",
          (Setting("WATER_SOURCE", "Water polygons", "vectors", "Lakes and rivers; several files with the same layers and attributes count as one"),
           _layer("WATER"), _where("WATER"),
           Setting("WATER_JOIN_BY", "Belongs together by", "text", "Attribute with a river's name or number: polygons that share it count as one for "
                   "the smallest size in the source; empty = each for itself"),
           *_size("WATER_MIN_SOURCE_KM2", "Smallest in the source", "Smaller source polygons are left out", "keep all"),
           *_size("WATER_CLOSE_GAPS_M", "Close gaps", "Gaps up to twice this wide are closed"),
           *_size("WATER_MIN_AREA_KM2", "Smallest piece", "Then smaller pieces are dropped", "keep all"),
           *_size("WATER_FILL_HOLES_KM2", "Fill islands below", "Smaller islands are filled"),
           *_size("WATER_GROW_M", "Widen", "On each side, so rivers show on the print"),
           *_size("WATER_MIN_WIDTH_M", "Narrowest river", "Narrower stretches are widened to this", "off"),
           *_size("WATER_MIN_LAND_M", "Narrowest land between water", "Narrower strips of land are filled", "off"),
           Setting("WATER_LINES_SOURCE", "Rivers drawn as lines", "vectors", "Most river data of the world comes as lines; several files with the same "
                   "attributes count as one. Optional"),
           _layer("WATER_LINES"),
           Setting("WATER_LINES_WHERE", "Filter for the lines", "text", "SQL filter that keeps the rivers that suit the scale, e.g. ORD_STRA >= 5; empty = everything"),
           *_size("WATER_LINES_WIDTH_M", "Width of the lines", "Rivers drawn as lines are painted this wide", "not painted"),
           *_size("WATER_LINES_MIN_LENGTH_M", "Shortest line", "Lines that are shorter, with everything connected to them, are left out", "keep all"),
           _edits("WATER"))),
    Stage("tile_grid", "Tile grid", "A first grid: rows and columns, as few tiles as fit on the target printer. Move its lines "
          "in QGIS as you like: your version is kept.",
          "tile_grid.gpkg", "tile_grid_debug.gpkg",
          (Setting("GRID_LINES", "Grid layout", "grid_lines", "Latitude / longitude: the lines follow parallels and meridians, so they may be curved or "
                   "slanted on the print. Rectangular: straight lines along the map's x and y, rectangles on the print whatever the projection"),
           Setting("GRID_TILE_MARGIN_MM", "Margin on the plate", "number", "Free space around a tile, on every side", "mm", "none"),
           Setting("GRID_JOIN_BELOW_PERCENT", "Join pieces below", "number", "Smaller pieces are joined to a neighbour where that still fits",
                   "% of a full tile", "never", maximum=100)),
          after=("outer_border",), own="GRID_PATH", meant_to_be_edited=True),
    Stage("bowties", "Bow-tie connectors", "Keys that join the tiles: each one sits in a pocket in the back of two tiles, in the middle of the edge they "
          "share; two in a long edge, a smaller one where it is short. The keys get a file of their own, next to the tiles. Move, add, resize or delete "
          "them in QGIS as you like: your version is kept.",
          "bowties.gpkg", "",
          (Setting("BOWTIE_WIDTH_MM", "Width at the ends", "number", "Along the shared edge, where the key is widest", "mm", default=20),
           Setting("BOWTIE_WAIST_MM", "Width at the waist", "number", "Along the shared edge, where the tiles meet. Has to be less than the width at the ends, "
                   "or the key doesn't hold", "mm", default=15),
           Setting("BOWTIE_LENGTH_MM", "Length", "number", "Across the shared edge, half in each tile", "mm", default=20),
           Setting("DOVETAIL_HEIGHT_MM", "Depth of the pocket", "number", "From the back; has to stay below sea level, inside the solid base. Also counts for "
                   "connectors you changed by hand", "mm", default=7.4, section="dovetail"),
           Setting("DOVETAIL_CLEARANCE_MM", "Clearance on each side", "number", "How much larger the pocket is than the key, all around. Also counts for "
                   "connectors you changed by hand", "mm", "none, an exact fit", section="dovetail"),
           Setting("DOVETAIL_HEIGHT_CLEARANCE_MM", "Clearance in height", "number", "How much thinner the key is than the pocket is deep", "mm",
                   "none", default=0.2, section="dovetail"),
           Setting("BOWTIE_WALL_MM", "Least wall", "number", "Plastic between a pocket and the edge of the map, or a mounting hole", "mm", "none", default=3)),
          after=("outer_border", "tile_grid"), own="BOWTIES_PATH", own_needed=False, meant_to_be_edited=True),
    Stage("mount_points", "Mounting holes", "Screw holes in the back of the tiles: one in each sharp corner, more only where a part would stick out far, clear "
          "of the connectors. Move, add or delete points in QGIS as you like: your version is kept. The size of the holes is set in the Generate tab.",
          "mount_points.gpkg", "",
          (Setting("MOUNT_EDGE_MM", "Distance from the edges", "number", "Where a tile is narrow or small, the holes come closer to its edges", "mm", default=30),
           Setting("MOUNT_OVERHANG_MM", "Biggest overhang", "number", "How far a part of a tile may stick out beyond its holes. Lower = more holes", "mm",
                   default=40)),
          after=("outer_border", "tile_grid", "bowties"), own="MOUNT_POINTS_PATH", own_needed=False, meant_to_be_edited=True),
    Stage("layout_border", "Layout border", "The outermost border, moved inward: the outline of the layout templates, flat sheets that show where the tiles and "
          "their screws go on the wall. They are built in the Generate tab (Layout, in the list of tiles).", "layout_border.gpkg", "",
          (Setting("LAYOUT_SETBACK_MM", "Setback", "number", "Distance from the outermost border, on the print: how far the layout stays behind the edge of the tiles",
                   "mm", "none", default=5),),
          after=("outer_border",), own="OVERHANG_PATH", own_needed=False),
    Stage("info", "Citations & Info", "A page about the map, to start a label, caption or web page from: citations for every data source it uses (from "
          "SOURCES.md and the collect stages), the colours and what they show, scale, size, exaggeration and heights, and a short account of how the "
          "model was made, with a few blurbs. Boilerplate, meant to be reworded; runs in seconds.",
          "info.md", "",
          (Setting("REGION", "Region name", "text", "What the map shows, in words, e.g. Iowa or Southeast Alaska; empty = the project's name"),
           Setting("REGION_TEMPLATE", "Made from template", "text", "The template the project was started from, e.g. US states; empty = none")),
          after=("print", "outer_border", "land_mask", "unmapped", "dem_collect", "dem", "cover_collect", "all_veg", "crops", "forest", "ice", "water",
                 "tile_grid", "bowties", "mount_points", "layout_border")),
)
BY_NAME = {s.name: s for s in STAGES}
BEFORE = {}                        # {stage: every stage that has to be ready first, directly or through another one}
for _s in STAGES:                  # in pipeline order: what comes before is known already
    BEFORE[_s.name] = {_b for _a in _s.after for _b in (_a, *BEFORE[_a])}


def can_run(status):
    """(stages a full run can do, stages that have to be left out) from the status the core reported. Left out: what has a problem, and
    what waits for one of those."""
    run, left_out = [], []
    for s in STAGES:
        state = status[s.name]["state"]
        if state == "problem" or (state == "waiting" and any(a in left_out for a in BEFORE[s.name])):      # also through a stage not used
            left_out.append(s.name)
        elif state != "off":
            run.append(s.name)
    return run, left_out
