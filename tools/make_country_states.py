"""Makes configs/country_states.json: what the recipe for states and provinces (tiler/ui/country_states.py) needs to know of each first-level part of the
countries of Europe, North and South America (configs/countries.json), read from GADM 4.1's level 1 (one small GeoJSON per country), or its level 2 where
that is what ISO has (LEVEL_2).

Per state: which GADM units it is (GID_1; several where GADM still has older, smaller ones: Norway), its extent in degrees, a box that leaves out far-off
parts (Easter Island), whether it has a coast and whether glaciers are near. ISO 3166-2 has the names and codes (configs/world_regions.json). GADM's units
are matched to them by hand (HAND), by GADM's own ISO code, by name, else by the closest name left; the last kind is printed, to be checked by eye.
A place whose parts all have a match (Ireland's provinces, the Dominican Republic's regions) is their sum. Countries whose GADM units are another kind
of thing than ISO's are left out (LEFT_OUT), and so is what finds no match: it is printed.

Run: python tools/make_country_states.py <folder with gadm41_XXX_1.json.zip, _2 for LEVEL_2> <CNTR_RG_01M_2024_4326.gpkg>
(https://geodata.ucdavis.edu/gadm/gadm4.1/json/gadm41_MEX_1.json.zip and so on; the GISCO file as in make_countries.py)
Needs pycountry (requirements-tools.txt)."""
import concurrent.futures as cf
import difflib
import json
import re
import sys
import time
import warnings
from pathlib import Path

import geopandas as gpd
import numpy as np
import pycountry
import shapely

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]
from make_countries import FAR_KM, PAD_DEG, clusters, laea               # noqa: E402
from make_world_regions import _key                                       # noqa: E402
from tiler.core import glacier_catalog, projection                        # noqa: E402
from tiler.core.prep_tools import polys_only                              # noqa: E402

LEFT_OUT = {"US": "own recipe", "LV": "GADM has regions and the districts of before 2009, ISO municipalities"}
LEVEL_2 = {"FI", "GR", "LU", "MT", "SI"}          # GADM's first level is another division there
# ISO code: GADM units, by number (3 = MEX.3_1) or by whole GID_1
HAND = {
    "BY": {"BY-BR": "Brest", "BY-HO": "Gomel", "BY-HR": "Grodno", "BY-MA": "Mogilev", "BY-VI": "Vitebsk"},      # and Minsk, twice: below
    "BE": {"BE-BRU": "Bruxelles", "BE-VLG": "Vlaanderen", "BE-WAL": "Wallonie"},
    "CZ": {"CZ-10": "Prague"},
    "CU": {"CU-03": "CiudaddelaHabana"},
    "DO": {"DO-07": "LaEstrelleta", "DO-08": "ElSeybo", "DO-19": "Salcedo"},
    "ES": {"ES-CT": "Cataluña", "ES-IB": "IslasBaleares", "ES-AS": "PrincipadodeAsturias", "ES-MC": "RegióndeMurcia", "ES-MD": "ComunidaddeMadrid",
           "ES-NC": "ComunidadForaldeNavarra", "ES-VC": "ComunidadValenciana"},
    "FI": {"FI-02": "SouthKarelia", "FI-03": "SouthernOstrobothnia", "FI-04": "SouthernSavonia", "FI-05": "Kainuu", "FI-06": "TavastiaProper",
           "FI-07": "CentralOstrobothnia", "FI-08": "CentralFinland", "FI-09": "Kymenlaakso", "FI-10": "Lapland", "FI-11": "Pirkanmaa", "FI-12": "Ostrobothnia",
           "FI-13": "NorthKarelia", "FI-14": "NorthernOstrobothnia", "FI-15": "NorthSavonia", "FI-16": ["FIN.1.3_1", "FIN.4.3_1", "FIN.5.5_1"], "FI-17": "Satakunta",
           "FI-18": ["Uusimaa", "EasternUusimaa"], "FI-19": "FinlandProper"},
    "GB": {"GB-ENG": [1], "GB-SCT": [3, "NA"]},                            # NA: the north of Shetland, a unit without a name
    "GD": {"GD-10": "Carriacou"},
    "GR": {"GR-69": "Athos", "GR-A": "EastMacedoniaandThrace", "GR-B": "CentralMacedonia", "GR-C": "WestMacedonia", "GR-D": "Epirus", "GR-E": "Thessaly",
           "GR-F": "IonianIslands", "GR-G": "WestGreece", "GR-H": "CentralGreece", "GR-I": "Attica", "GR-J": "Peloponnese", "GR-K": "NorthAegean",
           "GR-L": "SouthAegean", "GR-M": "Crete"},
    "MT": {"MT-09": "Il-Furjana", "MT-27": "Wiedil-Għajn", "MT-39": "RaħalĠdid", "MT-45": "Il-BeltVictoria", "MT-46": "Ir-Rabat", "MT-48": "SanĠiljan",
           "MT-49": "SanĠwann", "MT-50": "SanLawrenz", "MT-51": "SanPawlil-Baħar", "MT-53": "SantaLuċija", "MT-65": "Iż-Żebbuġ", "MT-66": "Ħaż-Żebbuġ"},
    "SI": {"SI-116": "SvetiJurij"},
    "IT": {"IT-75": "Apulia", "IT-82": "Sicily"},
    "MD": {"MD-SN": "Transnistria", "MD-GA": "Găgăuzia"},
    "MX": {"MX-CMX": "DistritoFederal", "MX-MEX": "México"},
    "NL": {"NL-ZH": [14]},
    "NO": {"NO-42": ["Aust-Agder", "Vest-Agder"], "NO-34": ["Hedmark", "Oppland"], "NO-54": ["Troms", "Finnmark"], "NO-50": ["Nord-Trøndelag", "Sør-Trøndelag"],
           "NO-38": ["Vestfold", "Telemark"], "NO-46": ["Hordaland", "SognogFjordane"], "NO-30": ["Akershus", "Buskerud", "Ãstfold"]},
    "PE": {"PE-LMA": "LimaProvince"},
    "PT": {"PT-20": "Azores", "PT-30": "Madeira"},
    "RU": {"RU-AL": "Gorno-Altay", "RU-ALT": "Altay", "RU-MOW": "MoscowCity", "RU-MOS": "Moskva", "RU-SE": "NorthOssetia", "RU-SPE": "CityofSt.Petersburg",
           "RU-SA": "Sakha", "RU-SAK": "Sakhalin", "RU-TY": "Tuva", "RU-TYU": "Tyumen'", "RU-CE": "Chechnya", "RU-CU": "Chuvash", "RU-ORL": "Orel",
           "RU-ORE": "Orenburg", "RU-ZAB": "Zabaykal'ye", "RU-PRI": "Primor'ye", "RU-YEV": "Yevrey", "RU-YAN": "Yamal-Nenets", "RU-NEN": "Nenets", "RU-AD": "Adygey",
           "RU-BU": "Buryat", "RU-CHU": "Chukot", "RU-IN": "Ingush", "RU-KL": "Kalmyk", "RU-KK": "Khakass", "RU-KO": "Komi", "RU-ME": "Mariy-El",
           "RU-PER": "Perm'", "RU-UD": "Udmurt"},
    "UA": {"UA-30": "KievCity", "UA-32": ["Kiev", "?"], "UA-43": "Crimea", "UA-51": "Odessa"},
    "VE": {"VE-X": "Vargas"},
    "NI": {"NI-AN": "AtlánticoNorte", "NI-AS": "AtlánticoSur"},
    "CL": {"CL-RM": "SantiagoMetropolitan", "CL-MA": "MagallanesyAntárticaChilena"},
    "PA": {"PA-KY": "KunaYala"},
}
# Units that are no place of today's: two in one; what is left of an old province
NO_PLACE = {("ES", "CeutayMelilla"), ("CU", "LaHabana"),
            # Slovenia's municipalities that others have split off from since (SI-194 to SI-213): their outlines are too big
            *(("SI", n) for n in ("Litija", "GornjaRadgona", "Gorišnica", "Krško", "SlovenskaBistrica", "Trebnje", "NovaGorica", "Ormož", "NovoMesto", "Lenart",
                                  "Bled", "Vrhnika", "Mozirje", "Koper"))}
KINDS = re.compile(r"\b(okrug|kraj|kray|oblast'?|respublika|zupanija|lan|apskritis|avtonomnyy|avtonomnaya|rajono|savivaldybe)\b")
CLOSE = 0.55                          # names at least this alike, if both have no better one
WATER = {"waterbody", "water body", "lake"}


def spaced(name):
    """GADM's GeoJSON names have lost their spaces: BajaCalifornia."""
    return re.sub(r"(?<=[^\W\d_A-Z])(?=[A-ZÁÉÍÓÚÑÅÄÖØÎ])", " ", str(name))


def flat(name):
    return KINDS.sub(" ", _key(re.sub(r"\[.*?\]|\(.*?\)|†", " ", spaced(name)))).replace(" ", "")


def clean(name):
    """ISO's name as a project can be called: without [SE-10], † and the like."""
    return re.sub(r"\s+", " ", re.sub(r"\[.*?\]|\(.*?\)|†", " ", name)).strip()


def match(code, g, places, first):
    """{ISO code: rows of g}, what to tell. places: [ISO node], the country's subdivisions of every level;
    first: codes of the first level, which goes before the towns and counties below it (Olomouc the region, not the town)."""
    names, told = {p["c"]: p["n"] for p in places}, []
    got, used = {}, set()

    def take(iso, rows):
        got[iso] = rows
        used.update(rows)
    for iso, units in HAND.get(code, {}).items():
        rows = []
        for u in units if isinstance(units, list) else [units]:
            hit = [i for i, r in enumerate(g.itertuples()) if (r.GID_1.split(".")[-1].split("_")[0] == str(u) if isinstance(u, int) else u in (r.NAME_1, r.GID_1))
                   and i not in used and i not in rows]
            if u == "NA":
                hit = [i for i in hit if g.GID_1.iloc[i] == "NA"]
            if len(hit) > 1:                                         # Minsk and Minsk: said, never guessed
                raise SystemExit(f"{code}: {len(hit)} units called {u}")
            if not hit:
                raise SystemExit(f"{code}: no unit {u}")
            rows += hit
        take(iso, rows)
    if code == "BY":                                                # two units called Minsk: the city is the small one
        small, big = sorted((i for i, r in enumerate(g.itertuples()) if r.NAME_1 == "Minsk"), key=lambda i: g.geometry.iloc[i].area)
        take("BY-HM", [small])
        take("BY-MI", [big])
    left = lambda: [i for i in range(len(g)) if i not in used and str(g.ENGTYPE_1.iloc[i]).casefold() not in WATER and g.GID_1.iloc[i] not in ("NA", "?")
                    and (code, g.NAME_1.iloc[i]) not in NO_PLACE]
    for i in left():
        iso = g.ISO_1.iloc[i]
        if iso in names and iso not in got:
            take(iso, [i])
            a, b = flat(g.NAME_1.iloc[i]), flat(names[iso])
            if g.NAME_1.iloc[i] != "NA" and difflib.SequenceMatcher(None, a, b).ratio() < 0.75:
                told.append(f"  by code, names differ: {g.NAME_1.iloc[i]} = {iso} {names[iso]}")
    def by_name(codes):
        for i in left():
            same = [c for c in codes if c not in got and flat(names[c]) == flat(g.NAME_1.iloc[i])]
            if same:
                take(same[0], [i])
    by_name(first)
    while True:                                                     # the closest pair of those left, one after the other
        pairs = [(difflib.SequenceMatcher(None, flat(g.NAME_1.iloc[i]), flat(names[c])).ratio(), i, c) for i in left() for c in first if c not in got]
        best = max(pairs, default=(0, 0, ""))
        if best[0] < CLOSE:
            break
        take(best[2], [best[1]])
        told.append(f"  close name ({best[0]:.2f}): {g.NAME_1.iloc[best[1]]} = {best[2]} {names[best[2]]}")
    by_name(names)
    for i in left():                                                # below the first level (the Dominican Republic): only nearly the same name
        near = max(((difflib.SequenceMatcher(None, flat(g.NAME_1.iloc[i]), flat(n)).ratio(), c) for c, n in names.items() if c not in got), default=(0, ""))
        if near[0] >= 0.9:
            take(near[1], [i])
            told.append(f"  close name ({near[0]:.2f}): {g.NAME_1.iloc[i]} = {near[1]} {names[near[1]]}")
    for i in left():
        told.append(f"  GADM unit without a match: {g.NAME_1.iloc[i]}")
    return got, told


def aligned(bounds):
    """One extent around several, across 180 degrees if that is shorter (west then < -180)."""
    def around(bs):
        return min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs)
    plain, east = around(bounds), around([(b[0] + 360, b[1], b[2] + 360, b[3]) if b[0] + b[2] < 0 else b for b in bounds])
    return plain if plain[2] - plain[0] <= east[2] - east[0] else (east[0] - 360, east[1], east[2] - 360, east[3])


def country(job):
    code, node, ids, path, world = job
    warnings.filterwarnings("ignore")
    g = gpd.read_file(path)
    if code in LEVEL_2:
        g = g.drop(columns=[c for c in g.columns if c.endswith("_1")]).rename(columns=lambda c: c.removesuffix("_2") + "_1" if c.endswith("_2") else c).assign(ISO_1="NA")
    g["geometry"] = shapely.make_valid(g.geometry.values)
    first = node["k"]
    places = first + [x for k in first for x in k.get("k", []) if "c" in x]
    got, told = match(code, g, places, [k["c"] for k in first])
    for k in first:                                                 # the sum of its parts
        parts = [x["c"] for x in k.get("k", []) if "c" in x]
        if k["c"] not in got and parts and all(p in got for p in parts):
            got[k["c"]] = [i for p in parts for i in got[p]]
            told.append(f"  sum of its {len(parts)} parts: {k['c']} {k['n']}")
    told += [f"  ISO place without a match: {k['c']} {k['n']}" for k in first if k["c"] not in got]
    x0, y0, x1, y1 = g.total_bounds
    near = gpd.read_file(world, bbox=(x0 - 1, y0 - 1, x1 + 1, y1 + 1))
    near = shapely.make_valid(near[~near.CNTR_ID.isin(ids)].geometry.values)
    states = {}
    for p in places:
        if p["c"] not in got:
            continue
        rows = got[p["c"]]
        geom = polys_only(shapely.union_all(g.geometry.values[rows]))
        crs = laea(geom)
        to = lambda shapes: gpd.GeoSeries(shapes, crs=4326).to_crs(crs)
        pieces = list(shapely.get_parts(geom))                      # their extent is read in degrees as they are: reprojected ones break at 180
        shapes = [polys_only(q) for q in to(pieces).make_valid()]
        place = {id(q): k for k, q in enumerate(shapes)}
        groups = clusters(shapes, FAR_KM * 1000)
        whole, kept = shapely.union_all(shapes), polys_only(shapely.union_all(groups[0]))
        bounds = projection.lonlat_bounds(gpd.GeoDataFrame(geometry=[pieces[place[id(q)]] for q in groups[0]], crs=4326))
        digits = 2 if max(bounds[2] - bounds[0], bounds[3] - bounds[1]) > 0.5 else 4       # Malta's Ta' Xbiex is 0.01 degrees wide
        state = {"n": clean(p["n"]), "g": [g.GID_1.iloc[i] for i in rows], "b": [round(v, digits) for v in bounds]}
        if len(groups) > 1:
            state["box"] = [round(bounds[0] - PAD_DEG, 3), round(bounds[1] - PAD_DEG, 3), round(bounds[2] + PAD_DEG, 3), round(bounds[3] + PAD_DEG, 3)]
            told.append(f"  {p['c']} {p['n']}: far-off parts left out, {1 - kept.area / whole.area:.2%} of it")
        # a coast: more than 2% of its outline is further than 3 km from other land (GADM and GISCO draw the same border differently)
        window = shapely.box(*geom.bounds).buffer(0.2)
        rest = g.geometry.values[[i for i in range(len(g)) if i not in rows]]
        others = shapely.get_parts([s for some in (near, rest) for s in shapely.clip_by_rect(some[shapely.intersects(some, window)], *window.bounds) if not s.is_empty])
        edge = shapely.MultiLineString([shapely.LineString(q.exterior) for q in shapely.get_parts(kept)])
        points = shapely.points(shapely.get_coordinates(shapely.segmentize(edge, max(1000.0, edge.length / 5000))))
        rim = shapely.get_coordinates(shapely.segmentize(to(others).boundary.values, 1000.0)) if len(others) else np.empty((0, 2))
        beside = np.unique(shapely.STRtree(shapely.points(rim)).query(points, predicate="dwithin", distance=3000)[0]) if len(rim) else []
        state["coast"] = bool(len(beside) < 0.98 * len(points))
        if glacier_catalog.country_has_any(code):
            land = shapely.MultiPolygon([r for q in groups[0] for r in shapely.get_parts(pieces[place[id(q)]]) if r.geom_type == "Polygon"])
            x, y = (v.ravel() for v in np.meshgrid(*(np.arange(land.bounds[k], land.bounds[k + 2], 0.2) for k in (0, 1))))
            inside = shapely.contains_xy(land, x, y)
            lon, lat = np.concatenate([shapely.get_coordinates(land), np.column_stack([x[inside], y[inside]])]).T
            state["ice"] = bool(glacier_catalog.any_ice(lon, lat))
        states[p["c"]] = state
    used = {i for rows in got.values() for i in rows}
    water = [g.GID_1.iloc[i] for i in range(len(g)) if i not in used and (str(g.ENGTYPE_1.iloc[i]).casefold() in WATER or g.GID_1.iloc[i] in ("NA", "?"))]
    return code, {"file": Path(path).name, "bytes": Path(path).stat().st_size, **({"level": 2} if code in LEVEL_2 else {}), **({"water": water} if water else {}), "states": states}, told


def tried(job):
    start = time.time()
    try:
        code, made, told = country(job)
        return code, made, told + ([f"  ({time.time() - start:.0f} s)"] if time.time() - start > 15 else [])
    except (Exception, SystemExit) as e:
        return job[0], None, [f"  FAILED: {type(e).__name__} {e}"]


def main(folder, world):
    sys.stdout.reconfigure(encoding="utf-8")
    countries = json.loads((ROOT / "configs" / "countries.json").read_text(encoding="utf-8"))["countries"]
    tree = {n["c"]: n for c in json.loads((ROOT / "configs" / "world_regions.json").read_text(encoding="utf-8"))["world"] for n in c["k"]}
    jobs = []
    for code, c in countries.items():
        path = Path(folder) / f"gadm41_{pycountry.countries.get(alpha_2=code).alpha_3}_{2 if code in LEVEL_2 else 1}.json.zip"
        node = {**tree[code], "k": [k for k in tree[code].get("k", []) if "c" in k]}
        if not node["k"] or code in LEFT_OUT or not path.exists():
            if node["k"]:
                print(f"{code} {c['n']}: left out, {LEFT_OUT.get(code, 'no GADM file')}")
            continue
        jobs.append((code, node, c["ids"], str(path), str(world)))
    order = [j[0] for j in jobs]
    jobs.sort(key=lambda j: -Path(j[3]).stat().st_size)              # the long ones first
    with cf.ProcessPoolExecutor(8) as ex:
        done = {code: (made, told) for code, made, told in ex.map(tried, jobs)}
    lines = []
    for code in order:
        made, told = done[code]
        if made is None:
            sys.exit(f"{code}: nothing written\n" + "\n".join(t for m, ts in done.values() if m is None for t in ts))
        print(f"{code} {countries[code]['n']}: {len(made['states'])}")
        print("\n".join(told) + "\n" if told else "", end="")
        if made["states"]:
            head = json.dumps({k: v for k, v in made.items() if k != "states"}, ensure_ascii=False)[:-1]
            lines.append(f'"{code}": {head}, "states": {{\n'
                         + ",\n".join(f"{json.dumps(k)}: {json.dumps(v, ensure_ascii=False, separators=(',', ':'))}" for k, v in made["states"].items()) + "}}")
    about = "made by tools/make_country_states.py from GADM 4.1, GISCO CNTR_RG_01M_2024_4326.gpkg and configs/world_regions.json"
    path = ROOT / "configs" / "country_states.json"
    path.write_text(f'{{"about": {json.dumps(about)},\n"countries": {{\n' + ",\n".join(lines) + "}}\n", encoding="utf-8", newline="\n")
    data = json.loads(path.read_text(encoding="utf-8"))["countries"]
    print(f"{sum(len(c['states']) for c in data.values())} states of {len(data)} countries, {path.stat().st_size:,} bytes")


if __name__ == "__main__":
    main(*sys.argv[1:3])
