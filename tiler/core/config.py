"""The tiler's settings: make_config(values) -> Config, checked, with defaults and derived values filled in. The values come from the graph (nodes/tiles.py).

Config is read-only and is passed to every function (and sent to every worker process) that needs a setting: cfg.BASE_MM etc.
Attribute names are the keys of the TOML file. configs/defaults.toml explains what each one does."""
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple
try:
    import tomllib
except ModuleNotFoundError:        # Python < 3.11: pip install tomli
    import tomli as tomllib

from tiler.core.common import cell_size_m, check_print_settings, parse_crs, print_scale

REQUIRED_KEYS = (
    "DEM_PATH", "GRID_PATH", "BORDER_PATH", "OUTPUT_FOLDER", "CRS", "STEP",
    "PRINT_SIZE_MM", "PRINT_SIZE_AXIS", "NOZZLE_MM", "CELL_NOZZLE_RATIO",
    "OCEAN_LAYER_MM", "BASE_MM", "VERT_EXAG", "COAST_STEP_MM", "NODATA", "SEA_THRESHOLD_M", "OUTPUT_FORMAT",
    "SEA_COLOR", "LAND_MODIFIER_ENABLED", "LAND_TOP_PATTERN", "LAND_BASE_FILAMENT", "MODIFIER_ABOVE_SEA_MM",
    "MODIFIER_PAD_MM", "BAMBU_APP_VERSION", "BAMBU_SEA_FILAMENT", "VARIABLE_LAYER_HEIGHT",
    "LAYER_HEIGHT_ABOVE_SEA_MM", "BED_W_MM", "BED_D_MM", "DUAL_W_MM", "DUAL_D_MM", "PRIME_TOWER_AUTOPLACE",
    "PRIME_TOWER_DEPTH_MM", "PRIME_TOWER_GAP_MM", "PRIME_TOWER_CORNER", "TILE_SHIFT_FOR_TOWER", "TILE_SHIFT_STEP_MM",
    "ROTATE_FOR_BALANCE", "ROTATE_MIN_GAIN_MM", "PLATE_MARGIN_MM", "DOVETAIL_HEIGHT_MM", "DOVETAIL_CLEARANCE_MM", "DOVETAIL_HEIGHT_CLEARANCE_MM",
    "DOVETAIL_KEYS_FILE", "KEYS_SPACING_MM", "ID_TEXT_HEIGHT_MM", "ARROW_LENGTH_MM",
    "ARROW_WIDTH_MM", "MARK_FILAMENT", "MARK_EDGE_MARGIN_MM", "MARK_GAP_MM", "MARK_SCALES", "MARK_SEARCH_STEP_MM",
    "BULLNOSE_ROWS", "FILLET_PAD_MM", "CUT_TOP_MM",
    "SIMPLIFY_MM", "FLAT_TOL_MM", "MAX_MERGE_CELLS", "N_WORKERS", "RESUME", "TEMPLATES_HEIGHT_MM", "TEMPLATES_DOVETAILS",
    "MOUNT_HOLE_DIAMETER_MM", "TEMPLATES_MOUNT_HOLE_DIAMETER_MM",
    "PAINT_SPLIT_MIN_EDGE_MM", "MIN_LAND_ELEV_M",
)
UNUSED_KEYS = (                    # still accepted, but no longer do anything
    "COMBINED_3MF", "KEYS_PLATE_WIDTH_MM", "TEMPLATES_3MF",
    "DOVETAIL_ENABLED", "DOVETAIL_WIDTH_MM", "DOVETAIL_WAIST_MM", "DOVETAIL_LENGTH_MM", "DOVETAIL_EDGE_MARGIN_MM",         # now the node Connectors
    "DOVETAIL_TWO_KEY_RATIO", "DOVETAIL_TWO_KEY_INSET", "DOVETAIL_FALLBACK_SCALES",
)
OPTIONAL_KEYS = (                  # may be omitted in the file -> None (or the default given in _fill_defaults)
    "SCALE", "VERBOSE", "TILE_ID_FIELD", "MARK_DEPTH_MM", "LAND_WALL_SEQUENCE",
    "BAMBU_TEMPLATE_3MF", "TEMPLATES_BAMBU_TEMPLATE_3MF", "MOUNT_POINTS_PATH", "MOUNT_HOLE_DEPTH_MM",
    "SURFACE_ICE_PATH", "LAND_MASK_PATH", "SURFACE_WATER_PATH", "SURFACE_WATER_FILAMENT", "PAINT_LEAF_MM", "PAINT_MAX_DEPTH",
    "SURFACE_WATER_MIN_WIDTH_MM", "BULLNOSE_ENABLED", "UNMAPPED_PATH", "UNMAPPED_FILAMENT", "SURFACE_ICE_FILAMENT",
    "ALL_VEG_PATH", "ALL_VEG_FILAMENT", "FOREST_PATH", "FOREST_FILAMENT", "CROPS_PATH", "CROPS_FILAMENT", "WALL_COLOR_DEPTH_MM",
    "TARGET_PRINTER", "DUAL_X_MM", "OVERHANG_PATH", "BOWTIES_PATH", "HEIGHTS_FROM_LOWEST_LAND", "HEIGHT_CURVE",
    "MARKS_ENABLED", "MARK_ID_ENABLED", "MARK_ARROW_ENABLED", "SLICER", "PRUSA_CONFIG", "PART_FOLDER", "RIM_MM", "RAISE_MM", *UNUSED_KEYS, *(f"{p}_IN_UNMAPPED" for p in ("ALL_VEG", "CROPS", "FOREST", "WATER", "ICE")),
)
SLICERS = {"bambu": "Bambu Studio", "prusa": "PrusaSlicer"}       # SLICER; omitted = bambu
IN_UNMAPPED = {"ALL_VEG": "ALL_VEG_PATH", "CROPS": "CROPS_PATH", "FOREST": "FOREST_PATH", "WATER": "SURFACE_WATER_PATH", "ICE": "SURFACE_ICE_PATH"}  # <p>_IN_UNMAPPED: the layer of that path is drawn on unmapped land too


class PaintLayer(NamedTuple):
    """One layer of colour on the land. Config.PAINT has them in the order they are painted in: later ones win."""
    key: str                       # its own name: the prefix in a project file, the node in a graph
    path: str                      # its polygons
    filament: int
    name: str
    in_unmapped: bool = False      # drawn on unmapped land too, instead of the unmapped colour
    min_width_mm: float = 0.0      # narrower parts are widened to this
    material: int = 0              # number in tile_preview.MATERIALS
    cut: int = 0                   # place among the outlines that big triangles are cut along. It doesn't show; the same whatever the order of the colours


# the layers of a project file, in their fixed order: key, path, filament, name, material, cut
_PROJECT_LAYERS = (
    ("CROPS", "CROPS_PATH", "CROPS_FILAMENT", "Cropland", 3, 6), ("ALL_VEG", "ALL_VEG_PATH", "ALL_VEG_FILAMENT", "All vegetation", 4, 1),
    ("FOREST", "FOREST_PATH", "FOREST_FILAMENT", "Forest", 5, 2), ("WATER", "SURFACE_WATER_PATH", "SURFACE_WATER_FILAMENT", "Surface water", 6, 3),
    ("ICE", "SURFACE_ICE_PATH", "SURFACE_ICE_FILAMENT", "Glaciers", 7, 4))
UNMAPPED_CUT = 5                   # the same for unmapped land
CURVE_RANGE = (0.2, 2.0)          # HEIGHT_CURVE
PATH_KEYS = (                    # relative paths are resolved against the config file's folder
    "DEM_PATH", "GRID_PATH", "BORDER_PATH", "OVERHANG_PATH", "OUTPUT_FOLDER", "BAMBU_TEMPLATE_3MF",
    "TEMPLATES_BAMBU_TEMPLATE_3MF", "MOUNT_POINTS_PATH", "SURFACE_ICE_PATH", "LAND_MASK_PATH", "SURFACE_WATER_PATH",
    "UNMAPPED_PATH", "ALL_VEG_PATH", "FOREST_PATH", "CROPS_PATH", "BOWTIES_PATH",
)

DEFAULTS = Path(__file__).resolve().parents[2] / "configs" / "defaults.toml"
_ASSETS = Path(__file__).resolve().parents[2] / "assets"
TEMPLATES = {                      # Bambu Studio projects that come with the tiler, made by hand for the H2D
    "BAMBU_TEMPLATE_3MF": _ASSETS / "bambu_template.3mf", "TEMPLATES_BAMBU_TEMPLATE_3MF": _ASSETS / "bambu_layout_template.3mf",
}
PRINTER_TEMPLATES = _ASSETS / "printers"                    # the same for the other printers: tools/make_printer_templates.py


def built_in_template(key, printer):
    """The template for a TARGET_PRINTER; none named = the H2D. There is no such file for a printer we don't know."""
    if printer in (None, "", "H2D"):
        return TEMPLATES[key]
    return PRINTER_TEMPLATES / f"{printer}{' layout' if key.startswith('TEMPLATES') else ''}.3mf"


def template_file(key, value, folder, printer, slicer=None):
    """The Studio template a setting stands for: the built-in one for the printer if it is empty, None for "none", else the file it names (seen from `folder`).
    None whatever the setting says for a slicer other than Bambu Studio: its printer and settings would be the wrong ones."""
    if (slicer or "bambu") != "bambu":
        return None
    if not value:
        return built_in_template(key, printer)
    return None if value == "none" else Path(folder) / value


def template_printer(path):
    """Name of the printer a Bambu Studio project (.3mf) was saved for, without "Bambu Lab"; None if it doesn't say."""
    import json
    import zipfile
    try:
        with zipfile.ZipFile(path) as z:
            return json.loads(z.read("Metadata/project_settings.config"))["printer_model"].removeprefix("Bambu Lab ")
    except Exception:                  # no such file, not a project, ...: the tiler itself copes with that too
        return None


class Config:
    """Read-only settings. Besides the keys of the TOML file it has these derived values:
    CONFIG_PATH; SCALE_FROM_SIZE (SCALE was worked out from PRINT_SIZE_MM); MM_TO_M (model mm -> projected metres);
    TARGET_CELL_M (mesh cell the print size and nozzle call for); SEA_Z (model height of sea level: BASE_MM, and RAISE_MM if set);
    BELOW_SEA_LAYER_PROFILE [(z, layer height), ...]; GLACIER_FILAMENT; PAINT (PaintLayers, in order; the unmapped colour goes over them);
    PAINT_ORDERED (that order was picked: a graph); PAINT_SLOTS (filament slots painting may use);
    FILAMENTS (only of an output node: the slots its files keep, see filaments.py);
    IGNORED_KEYS (UNUSED_KEYS found in the file)."""

    def __init__(self, values):
        self.__dict__.update(values)

    def __setattr__(self, name, value):
        raise AttributeError(f"Config is read-only (tried to set {name})")


def check_old_names(path, raw):
    """Stop on names from before the outermost border was renamed (2026-12-17): [ocean_border] -> [outer_border], OCEAN_* -> BORDER_*
    (OCEAN_LAYER_MM, the layers below sea level, kept its name)."""
    old = ["[ocean_border]"] if "ocean_border" in raw else []
    old += [k for t in raw.values() if isinstance(t, dict) for k in t if k.startswith("OCEAN_") and k != "OCEAN_LAYER_MM"]
    if old:
        raise SystemExit(f"{path}: {', '.join(old)} {'were' if len(old) > 1 else 'was'} renamed: [ocean_border] is [outer_border] now, "
                         f"OCEAN_... is BORDER_... (OCEAN_PATH: BORDER_PATH), and the stage's files are outer_border*.gpkg")


def read_toml(path):
    """One flat {key: value} dict of a sectioned project file, with every key checked; paths made absolute, lists made tuples."""
    try:
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
    except FileNotFoundError:
        raise SystemExit(f"Config file not found: {path}")
    except tomllib.TOMLDecodeError as e:
        raise SystemExit(f"Config file {path} is not valid TOML: {e}")
    check_old_names(path, raw)
    flat = {}
    for section, table in raw.items():
        if not isinstance(table, dict):
            raise SystemExit(f"{path}: '{section}' must be inside a [section] header")
        for key, value in table.items():
            if key in flat:
                raise SystemExit(f"{path}: key {key} appears more than once")
            flat[key] = value
    known = set(REQUIRED_KEYS) | set(OPTIONAL_KEYS)
    missing, unknown = sorted(set(REQUIRED_KEYS) - set(flat)), sorted(set(flat) - known)
    if missing or unknown:
        raise SystemExit(f"Config file {path}:" + (f" missing keys: {', '.join(missing)}." if missing else "")
                         + (f" unknown keys (typo?): {', '.join(unknown)}." if unknown else ""))
    for key in OPTIONAL_KEYS:
        if flat.get(key) in (None, ""):
            flat[key] = None
    for key in TEMPLATES:
        file = template_file(key, flat[key], path.parent, flat["TARGET_PRINTER"], flat["SLICER"])
        flat[key] = file and str(file)
    for key in PATH_KEYS:
        if flat[key] and key not in TEMPLATES:
            flat[key] = str(path.parent / flat[key])
    return {k: (tuple(v) if isinstance(v, list) else v) for k, v in flat.items()}


@lru_cache(maxsize=1)
def _defaults():
    with open(DEFAULTS, "rb") as fh:
        raw = tomllib.load(fh)
    given = {k: tuple(v) if isinstance(v, list) else v for table in raw.values() for k, v in table.items()}
    return {k: None if (v := given.get(k)) == "" else v for k in (*REQUIRED_KEYS, *OPTIONAL_KEYS)}


def defaults():
    """{key: value} of configs/defaults.toml, for every key there is; None where it leaves one open. What a graph's tiles start from."""
    return dict(_defaults())


def _fill_defaults(v):
    """Values for optional keys that were left out."""
    for key, default in (
            ("VERBOSE", False),                                    # short output
            ("SLICER", "bambu"),
            ("MARK_DEPTH_MM", v["OCEAN_LAYER_MM"]),                # inlay depth = exactly 1 layer
            ("MOUNT_HOLE_DEPTH_MM", v["DOVETAIL_HEIGHT_MM"]),      # mounting holes as deep as the bow-tie pockets
            ("PAINT_LEAF_MM", 0.05),                               # target size of the smallest painted sub-triangle (mm)
            ("PAINT_MAX_DEPTH", 8),                                # deepest subdivision level written (Studio's own brush goes to 8)
            ("SURFACE_WATER_MIN_WIDTH_MM", 0.0),
            ("SURFACE_WATER_FILAMENT", v["BAMBU_SEA_FILAMENT"]),   # lakes and rivers default to the sea colour
            ("WALL_COLOR_DEPTH_MM", 0.4),                          # the top colour runs this far down seam walls (5 x 0.08 mm land layers), all the way down coast walls; 0 = off
            ("UNMAPPED_FILAMENT", v["LAND_BASE_FILAMENT"]),        # unmapped land colour: stone
            ("BULLNOSE_ENABLED", True),
            ("HEIGHTS_FROM_LOWEST_LAND", False),                   # heights count from sea level
            ("HEIGHT_CURVE", 1.0),                                 # straight
            ("MARKS_ENABLED", False),                              # before 2026-12-17 one switch for both marks
            ("MARK_ID_ENABLED", v["MARKS_ENABLED"] or False),      # left out: as the old switch says
            ("MARK_ARROW_ENABLED", v["MARKS_ENABLED"] or False),
            *((f"{p}_IN_UNMAPPED", False) for p in IN_UNMAPPED)):                # layers drawn on unmapped land too: none
        if v[key] is None:
            v[key] = default


def _is_slot(x):
    return isinstance(x, int) and 1 <= x <= 18


def _check(v):
    """Stop with a clear message on values that cannot work."""
    if v["SLICER"] not in SLICERS:
        raise SystemExit(f"config: SLICER must be one of {', '.join(map(repr, SLICERS))}, got {v['SLICER']!r}.")
    for key in TEMPLATES:
        if v[key] and Path(v[key]).parent == PRINTER_TEMPLATES and not Path(v[key]).is_file():
            known = sorted(["H2D", *(f.stem for f in PRINTER_TEMPLATES.glob("*.3mf") if not f.stem.endswith(" layout"))])
            raise SystemExit(f"config: there is no slicer template for TARGET_PRINTER {v['TARGET_PRINTER']!r}. Use one of {', '.join(known)}, or set {key} to a "
                             f"project saved in Bambu Studio.")
    x = v["DUAL_X_MM"]
    if x is not None and not (isinstance(x, (int, float)) and 0 <= x <= v["BED_W_MM"] - v["DUAL_W_MM"]):
        raise SystemExit("config: DUAL_X_MM must be a number from 0 to BED_W_MM - DUAL_W_MM (or omit it: centred on the bed).")
    if v["OUTPUT_FORMAT"] not in ("3mf", "stl", "mesh"):          # mesh: a graph's Build Tiles, for the output nodes after it
        raise SystemExit(f"config: OUTPUT_FORMAT must be '3mf' or 'stl', got {v['OUTPUT_FORMAT']!r} (the 'stl_pair' sea/land split no longer exists).")
    if not (isinstance(v["PAINT_MAX_DEPTH"], int) and 0 <= v["PAINT_MAX_DEPTH"] <= 12):
        raise SystemExit("config: PAINT_MAX_DEPTH must be a whole number from 0 to 12 (0 = whole triangles only, the old behaviour).")
    if not v["PAINT_LEAF_MM"] > 0:
        raise SystemExit("config: PAINT_LEAF_MM must be > 0.")
    if v["PAINT_SPLIT_MIN_EDGE_MM"] < 0:
        raise SystemExit("config: PAINT_SPLIT_MIN_EDGE_MM must be >= 0 (0 = cut every triangle along the contours).")
    if v["SURFACE_ICE_PATH"] and not _is_slot(v["SURFACE_ICE_FILAMENT"]):
        raise SystemExit("config: SURFACE_ICE_PATH needs SURFACE_ICE_FILAMENT, a filament slot from 1 to 18.")
    for p, k in (("ALL_VEG_PATH", "ALL_VEG_FILAMENT"), ("CROPS_PATH", "CROPS_FILAMENT"), ("FOREST_PATH", "FOREST_FILAMENT")):
        if v[p] and not _is_slot(v[k]):
            raise SystemExit(f"config: {p} needs {k}, a filament slot number from 1 to 18.")
    for k in ("SURFACE_WATER_FILAMENT", "LAND_BASE_FILAMENT"):
        if not _is_slot(v[k]):
            raise SystemExit(f"config: {k} must be a filament slot number from 1 to 18.")
    if v["BOWTIES_PATH"]:
        if not 0 < v["DOVETAIL_HEIGHT_MM"] < v["BASE_MM"]:
            raise SystemExit(f"config: DOVETAIL_HEIGHT_MM must be above 0 and below BASE_MM ({v['BASE_MM']:g}), the solid base of the tiles.")
        if not 0 <= v["DOVETAIL_HEIGHT_CLEARANCE_MM"] < v["DOVETAIL_HEIGHT_MM"] or not v["DOVETAIL_CLEARANCE_MM"] >= 0:
            raise SystemExit("config: DOVETAIL_CLEARANCE_MM and DOVETAIL_HEIGHT_CLEARANCE_MM must be 0 or more, and the second below DOVETAIL_HEIGHT_MM.")
    if not v["WALL_COLOR_DEPTH_MM"] >= 0:
        raise SystemExit("config: WALL_COLOR_DEPTH_MM must be >= 0 (0 = walls stay stone).")
    if v["UNMAPPED_PATH"] and not _is_slot(v["UNMAPPED_FILAMENT"]):
        raise SystemExit("config: UNMAPPED_FILAMENT must be a filament slot number from 1 to 18.")
    if v["LAND_MODIFIER_ENABLED"]:
        # Studio slices each layer at its middle. The modifier floor must sit ABOVE sea level (so the sea keeps the default top pattern) and
        # BELOW the slice plane of the lowest land's top layer (land is always at least COAST_STEP_MM above sea), so every top surface of the
        # relief gets LAND_TOP_PATTERN.
        hi = v["COAST_STEP_MM"] - v["LAYER_HEIGHT_ABOVE_SEA_MM"] / 2
        if not 0.0 < v["MODIFIER_ABOVE_SEA_MM"] < hi:
            raise SystemExit(f"config: MODIFIER_ABOVE_SEA_MM ({v['MODIFIER_ABOVE_SEA_MM']:g}) must be above 0 and below {hi:g}: Studio slices "
                             f"each layer at its middle, so the lowest land's top layer (sliced at {hi:g} mm above sea level) must be "
                             f"inside the modifier.")
    for key in ("BULLNOSE_ENABLED", "HEIGHTS_FROM_LOWEST_LAND", "MARKS_ENABLED", "MARK_ID_ENABLED", "MARK_ARROW_ENABLED", *(f"{p}_IN_UNMAPPED" for p in IN_UNMAPPED)):
        if not isinstance(v[key], bool):
            raise SystemExit(f"config: {key} must be true or false.")
    c = v["HEIGHT_CURVE"]
    if isinstance(c, bool) or not isinstance(c, (int, float)) or not CURVE_RANGE[0] <= c <= CURVE_RANGE[1]:
        raise SystemExit(f"config: HEIGHT_CURVE must be a number from {CURVE_RANGE[0]:g} to {CURVE_RANGE[1]:g} (1 = straight; below 1 lifts the low ground).")
    if not (isinstance(v["BULLNOSE_ROWS"], int) and 2 <= v["BULLNOSE_ROWS"] <= 40):
        raise SystemExit("config: BULLNOSE_ROWS must be a whole number from 2 to 40.")
    if v["LAND_MASK_PATH"] and not v["MIN_LAND_ELEV_M"] > v["SEA_THRESHOLD_M"]:
        raise SystemExit(f"config: MIN_LAND_ELEV_M ({v['MIN_LAND_ELEV_M']}) must be greater than SEA_THRESHOLD_M ({v['SEA_THRESHOLD_M']}), otherwise masked land would be flattened back to sea.")


FALLBACK_EXAG = 2.0                # VERT_EXAG "" before there is a DEM to suggest one from


def suggested_exag(dem_path, scale, from_lowest=False, power=1.0):
    """What VERT_EXAG "" stands for: the suggestion of relief.py for the DEM, or FALLBACK_EXAG while there is none."""
    from tiler.core import relief
    found = relief.suggest(dem_path, scale, from_lowest, power) if dem_path and Path(dem_path).is_file() else None
    return float(found.factor) if found else FALLBACK_EXAG


def make_config(v, path):
    """Config of these values (every key there, None = left out). path: the file they come from. PAINT among them = the layers and their order,
    instead of those of the ..._PATH settings."""
    v["CONFIG_PATH"] = path
    v["IGNORED_KEYS"] = [k for k in UNUSED_KEYS if v[k] is not None]

    # projection and print scale (rules in common.py)
    v["CRS"] = parse_crs(v["CRS"])
    check_print_settings(v["PRINT_SIZE_MM"], v["PRINT_SIZE_AXIS"], v["NOZZLE_MM"], v["CELL_NOZZLE_RATIO"])
    v["SCALE_FROM_SIZE"] = v["SCALE"] is None
    if v["SCALE_FROM_SIZE"]:
        if not v["BORDER_PATH"] or not Path(v["BORDER_PATH"]).is_file():
            raise SystemExit(f"There is no outermost border yet, and the scale depends on it (BORDER_PATH: {v['BORDER_PATH'] or 'not set'}). "
                             f"Run the node Outer Border (or Frame Picker) first.")
        v["SCALE"] = print_scale(v["BORDER_PATH"], v["CRS"], v["PRINT_SIZE_MM"], v["PRINT_SIZE_AXIS"])
    elif not v["SCALE"] > 0:
        raise SystemExit("config: SCALE must be > 0 (or omit it to work it out from PRINT_SIZE_MM)")

    _fill_defaults(v)
    _check(v)
    v["MARKS_ENABLED"] = v["MARK_ID_ENABLED"] or v["MARK_ARROW_ENABLED"]        # any mark on the back
    v["VERT_EXAG_SUGGESTED"] = v["VERT_EXAG"] in ("", None)         # new projects: the suggested value until one is picked
    if v["VERT_EXAG_SUGGESTED"]:
        v["VERT_EXAG"] = suggested_exag(v["DEM_PATH"], v["SCALE"], v["HEIGHTS_FROM_LOWEST_LAND"], v["HEIGHT_CURVE"])
    elif isinstance(v["VERT_EXAG"], bool) or not isinstance(v["VERT_EXAG"], (int, float)) or not v["VERT_EXAG"] > 0:
        raise SystemExit('config: VERT_EXAG must be a number above 0, or "" for the suggested one.')

    v["TARGET_CELL_M"] = cell_size_m(v["SCALE"], v["NOZZLE_MM"], v["CELL_NOZZLE_RATIO"])
    v["MM_TO_M"] = v["SCALE"] / 1000.0
    v["SEA_Z"] = v["BASE_MM"] + (v["RAISE_MM"] or 0)                # RAISE_MM: the whole map, sea included, above its flat rim (RIM_MM), which stays at BASE_MM
    v["BELOW_SEA_LAYER_PROFILE"] = [(0.0, v["OCEAN_LAYER_MM"]), (v["SEA_Z"], v["OCEAN_LAYER_MM"])]
    if v["RAISE_MM"]:
        v["CUT_TOP_MM"] += v["RAISE_MM"]
    v["GLACIER_FILAMENT"] = v["SURFACE_ICE_FILAMENT"]
    v["PAINT_ORDERED"] = "PAINT" in v
    if not v["PAINT_ORDERED"]:
        v["PAINT"] = tuple(PaintLayer(key, v[path], v[filament], name, v[f"{key}_IN_UNMAPPED"], v["SURFACE_WATER_MIN_WIDTH_MM"] if key == "WATER" else 0.0, material, cut)
                           for key, path, filament, name, material, cut in _PROJECT_LAYERS if v[path])
    v["PAINT_SLOTS"] = ({v["LAND_BASE_FILAMENT"], *(la.filament for la in v["PAINT"])} | ({v["UNMAPPED_FILAMENT"]} if v["UNMAPPED_PATH"] else set())
                        | (set() if v["PAINT_ORDERED"] else {v["SURFACE_WATER_FILAMENT"], v["GLACIER_FILAMENT"]})) - {None}
    if "FILAMENTS" in v:
        from tiler.core import filaments
        v["FILAMENTS"] = filaments.used_slots(Config(v))
    return Config(v)
