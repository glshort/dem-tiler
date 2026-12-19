"""Makes configs/world_regions.json: every country and its subdivisions, nested, for the New project dialog's tree (tiler/ui/regions.py reads it).

  python tools/make_world_regions.py <Sources>/outlines/natural_earth/ne_10m_admin_0_countries_lakes.zip

Needs pycountry (requirements-tools.txt; the app itself doesn't). Countries and subdivisions are ISO 3166-1 / 3166-2 as pycountry has them, nested by
their parent codes (France: regions, then departments); continents and parts of them come from Natural Earth's countries. Run it again for a newer
pycountry. Names of subdivisions are ISO's, often in the country's own language."""
import json
import sys
from importlib.metadata import version
from pathlib import Path

import pycountry
import pyogrio

ROOT = Path(__file__).resolve().parents[1]
OPEN_OCEAN = "Seven seas (open ocean)"
# Countries Natural Earth has no row of its own for (they are part of another's, or too small): continent and part, by hand
NOT_IN_NATURAL_EARTH = {
    "BV": ("Antarctica", "Antarctica"), "SJ": ("Europe", "Northern Europe"), "UM": ("Oceania", "Micronesia"), "TK": ("Oceania", "Polynesia"),
    "GF": ("South America", "South America"), "GP": ("North America", "Caribbean"), "MQ": ("North America", "Caribbean"),
    "RE": ("Africa", "Eastern Africa"), "YT": ("Africa", "Eastern Africa"), "BQ": ("North America", "Caribbean"), "CX": ("Asia", "South-Eastern Asia"),
    "CC": ("Asia", "South-Eastern Asia"), "GI": ("Europe", "Southern Europe"), "TV": ("Oceania", "Polynesia"),
}
# Plain names where ISO's are long or formal
COMMON = {"BO": "Bolivia", "IR": "Iran", "KP": "North Korea", "KR": "South Korea", "LA": "Laos", "MD": "Moldova", "RU": "Russia", "SY": "Syria",
          "TZ": "Tanzania", "VE": "Venezuela", "VN": "Vietnam", "FM": "Micronesia", "PS": "Palestine", "BN": "Brunei", "CD": "DR Congo",
          "CG": "Republic of the Congo", "CZ": "Czechia", "MK": "North Macedonia", "TW": "Taiwan", "VA": "Vatican City", "US": "United States",
          "GB": "United Kingdom", "UM": "US Minor Outlying Islands", "SH": "Saint Helena, Ascension and Tristan da Cunha"}


def places(countries_zip):
    """{alpha-2: (continent, part)} from Natural Earth; the open ocean's islands go with the continent of their UN region."""
    df = pyogrio.read_dataframe(countries_zip, read_geometry=False, columns=["ISO_A2_EH", "CONTINENT", "SUBREGION", "REGION_UN"])
    out = {}
    for code, continent, part, un in zip(df.ISO_A2_EH, df.CONTINENT, df.SUBREGION, df.REGION_UN):
        if code == "-99":
            continue
        if continent == OPEN_OCEAN:
            if code in out:                                         # France's Clipperton: France is in Europe already
                continue
            continent = {"Americas": "North America"}.get(un, un)
        out.setdefault(code, (continent, "Islands in the open ocean" if OPEN_OCEAN in (continent, part) else part))
    return out | {c: p for c, p in NOT_IN_NATURAL_EARTH.items() if c not in out}


def subdivisions(alpha2):
    """The country's subdivisions as nested nodes, by name."""
    subs = list(pycountry.subdivisions.get(country_code=alpha2) or [])
    nodes = {s.code: {"c": s.code, "n": s.name, "t": s.type} for s in subs}
    top = []
    for s in subs:
        parent = nodes.get(s.parent_code) if s.parent_code else None
        (parent.setdefault("k", []) if parent else top).append(nodes[s.code])
    for node in nodes.values():
        if "k" in node:
            node["k"].sort(key=lambda n: n["n"])
    return sorted(top, key=lambda n: n["n"])


def tree(countries_zip):
    where = places(countries_zip)
    continents = {}
    missing = []
    for c in pycountry.countries:
        if c.alpha_2 not in where:
            missing.append(f"{c.alpha_2} {c.name}")
            continue
        continent, part = where[c.alpha_2]
        name = COMMON.get(c.alpha_2) or getattr(c, "common_name", None) or c.name
        node = {"c": c.alpha_2, "n": name, "t": "Country"}
        if (kids := subdivisions(c.alpha_2)):
            node["k"] = kids
        continents.setdefault(continent, {}).setdefault(part, []).append(node)
    if missing:
        sys.exit("No continent for: " + ", ".join(missing) + ". Add them to NOT_IN_NATURAL_EARTH.")
    by_name = lambda nodes: sorted(nodes, key=lambda n: n["n"])
    return [{"n": continent, "k": by_name(parts[continent]) if list(parts) == [continent]              # South America, Antarctica: no parts
             else [{"n": part, "k": by_name(countries)} for part, countries in sorted(parts.items())]} for continent, parts in sorted(continents.items())]


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    out = {"about": f"ISO 3166 from pycountry {version('pycountry')}; continents from Natural Earth {Path(sys.argv[1]).name}. "
                    "Made by tools/make_world_regions.py: n name, c code, t type, k parts.",
           "world": tree(sys.argv[1])}
    path = ROOT / "configs" / "world_regions.json"
    path.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    count = lambda nodes: sum(1 + count(n.get("k", [])) for n in nodes)
    print(f"{path}: {count(out['world'])} entries, {path.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
