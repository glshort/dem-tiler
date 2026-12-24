"""The world as the New project dialog's tree shows it (configs/world_regions.json: continents, countries, states / provinces by ISO 3166 code,
counties / districts), and which recipe, if any, makes a project for each place. A new recipe = a module and an entry in `recipes`; everything
else stays greyed out."""
import json
import unicodedata
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from tiler.ui import countries, country_states, greenland, svalbard, us_states

ROOT = Path(__file__).resolve().parents[2]
US_STATES = "US states"
COUNTRIES = countries.NAME
STATES = country_states.NAME       # of other countries than the US
WORLD = "World"


@dataclass(frozen=True)
class Recipe:
    name: str
    codes: frozenset            # ISO 3166 codes of the places it makes projects for
    several: bool               # may more than one of them (of one country) be in one project?


@cache
def recipes():
    """Recipes for one place each come first; the basic one for countries last, for the countries none of the others makes (a country tuned
    later gets a module of its own, listed before it)."""
    own = (Recipe(US_STATES, frozenset(f"US-{s}" for s in us_states.names()), True),
           *(Recipe(r.NAME, frozenset(r.CODES), False) for r in (greenland, svalbard)))
    taken = frozenset().union(*(r.codes for r in own))
    return (*own, Recipe(STATES, frozenset(country_states.codes()) - taken, True), Recipe(COUNTRIES, frozenset(countries.codes()) - taken, False))


@cache
def _by_code():
    return {code: r for r in reversed(recipes()) for code in r.codes}


def recipe_of(code):
    """The recipe for a place, or None."""
    return _by_code().get(code)


def together(a, b):
    """May these two places (codes) be in one project?"""
    recipe = recipe_of(a)
    return recipe is not None and recipe == recipe_of(b) and recipe.several and a.split("-")[0] == b.split("-")[0]


def folded(text):
    """For matching: lower case, accents off (Île-de-France = ile-de-france)."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


@cache
def world():
    """The root: {n: name, c: ISO code (countries and their subdivisions only), t: type, k: [parts]}. Each node also gets `has`: whether it or a part of
    it has a recipe."""
    root = {"n": WORLD, "t": "", "k": json.loads((ROOT / "configs" / "world_regions.json").read_text(encoding="utf-8"))["world"]}

    def mark(node):
        node["has"] = any([mark(k) for k in node.get("k", [])]) or recipe_of(node.get("c")) is not None
        return node["has"]
    mark(root)
    return root


@cache
def _flat():
    """[(node, the nodes above it, folded name)] in tree order."""
    out = []

    def walk(node, above):
        out.append((node, above, folded(node["n"])))
        for k in node.get("k", []):
            walk(k, above + (node,))
    walk(world(), ())
    return out


def matches(node, name, text):
    """text (folded) is part of the name, or the whole code, or the part of it after the dash (IA for US-IA)."""
    code = node.get("c", "").casefold()
    return text in name or bool(code) and (code == text or code.rsplit("-", 1)[-1] == text)


def find(text, only=False):
    """[(node, the nodes above it)] that match, in tree order; only: those with a recipe in them."""
    text = folded(text.strip())
    return [(node, above) for node, above, name in _flat() if (not only or node["has"]) and matches(node, name, text)] if text else []


def path_to(code):
    """The nodes from the root down to the place with this code."""
    return next((above + (node,) for node, above, _ in _flat() if node.get("c") == code), None)
