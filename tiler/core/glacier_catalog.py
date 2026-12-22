"""Where glacier outlines can be downloaded for a map (see plan()), for the node Glacier Data.

Providers:
- rgi6: the Randolph Glacier Inventory 6.0, worldwide, one zip of polygons per region, from the open mirror of the OGGM project (University of Bremen):
  the inventory's own site no longer hands it out. Outlines from around 2000. Without the ice sheets of Greenland and Antarctica;
- rgi7: version 7.0 of the same. Only from NSIDC's old server, which wants an Earthdata user name and password (it sends a token on to the sign-in
  page, which takes none), so it is only used when picked;
- alaska: NSIDC's glacier outlines of Alaska, every second year from 1986 to 2020, with or without the ice under rock debris; from NSIDC's open server;
- west_24k: a finer inventory of eight western US states, downloaded by hand;
- gimp: GIMP's 2020 ice mask of Greenland, ice sheet included (gimp.py), in the cell size the print needs;
- land_cover: the snow and ice class of the land cover that Land Cover Data would pick (the same files). Coarser, and lasting snow counts, too.

Automatic: where all the map's ice is Greenland's gimp if its files are there or can be downloaded, else land_cover. alaska where all the map's glaciers
are in Alaska; west_24k likewise in the West, if its file is there already (a program can't get it); else rgi6.

The year: "latest" (the default) = the provider's most recent. rgi6, rgi7 and west_24k have one edition of mixed dates and no years.

Where there are glaciers at all is known beforehand (configs/glaciers.json, made by tools/make_glaciers.py): only the regions with some on the map
are downloaded, and a map without any gets an empty plan.

The area is given as points in longitude and latitude, as for the heights (dem_catalog.area_points)."""
import json
from functools import cache
from pathlib import Path

import numpy as np
import shapely

from tiler.core import accounts, cover_catalog, fetch, gimp, us_states
from tiler.core.dem_catalog import Tile, at, sizes

VERSION = 1                        # of the rule and the providers: a new one puts plans out of date
ROOT = Path(__file__).resolve().parents[2]
ABOUT = {"rgi6": "worldwide, about 2000, no ice sheets", "rgi7": "the same, newer; Earthdata user name and password", "alaska": "Alaska, 1986-2020",
         "west_24k": "WA OR CA ID MT WY CO NV, by hand", "gimp": "Greenland with its ice sheet", "land_cover": "snow and ice class, coarser"}
PROVIDERS = ("automatic", *ABOUT)
LATEST = cover_catalog.LATEST
ALASKA_YEARS = tuple(range(1986, 2021, 2))
YEARS = {"alaska": ALASKA_YEARS, "gimp": (2020,)}                  # land_cover has those of its providers
ALL_YEARS = tuple(sorted({*ALASKA_YEARS, *(y for k in cover_catalog.AUTOMATIC for y in cover_catalog.YEARS[k])}, reverse=True))
COVERED = 0.98                     # an inventory of one area is taken when this share of the points is in it
ICE_CLASSES = {"nlcd": [12], "nlcd_hawaii": [12], "nlcd_alaska": [12], "nrcan": [19], "worldcover": [70]}     # per land cover provider

RGI6_URL = "https://cluster.klima.uni-bremen.de/~oggm/rgi/www.glims.org/RGI/rgi60_files/{}_rgi60_{}.zip"
RGI7_URL = "https://daacdata.apps.nsidc.org/pub/DATASETS/nsidc0770_rgi_v7/regional_files/RGI2000-v7.0-G/RGI2000-v7.0-G-{}_{}.zip"
REGIONS = {                        # number: (name in version 6's files, in version 7's)
    "01": ("Alaska", "alaska"), "02": ("WesternCanadaUS", "western_canada_usa"), "03": ("ArcticCanadaNorth", "arctic_canada_north"),
    "04": ("ArcticCanadaSouth", "arctic_canada_south"), "05": ("GreenlandPeriphery", "greenland_periphery"), "06": ("Iceland", "iceland"),
    "07": ("Svalbard", "svalbard_jan_mayen"), "08": ("Scandinavia", "scandinavia"), "09": ("RussianArctic", "russian_arctic"),
    "10": ("NorthAsia", "north_asia"), "11": ("CentralEurope", "central_europe"), "12": ("CaucasusMiddleEast", "caucasus_middle_east"),
    "13": ("CentralAsia", "central_asia"), "14": ("SouthAsiaWest", "south_asia_west"), "15": ("SouthAsiaEast", "south_asia_east"),
    "16": ("LowLatitudes", "low_latitudes"), "17": ("SouthernAndes", "southern_andes"), "18": ("NewZealand", "new_zealand"),
    "19": ("AntarcticSubantarctic", "subantarctic_antarctic_islands")}
RGI6 = {"name": "rgi6", "label": "Randolph Glacier Inventory 6.0", "folder": "ice/rgi_6.0/",
        "info": {"what": "Randolph Glacier Inventory (RGI) 6.0: glacier outlines worldwide, mostly from around 2000, one shapefile per region",
                 "page": "https://cluster.klima.uni-bremen.de/~oggm/rgi/www.glims.org/RGI/rgi60_files/", "licence": "CC BY 4.0",
                 "cite": "RGI Consortium (2017). Randolph Glacier Inventory - A Dataset of Global Glacier Outlines, Version 6. NSIDC: National Snow and Ice Data "
                         "Center. https://doi.org/10.7265/4m1f-gd79"}}
RGI7 = {"name": "rgi7", "label": "Randolph Glacier Inventory 7.0", "folder": "ice/rgi_7.0/",
        "info": {"what": "Randolph Glacier Inventory (RGI) 7.0, glacier product: outlines worldwide from around 2000, one shapefile per region",
                 "page": "https://nsidc.org/data/nsidc-0770/versions/7", "licence": "CC BY 4.0", "login": "NASA Earthdata", "signin": "password",
                 "cite": "RGI 7.0 Consortium (2023). Randolph Glacier Inventory - A Dataset of Global Glacier Outlines, Version 7.0. NSIDC: National Snow and Ice "
                         "Data Center. https://doi.org/10.5067/f6jmovy5navz"}}


def _by_hand(name, label, entry):
    """A source from its entry in a SOURCES.md, and its files with their bytes."""
    ds = fetch.parse(entry)[0]
    folder = ds.path if ds.path.endswith("/") else ds.path.rsplit("/", 1)[0] + "/"
    return ({"name": name, "label": label, "folder": folder, "info": {k: v for k, v in ds.info.items() if k not in ("size", "sha256", "used by")}},
            [(f.path, f.about_size) for f in ds.files])


def alaska(year, debris=True):
    """NSIDC's outlines of one year: the source, and the four files of its shapefile."""
    kind = "overall_glacier_covered_area" if debris else "debris_free_area"
    folder = f"ice/alaska_glaciers_{year}/"
    source = {"name": f"alaska_{year}" + ("" if debris else "_debris_free"), "label": f"Glacier outlines of Alaska {year}" + ("" if debris else ", debris-free ice"),
              "folder": folder, "info": {
                  "what": f"Glacier covered area of Alaska {year} (from Landsat), {'with' if debris else 'without'} the ice under rock debris; one shapefile in four files",
                  "page": us_states.ALASKA_ICE_PAGE, "cite": us_states.ALASKA_ICE_CITE}}
    return source, [f"{folder}AK_{year}_{kind}.{end}" for end in ("shp", "shx", "dbf", "prj")]


def alaska_url(path):
    return f"{us_states.ALASKA_ICE_URL}/{'debris_free_area' if 'debris_free' in path else 'overall_area'}/{path.rsplit('/', 1)[1]}"


BY_HAND = {"west_24k": ("west", *_by_hand("west_24k", "Glaciers of the American West, 1 : 24,000", us_states.WEST_ICE_ENTRY))}                 # key: area, source, files


@cache
def _data():
    return json.loads((ROOT / "configs" / "glaciers.json").read_text(encoding="utf-8"))


@cache
def _codes():
    """{region: sorted numbers of its cells}; a cell's number: row x columns + column."""
    d = _data()
    width = round(360 / d["cell"])
    return {r: np.unique(np.concatenate([np.arange(row * width + a, row * width + b + 1) for row, a, b in runs])) for r, runs in d["cells"].items()}, d["cell"], width


@cache
def _area(name):
    g = shapely.from_geojson(json.dumps(_data()["areas"][name]))
    shapely.prepare(g)
    return g


def country_has_any(code):
    """Does this country (a key of configs/countries.json) have glaciers worth a layer?"""
    return code in _data()["countries"]


def near(lon, lat):
    """{RGI region: [point] -> a glacier of it can reach the cell the point is in}, only the regions with any."""
    codes, cell, width = _codes()
    lon, lat = np.asarray(lon, float), np.asarray(lat, float)
    mine = np.floor((lat + 90) / cell).astype(int) * width + np.floor((lon + 180) / cell).astype(int) % width
    found = {r: np.isin(mine, c) for r, c in codes.items()}
    return {r: hit for r, hit in found.items() if hit.any()}


def inside(area, lon, lat):
    """Share of the points in an area: greenland, alaska or west."""
    lon = (np.asarray(lon, float) + 180) % 360 - 180
    return float(shapely.contains_xy(_area(area), lon, np.asarray(lat, float)).mean()) if len(lon) else 0.0


def any_ice(lon, lat):
    """Is there a glacier near these points, or are some of them in Greenland, whose ice sheet is in no list of glaciers?"""
    return bool(near(lon, lat)) or inside("greenland", lon, lat) > 0


def gimp_files(mask_cell):
    """The ice mask's files in the coarsest cells no coarser than mask_cell (m), else the finest."""
    cell = next((c for c in gimp.CELLS if mask_cell is None or c <= mask_cell * 1.001), gimp.CELLS[-1])
    return cell, gimp.files("Ice", cell)


def year_of(key, year):
    """The year to use of a provider: its most recent for "latest"; None if it hasn't the one asked for."""
    if year in (None, LATEST):
        return max(YEARS[key], default=None) if key in YEARS else None
    return int(year) if int(year) in YEARS.get(key, ()) else None


def year_problem(key, year):
    """Why this provider can't be used for this year, "" if it can (land_cover: known once its own provider is)."""
    if year in (None, LATEST) or key in ("automatic", "land_cover") or year_of(key, year):
        return ""
    ys = YEARS.get(key)
    return f"{key} has no {year}: " + (f"{min(ys)} to {max(ys)}, every second year" if key == "alaska" else ", ".join(map(str, ys)) if ys else "one edition only, set Year to latest")


def all_greenland(lon, lat):
    """Is all the ice of this map Greenland's? The coarse outline misses points on its coast, so not by them, but by glaciers elsewhere."""
    lon, lat = np.asarray(lon, float), np.asarray(lat, float)
    there = shapely.contains_xy(_area("greenland"), (lon + 180) % 360 - 180, lat)
    others = [hit & ~there for r, hit in near(lon, lat).items() if r != "05"]
    return bool(there.any()) and (not others or np.any(others, axis=0).mean() <= 1 - COVERED)


def choose(which, lon, lat, mask_cell=None, have=lambda path: False, say=print, year=LATEST):
    """The provider for a map. have: is this file in the shared folder already?"""
    if which != "automatic":
        return which
    if all_greenland(lon, lat):
        if year_problem("gimp", year):
            return "land_cover"
        if accounts.usable(accounts.ACCOUNTS["earthdata"]) or all(map(have, gimp_files(mask_cell)[1])):
            return "gimp"
        say("  Greenland: GIMP's ice mask is better, but needs a NASA Earthdata token or login (App settings, Logins). Land cover's ice instead")
        return "land_cover"
    regions = near(lon, lat)
    if regions:
        icy = np.any(list(regions.values()), axis=0)
        if inside("alaska", np.asarray(lon)[icy], np.asarray(lat)[icy]) >= COVERED:
            return "alaska"
        for key, (area, source, files) in BY_HAND.items():
            if inside(area, np.asarray(lon)[icy], np.asarray(lat)[icy]) >= COVERED:
                if all(have(path) for path, _ in files):
                    return key
                say(f"  {source['label']} has finer outlines, but has to be downloaded by hand: pick Provider {key} to use it")
    return "rgi6"


def plan(points, which="automatic", say=print, mask_cell=None, have=lambda path: False, year=LATEST, debris=True):
    """What to download for an area: a dict for the plan file, shaped like the other plans (sources, tiles, warnings), plus `values`: the raster
    values that are ice, None for polygons. No tiles: no glaciers on this map. mask_cell: what a raster is traced on (m).
    debris: Alaska's ice under rock debris, too."""
    lon, lat = map(np.asarray, points)
    key = choose(which, lon, lat, mask_cell, have, say, year)
    if (why := year_problem(key, year)) and (which != "automatic" or near(lon, lat)):
        raise SystemExit(f"Glacier Data: {why}")
    warnings, values, found_year = [], None, year_of(key, year)

    def result(source, tiles):
        return {"version": VERSION, "provider": key, "year": found_year, "values": values, "sources": [source] if tiles else [], "warnings": warnings,
                "tiles": [{"path": t.path, "url": t.url, "size": t.size, "source": source["name"], **({"window": list(t.window)} if t.window else {}),
                           **({"around": list(t.around)} if t.around else {})} for t in tiles]}

    if key in ("rgi6", "rgi7"):
        regions = sorted(near(lon, lat))
        source = RGI6 if key == "rgi6" else RGI7
        if inside("greenland", lon, lat) > 1 - COVERED or (lat < -60).any():
            warnings.append("RGI leaves out the ice sheets of Greenland and Antarctica: only the glaciers around them are drawn")
        if not regions:
            say("  no glaciers in or near this map")
            return result(source, [])
        say(f"  {source['label']}: {', '.join(f'{r} {REGIONS[r][0]}' for r in regions)}")
        urls = {r: at(RGI6_URL.format(r, REGIONS[r][0]) if key == "rgi6" else RGI7_URL.format(r, REGIONS[r][1])) for r in regions}
        found = sizes(list(urls.values()), say) if key == "rgi6" else dict.fromkeys(urls.values())      # version 7's server tells nobody without a login
        if gone := [u for u in urls.values() if u not in found]:
            raise SystemExit(f"Glacier Data: not there any more: {', '.join(gone)}. Pick another provider")
        return result(source, [Tile(source["folder"] + u.rsplit("/", 1)[1], u, found[u]) for u in urls.values()])

    if key == "land_cover":
        p = cover_catalog.choose("automatic", lon, lat, year)
        values, mine, found_year = ICE_CLASSES[p.key], p.covers(lon, lat), p.year
        return result(p.about(), p.tiles(lon[mine], lat[mine], say) if mine.any() else [])

    area = {"gimp": "greenland", "alaska": "alaska"}.get(key) or BY_HAND[key][0]
    if which != "automatic" and (share := inside(area, lon, lat)) < COVERED:
        warnings.append(f"{key} only has {'the American West' if area == 'west' else area.title()}: {100 * (1 - share):.0f}% of the map's land is outside it")
    if key == "gimp":
        cell, files = gimp_files(mask_cell)
        values = [1]
        info = fetch.parse(f"## x/\n{gimp.GIMP_ABOUT.format(what='Land Ice', cells=cell, used='Glaciers')}")[0].info
        return result({"name": "gimp", "label": f"GIMP ice mask 2020, {cell} m", "folder": f"{gimp.ICE}/{cell}m/", "info": {k: v for k, v in info.items() if k != "used by"}},
                      [Tile(f, at(gimp.url(f)), gimp.BYTES[90]["Ice"] if cell == 90 else None) for f in files])
    if key == "alaska":
        source, files = alaska(found_year, debris)
        say(f"  {source['label']}")
        urls = {path: at(alaska_url(path)) for path in files}
        found = sizes(list(urls.values()), say)
        if gone := [u for u in urls.values() if u not in found]:
            raise SystemExit(f"Glacier Data: not there any more: {', '.join(gone)}. Pick another provider or year")
        return result(source, [Tile(path, u, found[u]) for path, u in urls.items()])
    _, source, files = BY_HAND[key]
    return result(source, [Tile(path, "", size) for path, size in files])
