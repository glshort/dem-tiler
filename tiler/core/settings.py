"""A setting of a node or a prep stage: one definition for the file, the checks and the side panel."""
import math
from typing import NamedTuple


class Setting(NamedTuple):
    key: str
    label: str
    kind: str                      # vector, vectors (one or a list), raster, rasters (a list), mask / masks (vectors or rasters), edits, text, layers, filters (a text or a list, one per file), number, size (mm or mm2 on the print; "" = from the nozzle, see print_sizes.py), whole, slot (of a filament), classes, toggle (true / false), choice (one of `choices`), texts (a list), places (a list of codes), crs, template, or one of CHOICES or RADIOS in ui/stages.py
    help: str = ""
    unit: str = ""
    zero: str = ""                 # what 0 means, shown instead of it
    default: float = 0.0           # what is used when the setting is not in the file
    maximum: float = 1e6
    section: str = ""              # prep stages: of project.toml, for a setting the tiler reads itself; empty = in prep.toml
    choices: tuple = ()
    minimum: float = 0.0
    texts: tuple = ()              # what the app shows for each of `choices`; empty = the choices themselves
    only: tuple = ()               # (key, value): shown only while that setting of the node has this value, as it does nothing otherwise
    lines: float = 0.0             # size: so many printed lines wide when not set (for an area: that many squares of a line's width)
    thin: bool = False             # size: `lines` counts the thinnest lines that print, not usual ones


def problem(setting, value):
    """What is wrong with a node's setting, in words; "" if nothing. A value equal to the default is always fine (it may mean "not set")."""
    s = setting
    if value == s.default and type(value) is type(s.default):
        return ""
    number = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if s.kind in ("number", "whole", "slot", "size"):
        if not number or s.kind in ("whole", "slot") and value != int(value):
            return f"{s.label} must be a {'whole ' if s.kind in ('whole', 'slot') else ''}number"
        if not s.minimum <= value <= s.maximum:
            return f"{s.label} must be from {s.minimum:g} to {s.maximum:g}"
    elif s.kind == "toggle":
        if not isinstance(value, bool):
            return f"{s.label} must be true or false"
    elif s.kind == "choice":
        if value not in s.choices:
            return f"{s.label} must be one of {', '.join(map(str, s.choices))}"
    elif s.kind == "classes":
        if not isinstance(value, list) or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value):
            return f"{s.label} must be a list of numbers"
    elif s.kind in ("rasters", "texts", "places"):
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            return f"{s.label} must be a list of texts"
    elif s.kind in ("masks", "vectors", "layers", "filters"):
        if not isinstance(value, str) and not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
            return f"{s.label} must be a text, or a list of them"
    elif not isinstance(value, str):
        return f"{s.label} must be a text"
    return ""


SLOTS = 18                         # filament slots a slicer can paint with


def slot_setting(key, label, help, default):
    return Setting(key, label, "slot", help, default=default, minimum=1, maximum=SLOTS)
