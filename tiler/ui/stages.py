"""The prep stages as the Prep tab shows them: what each one does, its files and its settings. No Qt in here.

Only names and texts: what the settings do is in tiler/core/prep_inputs.py, starting values are in configs/prep_*.toml."""
from typing import NamedTuple

from tiler.core import cover_catalog, water_catalog
from tiler.core.print_sizes import SIZES, is_set


class Setting(NamedTuple):
    key: str
    label: str
    kind: str                      # vector, vectors (one or a list), raster, rasters (a list), mask / masks (vectors or rasters), edits, text, layers, number, whole, classes, toggle (true / false) or one of CHOICES or RADIOS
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
           "dem_kind": ("automatic", "bare ground", "surface"), "cover_provider": cover_catalog.PROVIDERS, "cover_year": (cover_catalog.LATEST, *map(str, cover_catalog.ALL_YEARS)),
           "water_provider": water_catalog.PROVIDERS, "water_extra": water_catalog.EXTRA}
RADIOS = {"grid_lines": (("latlon", "Latitude / longitude"), ("rectangular", "Rectangular"))}     # (value in the file, text); the first when not set


def _layer(prefix):
    return Setting(f"{prefix}_SOURCE_LAYER", "Layer", "layers", "Comma-separated; empty = first layer")


def _where(prefix, example=""):
    return Setting(f"{prefix}_WHERE", "Filter", "text", example or "SQL WHERE, e.g. kind IN ('Lake', 'River'); empty = all")


def _values(prefix, what, example):
    return (Setting(f"{prefix}_SOURCE_VALUES", "Raster values", "classes", f"Raster sources only: values meaning {what}, comma-separated, "
                    f"{example}. Map cell counts at ≥ 50%; traced at ½ DEM cell"),
            Setting(f"{prefix}_SOURCE_CELLS", "Cell sizes", "classes", "Rasters with {cell} in the path (e.g. .../{cell}m/): available sizes (m). "
                    "Coarsest sufficient one is used and downloaded"))


def _edits(prefix, more=""):
    return Setting(f"{prefix}_EDITS", "Edits", "edits", "Applied every run: polygons in the add / remove layers. " + more)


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


def _years(years):
    """1985-2025 for a run of years, else the years themselves."""
    years = sorted(years)
    if len(years) > 2 and years == list(range(years[0], years[-1] + 1)):
        return f"{years[0]}-{years[-1]}"
    return ", ".join(map(str, years))


def _cover(prefix):
    return (Setting(f"{prefix}_SOURCE", "Source", "raster", "Classified raster or tile folder; empty = Collect land cover"),
            Setting(f"{prefix}_CLASSES", "Classes", "classes", "Comma-separated; empty = from Collect land cover"),
            *_size(f"{prefix}_RES_M", "Cell size", "Land cover averaged to this", "", 250),
            Setting(f"{prefix}_MIN_COVER", "Min. cell cover", "number", "Fraction, 0.5 = half", default=0.5, maximum=1),
            *_size(f"{prefix}_MIN_PATCH_KM2", "Min. patch", "Smaller patches and gaps dropped", "keep all"),
            *_size(f"{prefix}_CLOSE_GAPS_M", "Close gaps", "Gaps ≤ 2× this"),
            *_size(f"{prefix}_GROW_M", "Grow", "Outlines then grown by this"),
            *_size(f"{prefix}_FILL_HOLES_KM2", "Fill holes below", "Smaller holes filled"),
            *_size(f"{prefix}_MIN_PIECE_KM2", "Min. piece", "Final pass; smaller pieces dropped (unprintable)", "keep all"),
            Setting(f"{prefix}_SMOOTH_PASSES", "Smoothing passes", "whole", "Chaikin passes; each doubles the vertices", "", "none", maximum=5),
            _in_unmapped(prefix, "Patches"),
            _edits(prefix, "Nothing added outside the land mask (and unmapped land, if drawn there)."))


def _in_unmapped(prefix, what):
    """Switch: the layer is drawn on unmapped land too (read by prep and the tiler, so in project.toml)."""
    return Setting(f"{prefix}_IN_UNMAPPED", "Draw on unmapped land", "toggle", f"{what} drawn on unmapped land too, over its plain colour. "
                   "Off = mapped land only. Needs Unmapped land", section="unmapped")


STAGES = (
    Stage("print", "Print and printer", "Projection, print size, printer, nozzle, slicer template (printer / filament / print settings for every tile file). "
          "Most later stages depend on these. Unsaved print size updates statuses immediately.",
          "print.json", "",
          (Setting("CRS", "Projection", "crs", "Projected CRS in metres: EPSG code or PROJ string", section="print"),
           Setting("PRINT_SIZE_MM", "Print size", "number", "Outermost border's bounding box", "mm", "not set", section="print"),
           Setting("PRINT_SIZE_AXIS", "Along the", "axis", "Width (E-W) or height (N-S)", section="print"),
           Setting("SLICER", "Slicer", "slicer", "Bambu Studio (pick printer) or PrusaSlicer (enter bed size)", section="plate_fitting"),
           Setting("TARGET_PRINTER", "Target printer", "printer", "Sets plate size", section="plate_fitting"),
           Setting("NOZZLE_MM", "Nozzle", "number", "Sets feature sizes", "mm", section="print"),
           Setting("BAMBU_TEMPLATE_3MF", "Slicer template", "template", "Bambu Studio project; empty = built-in for the target printer", section="plate_fitting")),
          after=(), optional=False),
    Stage("outer_border", "Outermost border", "Map outline: smoothed hull of the land source (not the land mask); bridges bays, follows straight borders exactly. "
          "Sets the scale (its bounding box = print size). Hand-editable. Sizes in print mm.",
          "outer_border.gpkg", "outer_border_debug.gpkg",
          (Setting("BORDER_MARGIN_MM", "Coast margin", "number", "0 = land outline is the border; only Outline: settings apply then",
                   "mm", "none (land outline)"),
           Setting("BORDER_JOIN_ISLANDS_MM", "Outline: island join", "number", "Margin 0 only. Water ≤ 2× this between islands or in bays becomes map. "
                   "Neighbouring land never does", "mm", "none"),
           Setting("BORDER_MIN_PART_MM2", "Outline: min. part", "number", "Margin 0 only. Smaller separate parts dropped", "mm²", "keep all"),
           Setting("BORDER_SEA_MM", "Outline: sea strip", "number", "Margin 0 only. Sea band along coasts; stops at neighbouring land, halfway across straits",
                   "mm", "none"),
           Setting("BORDER_NEIGHBOURS", "Outline: neighbours", "vector", "Neighbouring land, kept free of the sea strip. Optional"),
           _where("BORDER_NEIGHBOURS", "SQL WHERE excluding the map's own country, e.g. ADM0_A3 <> 'USA'; empty = all"),
           Setting("BORDER_CLOSE_GAPS_MM", "Bridge bays", "number", "Bays / straits ≤ 2× this", "mm", "none"),
           Setting("BORDER_SMOOTH_MM", "Smooth bends below", "number", "Smaller bends removed", "mm", "none"),
           Setting("BORDER_SMOOTH_PASSES", "Smoothing passes", "whole", "Chaikin passes; each doubles the vertices", "", "none", maximum=6),
           Setting("BORDER_STRAIGHT_MIN_MM", "Min. straight border", "number",
                   "Straight land edges this long or more are followed exactly, sharp corners", "mm", "never"),
           Setting("BORDER_MIN_PART_PERCENT", "Min. part share", "number", "Far-off islands below this share of land dropped",
                   "% of the land", "keep all", maximum=100),
           _edits("BORDER")), after=("print",), own="BORDER_PATH", meant_to_be_edited=True),
    Stage("land_mask", "Land mask", "Land polygons, clipped to the outermost border.",
          "land_mask.gpkg", "land_mask_debug.gpkg",
          (Setting("LAND_SOURCE", "Source", "mask", "Polygons (coastline, or the area if landlocked), or raster / tile folder with Raster values"),
           *_values("LAND", "land", "e.g. 0 in an ocean mask whose ocean is 1"),
           _layer("LAND"), _where("LAND", "SQL WHERE, e.g. STUSPS = 'IA' for one state of a national file; empty = all"),
           Setting("LAND_MIN_ISLAND_KM2", "Min. island", "number", "Smaller dropped", "km²", "keep all"),
           Setting("LAND_FILL_HOLES_KM2", "Fill holes below", "number", "Lagoons, lakes", "km²", "none"),
           Setting("LAND_CLIP_PAD_KM", "Clip margin", "number", "Land kept this far outside the outermost border", "km"),
           _edits("LAND")), after=("outer_border",), optional=False),
    Stage("unmapped", "Unmapped land", "Neighbouring land outside the subject: real terrain, one colour. Land mask wins on overlap.",
          "unmapped_mask.gpkg", "unmapped_mask_debug.gpkg",
          (Setting("UNMAPPED_SOURCE", "Source", "vectors", "Neighbouring land; files are merged"),
           _layer("UNMAPPED"),
           Setting("UNMAPPED_WHERE", "Filter", "filters", "SQL WHERE: one for all files, or one per file separated by ; (empty = all)"),
           Setting("UNMAPPED_MIN_ISLAND_KM2", "Min. island", "number", "Smaller dropped", "km²", "keep all"),
           Setting("UNMAPPED_EASE_RATIO", "Coast step easing", "number",
                   "Where coasts don't meet at the border, unmapped coast is bent to the mapped one over this multiple of the step (≥ 2)",
                   "× step", "off", 10),
           Setting("UNMAPPED_EASE_MAX_M", "Max. step eased", "number", "Larger steps reported, not eased", "m", default=1000),
           _edits("UNMAPPED", "Land mask still wins."))),
    Stage("dem_collect", "Collect source DEMs", "Finds and downloads height rasters for the map's land, cells ≤ ½ DEM cell. Bare ground where canopy would "
          "show at print scale, else surface; Copernicus fills gaps. Off while DEM lists its own sources.",
          "dem_plan.json", "",
          (Setting("DEM_KIND", "Model type", "dem_kind", "Automatic: bare ground finer than 1 : 750,000 (30 m canopy > 0.08 mm at × 2), else surface. "
                   "Others: that type first"),),
          after=("outer_border", "land_mask", "unmapped")),
    Stage("dem", "DEM", "Height rasters on one grid; sea 0 m; land holes filled.",
          "dem.tif", "dem_debug.gpkg",
          (Setting("DEM_SOURCES", "Sources", "rasters",
                   "Files or tile folders (subfolders, archives included). First with data wins; later ones fill gaps. Empty = Collect source DEMs"),
           Setting("DEM_RES_M", "Cell size", "number", "Default: from print size and nozzle", "m", "auto"),
           Setting("DEM_RESAMPLING", "Resampling", "resampling", "average for sources finer than the DEM cell"),
           Setting("DEM_FILL_MAX_DIST_KM", "Max. fill distance", "number", "From nearest data", "km"),
           Setting("DEM_FILL_SMOOTHING", "Fill smoothing", "whole", "Filled cells only; 0 leaves streaks in large holes", "", "none", maximum=100)),
          after=("outer_border", "land_mask", "unmapped", "dem_collect"), optional=False),
    Stage("cover_collect", "Collect land cover", "Finds and downloads land cover for the map's land: Annual NLCD (30 m, L48 + Hawaii), NLCD Alaska, "
          "NRCan (30 m, Canada), ESA WorldCover (10 m, elsewhere), Esri (10 m, on request); regional sources for maps with cells < 60 m (1 m: Iowa, "
          "Chesapeake Bay, EPA Region 3, C-CAP; 10 m: Texas). Latest year by default. Used by vegetation stages with no source set.",
          "cover_plan.json", "",
          (Setting("COVER_PROVIDER", "Provider", "cover_provider", "Automatic: national source covering the whole map (Annual NLCD, NLCD Alaska, NRCan), "
                   "else ESA WorldCover. Cells < 60 m: first a regional source covering the whole map, the coarsest with cells ≤ half the map's. Esri: only if picked"),
           Setting("COVER_YEAR", "Year", "cover_year", "latest = provider's most recent. "
                   + "; ".join(f"{k}: {_years(y)}" for k, y in cover_catalog.YEARS.items()))),
          after=("outer_border", "land_mask")),
    Stage("all_veg", "All vegetation", "All vegetation, as smoothed patches from land cover. Above cropland, below forest.",
          "all_veg_mask.gpkg", "all_veg_mask_debug.gpkg", _cover("ALL_VEG"), after=("outer_border", "land_mask", "cover_collect")),
    Stage("crops", "Cropland", "Cropland, as smoothed patches from land cover; below other vegetation. Exclude crop classes from All vegetation.",
          "crops_mask.gpkg", "crops_mask_debug.gpkg", _cover("CROPS"), after=("outer_border", "land_mask", "cover_collect")),
    Stage("forest", "Forest", "Forest, as smoothed patches from land cover; above other vegetation.",
          "forest_mask.gpkg", "forest_mask_debug.gpkg", _cover("FOREST"), after=("outer_border", "land_mask", "cover_collect")),
    Stage("ice", "Glaciers", "Glacier outlines, clipped to the land mask (and unmapped land, if switched on).",
          "ice_mask.gpkg", "ice_mask_debug.gpkg",
          (Setting("ICE_SOURCE", "Source", "masks", "Polygons, or raster / tile folder with Raster values. Merged"),
           *_values("ICE", "ice", "e.g. 1 in an ice mask"),
           _layer("ICE"),
           *_size("ICE_CLOSE_GAPS_M", "Close gaps", "Joins glaciers across gaps ≤ 2× this", "none (exact outlines)"),
           *_size("ICE_MIN_AREA_KM2", "Min. glacier", "Smaller dropped, unless within one line width of others that together exceed it", "keep all"),
           _in_unmapped("ICE", "Glaciers"),
           _edits("ICE", "Nothing added outside the land mask (and unmapped land, if drawn there)."))),
    Stage("water_collect", "Collect surface water", "Finds and downloads lake and river polygons for the map's land: USGS NHD (per state) if the map "
          "is all in the US, else OpenStreetMap (Geofabrik extracts). Used by Surface water with no polygons set.",
          "water_plan.json", "",
          (Setting("WATER_PROVIDER", "Provider", "water_provider", "Automatic: NHD if the whole map is in US states, else OpenStreetMap"),
           Setting("WATER_EXTRA", "Extra water", "water_extra", "Automatic: cells < 2× the polygons' detail (NHD 12 m, OSM 10 m): adds a finer "
                   "raster's water where the polygons have none (Iowa 2009, 1 m). None: polygons only")),
          after=("outer_border", "land_mask")),
    Stage("water", "Surface water", "Printable lakes and rivers, joined and widened.",
          "water_mask.gpkg", "water_mask_debug.gpkg",
          (Setting("WATER_SOURCE", "Polygons", "vectors", "Lakes and rivers; files with the same schema are merged; empty = Collect surface water"),
           _layer("WATER"), _where("WATER"),
           Setting("WATER_JOIN_BY", "Group by", "text", "Attribute (river name / ID); grouped polygons count as one for Min. source polygon; empty = none"),
           *_size("WATER_MIN_SOURCE_KM2", "Min. source polygon", "Smaller dropped", "keep all"),
           *_size("WATER_CLOSE_GAPS_M", "Close gaps", "Gaps ≤ 2× this"),
           *_size("WATER_MIN_AREA_KM2", "Min. piece", "Smaller dropped", "keep all"),
           *_size("WATER_FILL_HOLES_KM2", "Fill islands below", "Smaller islands filled"),
           *_size("WATER_GROW_M", "Widen", "Per side"),
           *_size("WATER_MIN_WIDTH_M", "Min. river width", "Narrower stretches widened to this", "off"),
           *_size("WATER_MIN_LAND_M", "Min. land width", "Narrower land between water is filled", "off"),
           Setting("WATER_LINES_SOURCE", "River lines", "vectors", "Line source; same-schema files merged. Optional"),
           _layer("WATER_LINES"),
           Setting("WATER_LINES_WHERE", "Line filter", "text", "SQL WHERE, e.g. ORD_STRA >= 5; empty = all"),
           *_size("WATER_LINES_WIDTH_M", "Line width", "Painted width", "off"),
           *_size("WATER_LINES_MIN_LENGTH_M", "Min. line length", "Shorter networks dropped", "keep all"),
           _in_unmapped("WATER", "Lakes and rivers"),
           _edits("WATER")), after=("outer_border", "land_mask", "water_collect")),
    Stage("tile_grid", "Tile grid", "Initial grid: fewest tiles that fit the plate. Hand edits (QGIS) are kept.",
          "tile_grid.gpkg", "tile_grid_debug.gpkg",
          (Setting("GRID_LINES", "Grid layout", "grid_lines", "Latitude / longitude: parallels and meridians (may curve or slant). "
                   "Rectangular: straight, along map x / y"),
           Setting("GRID_TILE_MARGIN_MM", "Plate margin", "number", "Clearance around each tile", "mm", "none"),
           Setting("GRID_JOIN_BELOW_PERCENT", "Merge pieces below", "number", "Into a neighbour, if it still fits", "% of tile", "never", maximum=100)),
          after=("outer_border",), own="GRID_PATH", meant_to_be_edited=True),
    Stage("bowties", "Bow-tie connectors", "Keys joining adjacent tiles, in pockets centred on the shared edge (two on long edges, smaller on short ones). "
          "Separate 3MF. Hand edits (QGIS) are kept.",
          "bowties.gpkg", "",
          (Setting("BOWTIE_WIDTH_MM", "End width", "number", "Along the seam, widest point", "mm", default=20),
           Setting("BOWTIE_WAIST_MM", "Waist width", "number", "At the seam; must be < end width", "mm", default=15),
           Setting("BOWTIE_LENGTH_MM", "Length", "number", "Across the seam, half per tile", "mm", default=20),
           Setting("DOVETAIL_HEIGHT_MM", "Pocket depth", "number", "From the back; must stay below sea level. Applies to hand-edited connectors too",
                   "mm", default=7.4, section="dovetail"),
           Setting("DOVETAIL_CLEARANCE_MM", "Side clearance", "number", "Pocket oversize, all around. Applies to hand-edited connectors too",
                   "mm", "none (exact fit)", section="dovetail"),
           Setting("DOVETAIL_HEIGHT_CLEARANCE_MM", "Height clearance", "number", "Key thickness below pocket depth", "mm",
                   "none", default=0.2, section="dovetail"),
           Setting("BOWTIE_WALL_MM", "Min. wall", "number", "Pocket to map edge or mounting hole", "mm", "none", default=3)),
          after=("outer_border", "tile_grid"), own="BOWTIES_PATH", own_needed=False, meant_to_be_edited=True),
    Stage("mount_points", "Mounting holes", "Screw holes in tile backs: one per sharp corner, more where overhang is large; clear of connectors. "
          "Hand edits (QGIS) are kept. Hole size: Generate tab.",
          "mount_points.gpkg", "",
          (Setting("MOUNT_EDGE_MM", "Edge distance", "number", "Reduced on narrow or small tiles", "mm", default=30),
           Setting("MOUNT_OVERHANG_MM", "Max. overhang", "number", "Beyond the holes. Lower = more holes", "mm", default=40)),
          after=("outer_border", "tile_grid", "bowties"), own="MOUNT_POINTS_PATH", own_needed=False, meant_to_be_edited=True),
    Stage("layout_border", "Layout border", "Outermost border, inset: outline of the layout sheets (wall templates for tiles and screws). "
          "Built in Generate (Layout).", "layout_border.gpkg", "",
          (Setting("LAYOUT_SETBACK_MM", "Setback", "number", "Inset from the outermost border", "mm", "none", default=5),),
          after=("outer_border",), own="OVERHANG_PATH", own_needed=False),
    Stage("info", "Citations & Info", "Citations, colours, scale, size, exaggeration, heights, method summary, draft blurbs. Boilerplate: edit before use.",
          "info.md", "",
          (Setting("REGION", "Region", "text", "e.g. Iowa, Southeast Alaska; empty = project name"),
           Setting("REGION_TEMPLATE", "Template", "text", "e.g. US states; empty = none")),
          after=("print", "outer_border", "land_mask", "unmapped", "dem_collect", "dem", "cover_collect", "all_veg", "crops", "forest", "ice",
                 "water_collect", "water", "tile_grid", "bowties", "mount_points", "layout_border")),
)
BY_NAME = {s.name: s for s in STAGES}
def before_of(status=None):
    """{stage: every stage that has to be ready first, directly or through another one}. status: what the core reported, whose "after" may
    add the unmapped land (a layer drawn there too); without it, each stage's own `after`."""
    out = {}
    for s in STAGES:               # in pipeline order: what comes before is known already
        reads = ((status or {}).get(s.name) or {}).get("after", s.after)
        out[s.name] = {b for a in reads for b in (a, *out.get(a, ()))}
    return out


BEFORE = before_of()


def can_run(status):
    """(stages a full run can do, stages that have to be left out) from the status the core reported. Left out: what has a problem, and
    what waits for one of those."""
    run, left_out, before = [], [], before_of(status)
    for s in STAGES:
        state = status[s.name]["state"]
        if state == "problem" or (state == "waiting" and any(a in left_out for a in before[s.name])):      # also through a stage not used
            left_out.append(s.name)
        elif state != "off":
            run.append(s.name)
    return run, left_out
