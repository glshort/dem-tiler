"""Sizes of the painted layers (water, vegetation, ice) on the print: what is left out, joined up or widened follows the scale and the nozzle.

Every size has two settings in prep.toml: one on the print (..._MM, ..._MM2) and one on the ground (..._M, ..._KM2). The one on the ground wins
if it is set. With neither, the size comes from the nozzle: so many times the width of a printed line. These numbers are the ones that worked
for Alaska (1 : 1,860,000, 0.4 mm nozzle). What is too small to print is measured by the thinnest line instead, which takes Arachne walls
(wall_generator in the Bambu Studio template); with classic walls, set those sizes by hand."""
import math
from typing import NamedTuple

from tiler.core.settings import Setting

LINE_PER_NOZZLE = 1.05                 # a printed line is a little wider than the nozzle (0.42 mm for 0.4 mm, as in Bambu Studio)
THIN_PER_NOZZLE = 0.625                # the thinnest line that prints reliably with Arachne walls (0.25 mm for 0.4 mm)


class Size(NamedTuple):
    ground: str                        # setting in m or km2; the stages work with this one, filled in by `resolve`
    print: str                         # setting in mm or mm2
    lines: float                       # without either: times the line width (or the line width squared, for areas)
    extra: bool = False                # came later: off in a section that has sizes on the ground, so its result stays the same
    thin: bool = False                 # `lines` counts thinnest lines, not usual ones

    @property
    def power(self):
        return 2 if self.print.endswith("_MM2") else 1


def _cover(pre, res, patch, close, grow, holes):
    return (Size(f"{pre}_RES_M", f"{pre}_RES_MM", res), Size(f"{pre}_MIN_PATCH_KM2", f"{pre}_MIN_PATCH_MM2", patch),
            Size(f"{pre}_CLOSE_GAPS_M", f"{pre}_CLOSE_GAPS_MM", close), Size(f"{pre}_GROW_M", f"{pre}_GROW_MM", grow),
            Size(f"{pre}_FILL_HOLES_KM2", f"{pre}_FILL_HOLES_MM2", holes),
            Size(f"{pre}_MIN_PIECE_KM2", f"{pre}_MIN_PIECE_MM2", 2.0, True, True))


SIZES = {
    "all_veg": _cover("ALL_VEG", 0.32, 1.0, 1.3, 0.0, 8.0),
    "crops": _cover("CROPS", 0.32, 1.0, 1.3, 0.0, 8.0),
    "forest": _cover("FOREST", 0.19, 0.37, 0.65, 0.13, 16.0),
    # glaciers are not joined up unless asked: bare rock showing between them looks real, even where it is thin
    "ice": (Size("ICE_MIN_AREA_KM2", "ICE_MIN_AREA_MM2", 2.0, False, True), Size("ICE_CLOSE_GAPS_M", "ICE_CLOSE_GAPS_MM", 0.0, True, True)),
    "water": (Size("WATER_MIN_SOURCE_KM2", "WATER_MIN_SOURCE_MM2", 25.0), Size("WATER_CLOSE_GAPS_M", "WATER_CLOSE_GAPS_MM", 0.38),
              Size("WATER_MIN_AREA_KM2", "WATER_MIN_AREA_MM2", 2.5), Size("WATER_FILL_HOLES_KM2", "WATER_FILL_HOLES_MM2", 3.3),
              Size("WATER_GROW_M", "WATER_GROW_MM", 0.25), Size("WATER_MIN_WIDTH_M", "WATER_MIN_WIDTH_MM", 1.0, True, True),
              Size("WATER_MIN_LAND_M", "WATER_MIN_LAND_MM", 1.0, True, True),
              Size("WATER_LINES_WIDTH_M", "WATER_LINES_WIDTH_MM", 1.0, False, True),
              Size("WATER_LINES_MIN_LENGTH_M", "WATER_LINES_MIN_LENGTH_MM", 12.0)),
}
KEYS = tuple(k for sizes in SIZES.values() for s in sizes for k in (s.ground, s.print))


def is_set(value):
    return value not in (None, "")


def on_ground(stage, get):
    """True if the stage has any size on the ground. get: setting -> its value, None or "" if it is not set."""
    return any(is_set(get(s.ground)) for s in SIZES[stage])


def from_nozzle(lines, thin, power, nozzle_mm):
    """So many lines wide (mm), or squares of a line's width (power 2: mm2)."""
    return lines * ((THIN_PER_NOZZLE if thin else LINE_PER_NOZZLE) * nozzle_mm) ** power


def to_ground(mm, power, scale):
    """mm -> m, or mm2 -> km2, rounded to four digits."""
    metres = mm * (scale / 1000.0) ** power                       # m or m2
    return float(f"{metres / 1e6 if power == 2 else metres:.4g}")


# ---------------------------------------------------------------- settings of nodes: only the size on the print; "" = from the nozzle
def size_setting(stage, key, label, help_="", zero="none"):
    """The Setting of a node for one of SIZES."""
    s = next(s for s in SIZES[stage] if s.print.lower().removeprefix(f"{stage}_") == key)
    return Setting(key, label, "size", help_, "mm\u00b2" if s.power == 2 else "mm", zero, "", 1e4, lines=s.lines, thin=s.thin)


def ground_name(key):
    """close_gaps_mm -> close_gaps_m, min_patch_mm2 -> min_patch_km2."""
    return key.removesuffix("_mm2") + "_km2" if key.endswith("_mm2") else key.removesuffix("_mm") + "_m"


def _power(setting):
    return 2 if setting.key.endswith("_mm2") else 1


def nozzle_size(setting, nozzle_mm):
    """What a size setting is, in mm or mm2, while it is not set."""
    return from_nozzle(setting.lines, setting.thin, _power(setting), nozzle_mm)


def on_the_ground(setting, value, nozzle_mm, scale):
    """A size setting's value in m or km2."""
    return to_ground(value if is_set(value) else nozzle_size(setting, nozzle_mm), _power(setting), scale)


def default_mm(size, nozzle_mm, ground):
    """The size on the print (mm or mm2) when neither of its settings is there. ground: see on_ground."""
    return 0.0 if size.extra and ground else from_nozzle(size.lines, size.thin, size.power, nozzle_mm)


def check(stage, get):
    """Stop on values that can't work."""
    for s in SIZES[stage]:
        for k in (s.ground, s.print):
            v = get(k)
            if is_set(v) and (not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 <= v < math.inf):
                raise SystemExit(f"config: {k} must be a number, 0 or more")
            if v == 0 and k.endswith(("_RES_M", "_RES_MM")):
                raise SystemExit(f"config: {k} must be a number above 0")


def resolve(stage, get, nozzle_mm, scale):
    """{setting on the ground: its value} for all sizes of a stage; None where that takes the scale and there is none yet."""
    ground, out = on_ground(stage, get), {}
    for s in SIZES[stage]:
        if is_set(get(s.ground)):
            out[s.ground] = get(s.ground)
        elif scale is None:
            out[s.ground] = None
        else:
            mm = get(s.print) if is_set(get(s.print)) else default_mm(s, nozzle_mm, ground)
            out[s.ground] = to_ground(mm, s.power, scale)
    return out
