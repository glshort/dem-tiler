"""The world as the New project dialog's tree shows it (configs/world_regions.json: continents, their parts, countries, subdivisions by ISO 3166 code),
and which recipe, if any, makes a project for each place. A new recipe = a module and an entry in `recipes`; everything else stays greyed out."""
import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from tiler.ui import greenland, svalbard, us_states

ROOT = Path(__file__).resolve().parents[2]
US_STATES = "US states"


@dataclass(frozen=True)
class Recipe:
    name: str
    codes: frozenset            # ISO 3166 codes of the places it makes projects for
    several: bool               # may more than one of them be in one project?


@cache
def world():
    """[{n: name, c: ISO code (not for continents and their parts), t: type, k: [parts]}], continents first."""
    return json.loads((ROOT / "configs" / "world_regions.json").read_text(encoding="utf-8"))["world"]


@cache
def recipes():
    return (Recipe(US_STATES, frozenset(f"US-{s}" for s in us_states.names()), True),
            *(Recipe(r.NAME, frozenset(r.CODES), False) for r in (greenland, svalbard)))


def recipe_of(code):
    """The recipe for a place, or None."""
    return next((r for r in recipes() if code in r.codes), None)
