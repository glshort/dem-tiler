"""Makes configs/world_regions.json: continents, every country and its subdivisions, nested, for the New project dialog's tree (tiler/ui/regions.py reads it,
and puts "World" on top).

  python tools/make_world_regions.py <Sources>/outlines/natural_earth/ne_10m_admin_0_countries_lakes.zip [<cache folder>] [--matches]

Needs pycountry (requirements-tools.txt; the app itself doesn't). Countries and subdivisions are ISO 3166-1 / 3166-2 as pycountry has them, nested by
their parent codes (France: regions, then departments); continents come from Natural Earth's countries. Run it again for a newer
pycountry. Names of subdivisions are ISO's, often in the country's own language.
With a cache folder: counties / districts from geoBoundaries gbOpen ADM2 under the ISO subdivisions (about 500 MB of simplified outlines, downloaded
there once; nothing of them is needed afterwards) and Natural Earth's admin-1 units (14.9 MB, naciscdn.org, there too). geoBoundaries has no parent field, so
each unit is placed by where it lies; its ADM1 units are matched to ISO's by code, name, or by lying in a Natural Earth unit. What could not be
placed is printed."""
import concurrent.futures as cf
import difflib
import io
import json
import sys
import unicodedata
import urllib.request
import warnings
import zipfile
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


GB_API = "https://www.geoboundaries.org/api/current/gbOpen/ALL/{}/"
GB_HEADERS = {"User-Agent": "file-download/1.0"}
COUNTY = "County / district"


def geoboundaries(folder):
    """{ISO alpha-3: {"ADM1": path, "ADM2": path, "licence": text}} of geoBoundaries gbOpen's simplified outlines, downloaded into folder (once:
    files there are kept). Only countries that have both levels."""
    folder = Path(folder)
    out = {}
    for level in ("ADM1", "ADM2"):
        (folder / level).mkdir(parents=True, exist_ok=True)
        meta = json.load(urllib.request.urlopen(urllib.request.Request(GB_API.format(level), headers=GB_HEADERS), timeout=120))
        jobs = [(m, folder / level / f"{m['boundaryISO']}.geojson") for m in meta]
        with cf.ThreadPoolExecutor(8) as ex:
            list(ex.map(lambda job: _download(job[0]["simplifiedGeometryGeoJSON"], job[1]), [j for j in jobs if not j[1].exists()]))
        for m, path in jobs:
            out.setdefault(m["boundaryISO"], {})[level] = path
            out[m["boundaryISO"]]["licence"] = m["boundaryLicense"]
    return {iso: v for iso, v in out.items() if "ADM1" in v and "ADM2" in v}


NE_STATES = "https://naciscdn.org/naturalearth/10m/cultural/ne_10m_admin_1_states_provinces.zip"


def natural_earth_states(folder):
    """Natural Earth's admin-1 units (states / provinces with ISO 3166-2 codes), downloaded into folder once (14.9 MB)."""
    path = Path(folder) / NE_STATES.rsplit("/", 1)[1]
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        _download(NE_STATES, path)
    return path


def _download(url, path):
    data = urllib.request.urlopen(urllib.request.Request(url, headers=GB_HEADERS), timeout=300).read()
    if path.suffix == ".zip":                                       # whole and readable
        zipfile.ZipFile(io.BytesIO(data)).testzip()
    else:
        json.loads(data)
    path.with_suffix(".part").write_bytes(data)
    path.with_suffix(".part").replace(path)


def fixed(name):
    """Some geoBoundaries names are UTF-8 read as Latin-1 (RegiÃ³n): undone."""
    name = str(name)
    try:
        return name.encode("latin-1").decode("utf-8")
    except UnicodeError:
        return name


def _key(name):
    """Names compared without case, accents, punctuation or words such as 'Province' (geoBoundaries and ISO write them differently)."""
    text = "".join(c for c in unicodedata.normalize("NFKD", fixed(name).casefold().translate(LETTERS)) if not unicodedata.combining(c))
    text = "".join(c if c.isalnum() else " " for c in text)
    return " ".join(w for w in text.split() if w not in DROP_WORDS)


LETTERS = str.maketrans({"ł": "l", "ø": "o", "đ": "d", "ß": "ss", "æ": "ae", "œ": "oe", "ı": "i", "þ": "th", "ð": "d", "ħ": "h"})   # no accent to drop
DROP_WORDS = {"province", "provincia", "provinsi", "region", "regiao", "state", "estado", "oblast", "oblysy", "governorate", "muhafazat", "district",
              "department", "departement", "departamento", "county", "prefecture", "voivodeship", "wojewodztwo", "sheng", "shi", "autonomous", "zizhiqu",
              "special", "administrative", "municipality", "city", "capital", "autonome", "d", "of", "the", "de", "del", "la", "le", "and", "et", "y", "al", "el"}


# geoBoundaries ADM1 names that look like an ISO one but are another place (checked by hand: every match that is not by code or whole name is printed
# with --matches)
NOT_THE_SAME = {("AU", "Other Territories"), ("MG", "Atsinanana"), ("WS", "Gaga'ifomauga"), ("OM", "Ash Sharqiyah"), ("GR", "Thessalia-Central Greece"),
                ("MC", "Monaco")}


def matcher(kids):
    """A function: a name -> the ISO node of that name, or None. Whole name first, then a unique first word, then the closest name if it is close."""
    keys = [(_key(k["n"]), k) for k in kids]
    whole, first = {}, {}
    for key, k in keys:
        whole.setdefault(key, []).append(k)
        if key:
            first.setdefault(key.split()[0], []).append(k)

    def match(name, loose=True):
        key = _key(name)
        if len(whole.get(key, [])) == 1:
            return whole[key][0]
        if not loose:
            return None
        if key and len(first.get(key.split()[0], [])) == 1 and len(key.split()[0]) >= 4:
            return first[key.split()[0]][0]
        close = difflib.get_close_matches(key, [k for k, _ in keys], n=2, cutoff=0.8)
        return whole[close[0]][0] if len(close) == 1 and len(whole[close[0]]) == 1 else None
    return match


NE_NAMES = ("name_local", "gn_name", "gns_name", "name", "name_en", "woe_name", "name_alt")    # Natural Earth admin-1 names, local ones first
OVERLAP = 0.5                                                       # share of a geoBoundaries ADM1 unit that must lie in one Natural Earth unit


def natural_earth_units(states, country, by_code, match):
    """[(outline, ISO node)] of the country's Natural Earth admin-1 units: by code, else by one of their names (NE's codes are older than
    pycountry's in places: Poland PL-DS for PL-02)."""
    out = []
    for _, row in states[states.iso_a2 == country["c"]].iterrows():
        node = by_code.get(str(row.iso_3166_2).casefold())
        names = [n for f in NE_NAMES if isinstance(row.get(f), str) for n in row[f].split("|") if n.strip()]
        node = node or next((m for n in names if (m := match(n, loose=False))), None) or next((m for n in names if (m := match(n))), None)
        if node is not None and row.geometry is not None:
            out.append((row.geometry if row.geometry.is_valid else row.geometry.buffer(0), node))
    return out


def by_overlap(outline, units):
    """The ISO node of the Natural Earth unit most of the outline lies in, if that is more than OVERLAP of it."""
    if outline is None or outline.is_empty:
        return None
    outline = outline if outline.is_valid else outline.buffer(0)
    best = max(((outline.intersection(shape).area, node) for shape, node in units if shape.intersects(outline)), key=lambda x: x[0], default=None)
    return best[1] if best and best[0] > OVERLAP * outline.area else None


def add_counties(country, files, report, states=None):
    """Puts the country's geoBoundaries ADM2 units under its ISO subdivisions: geoBoundaries' own ADM1 unit is matched to an ISO one by code, by
    whole name, by where it lies (in Natural Earth's admin-1 units, which have ISO codes and names), else by a close name; each ADM2 unit goes to the
    ADM1 unit its inside point lies in. Left alone: countries whose ISO tree has two levels already (France), or none."""
    import geopandas as gpd
    kids = country.get("k", [])
    if not kids or any("k" in k for k in kids):
        return
    by_code = {k["c"].casefold(): k for k in kids}
    match = matcher(kids)
    adm1 = gpd.read_file(files["ADM1"])
    adm2 = gpd.read_file(files["ADM2"])
    if len(adm2) <= len(kids):                                      # no finer than ISO's own level
        report.append(f"{country['c']}: {len(adm2)} ADM2 units for {len(kids)} ISO ones, left out")
        return
    units = natural_earth_units(states, country, by_code, match) if states is not None else []
    iso_of = {}
    for i, row in adm1.iterrows():
        code = str(row.get("shapeISO") or "").casefold()
        how = "name"
        if (node := by_code.get(code) or match(row["shapeName"], loose=False)) is None:
            how = "overlap"
            if (node := by_overlap(row.geometry, units)) is None and (country["c"], fixed(row["shapeName"])) not in NOT_THE_SAME:
                how = "close name"
                node = match(row["shapeName"])
        iso_of[i] = node
        if MATCHES and node and how != "name":
            print(f"  {country['c']}: {fixed(row['shapeName'])!r} taken for {node['n']!r} by {how}")
    same = len({_key(k["n"]) for k in kids} & {_key(name) for name in adm2.shapeName})
    if same > len(kids) / 2 and sum(v is not None for v in iso_of.values()) < len(adm1) / 2:
        report.append(f"{country['c']}: {same} of {len(kids)} ISO units are ADM2 units, left out")   # ISO's level is geoBoundaries' ADM2 (Slovenia)
        return
    unmatched = [fixed(adm1.loc[i, "shapeName"]) for i, node in iso_of.items() if node is None]
    points = gpd.GeoDataFrame(geometry=adm2.geometry.representative_point(), crs=adm2.crs)
    hits = gpd.sjoin(points, adm1[["geometry"]], how="left", predicate="within")
    hits = hits[~hits.index.duplicated()]["index_right"]
    parts = {}
    for i, row in adm2.iterrows():
        j = hits.get(i)
        if j is None or j != j:                                     # inside no ADM1 unit (a coast simplified away): the nearest
            j = adm1.distance(points.geometry[i]).idxmin()
        if (node := iso_of.get(j)) is not None:
            parts.setdefault(id(node), []).append({"n": fixed(row["shapeName"]), "t": COUNTY})
    placed = sum(map(len, parts.values()))
    if unmatched:
        report.append(f"{country['c']}: {placed} of {len(adm2)} placed" + (", country left out" if placed < ENOUGH * len(adm2) else "")
                      + "; unmatched ADM1 units: " + ", ".join(unmatched[:8]) + (" ..." if len(unmatched) > 8 else ""))
    if placed < ENOUGH * len(adm2):                                 # counties in some states and not in others: none
        return
    for k in kids:
        if (mine := parts.get(id(k))) and not (len(mine) == 1 and _key(mine[0]["n"]) == _key(k["n"])):   # one part, the same place: none
            k["k"] = sorted(mine, key=lambda n: n["n"])
    return placed


ENOUGH = 0.8                                                        # share of a country's ADM2 units that must find their ISO unit


def tree(countries_zip, cache=None):
    where = places(countries_zip)
    gb = geoboundaries(cache) if cache else {}
    states = pyogrio.read_dataframe(natural_earth_states(cache), columns=["iso_a2", "iso_3166_2", *NE_NAMES]) if cache else None
    report = []
    continents = {}
    missing = []
    for c in pycountry.countries:
        if c.alpha_2 not in where:
            missing.append(f"{c.alpha_2} {c.name}")
            continue
        continent = where[c.alpha_2][0]
        name = COMMON.get(c.alpha_2) or getattr(c, "common_name", None) or c.name
        node = {"c": c.alpha_2, "n": name, "t": "Country"}
        if (kids := subdivisions(c.alpha_2)):
            node["k"] = kids
            if c.alpha_3 in gb:
                add_counties(node, gb[c.alpha_3], report, states)
        continents.setdefault(continent, []).append(node)
    if missing:
        sys.exit("No continent for: " + ", ".join(missing) + ". Add them to NOT_IN_NATURAL_EARTH.")
    print("\n".join(report))
    return [{"n": continent, "k": sorted(countries, key=lambda n: n["n"])} for continent, countries in sorted(continents.items())]


MATCHES = False


def main():
    global MATCHES
    args = [a for a in sys.argv[1:] if a != "--matches"]
    MATCHES = len(args) < len(sys.argv) - 1
    if len(args) not in (1, 2):
        sys.exit(__doc__)
    warnings.filterwarnings("ignore", "Geometry is in a geographic CRS")
    countries, cache = (args + [None])[:2]
    out = {"about": f"ISO 3166 from pycountry {version('pycountry')}; continents from Natural Earth {Path(countries).name}"
                    + ("; counties and districts from geoBoundaries gbOpen ADM2 (Runfola et al. 2020, PLoS ONE 15(4): e0231866; licences per country "
                       f"as geoBoundaries lists them, names only kept here), matched to ISO with Natural Earth {NE_STATES.rsplit('/', 1)[1]}" if cache else "")
                    + ". Made by tools/make_world_regions.py: n name, c code (ISO only), t type, k parts.",
           "world": tree(countries, cache)}
    path = ROOT / "configs" / "world_regions.json"
    path.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    count = lambda nodes: sum(1 + count(n.get("k", [])) for n in nodes)
    print(f"{path}: {count(out['world'])} entries, {path.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
