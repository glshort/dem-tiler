"""Where lake and river polygons can be downloaded for a map (see plan()), for the stage "Collect surface water".

Two providers (their layers and attributes differ; each file is read with its own):
- nhd: the USGS National Hydrography Dataset, one GeoPackage per US state (the files the US state template uses); lakes / ponds, reservoirs and
  rivers drawn as areas.
- osm: OpenStreetMap water polygons as Geofabrik extracts them (shapefiles, one zip per region; the smallest regions that hold the map), anywhere.
Automatic (and nhd): NHD for the points in a US state, OpenStreetMap for the rest (a map across the border: both, and the water stage takes all of
both). Which state or region a point is in is read from Geofabrik's index of its regions (their outlines reach a little past the borders, so a point
near a border counts for both countries: both are taken there).

Extra water from a raster (WATER_EXTRA, "automatic" or "none"), as for the heights: each vector provider has a detail on the ground (DETAIL_M:
NHD's 1 : 24,000, about 12 m). When the map wants finer (half its cell, as heights do) and a raster with smaller cells covers the map (EXTRAS, the
coarsest that is fine enough, else the finest), its water is added to the polygons where they have none (farm ponds, creeks NHD draws only as
lines); the polygons keep their own outlines. Its files are the land cover provider's, so they are downloaded once for both; or NOAA C-CAP's
1 m water layer (cover_catalog.CcapLayer), which is water alone.

The area is given as points in longitude and latitude, as for the heights (dem_catalog.area_points)."""
import json
from functools import cache
from pathlib import Path
from urllib.parse import urlparse

import numpy as np
import shapely

from tiler.core.dem_catalog import Tile, ask_json, at, sizes

VERSION = 2                        # of the rule and the providers: a new one puts plans out of date (2: NHD and OSM side by side)
INDEX = "https://download.geofabrik.de/index-v1.json"
ROOT = Path(__file__).resolve().parents[2]
PROVIDERS = ("automatic", "nhd", "osm")
EXTRA = ("automatic", "none")      # WATER_EXTRA
DETAIL_M = {"nhd": 12.0, "osm": 10.0}      # what the polygons show on the ground, about (NHD: 1 : 24,000 maps; OSM: traced on imagery, uneven)
EXTRAS = {"iowa_hrlc": [1], "chesapeake": [11, 12, 13, 14], "epa_region3": [1], "ccap_refined": [21, 22, 23], "ccap_2016": [21, 22, 23],
          "ccap_hawaii": [21, 22, 23], "texas_10m": [110]}        # rasters that can add water, with their water classes (cover_catalog's providers: the same files)
COVERED = 0.98                     # an extra raster is taken when it has data at this share of the points

NHD_URL = "https://prd-tnm.s3.amazonaws.com/StagedProducts/Hydrography/NHD/State/GPKG/NHD_H_{}_State_GPKG.zip"
NHD = {"name": "nhd", "label": "USGS National Hydrography Dataset (NHD), by state", "folder": "water/nhd/",
       "layer": ["NHDWaterbody", "NHDArea"], "where": "FType IN (390, 436, 460)", "inner": "",
       "info": {"what": "USGS National Hydrography Dataset, high resolution, one GeoPackage per state: layers NHDWaterbody and NHDArea "
                        "(FType 390 lake / pond, 436 reservoir, 460 stream / river)",
                "page": "https://www.usgs.gov/national-hydrography/access-national-hydrography-products",
                "licence": "public domain (US government)",
                "cite": "U.S. Geological Survey, National Hydrography Dataset (NHD), high resolution, state extracts",
                "varies": "the USGS publishes new versions now and then"}}
OSM = {"name": "osm", "label": "OpenStreetMap water (Geofabrik extracts)", "folder": "water/osm/",
       "layer": None, "where": "fclass IN ('water', 'reservoir', 'river')", "inner": "gis_osm_water_a_free_1.shp",
       "info": {"what": "OpenStreetMap data as Geofabrik extracts it, shapefiles per region; the layer gis_osm_water_a_free_1 holds lakes, "
                        "reservoirs and wide rivers (fclass water, reservoir, river)",
                "page": "https://download.geofabrik.de", "licence": "ODbL 1.0: © OpenStreetMap contributors",
                "cite": "© OpenStreetMap contributors, https://www.openstreetmap.org/copyright; extracts by Geofabrik GmbH",
                "varies": "Geofabrik makes them anew every day"}}


@cache
def _states():
    """us_states.json: {postal code: state}."""
    return json.loads((ROOT / "configs" / "us_states.json").read_text(encoding="utf-8"))["states"]


class Region:
    def __init__(self, feature):
        p = feature["properties"]
        self.id, self.parent, self.name = p["id"], p.get("parent"), p.get("name", p["id"])
        self.shp = (p.get("urls") or {}).get("shp")
        self.countries = p.get("iso3166-1:alpha2") or []
        self.subdivisions = p.get("iso3166-2") or []
        self.geometry = shapely.geometry.shape(feature["geometry"]) if feature.get("geometry") else None

    @property
    def state(self):
        """Postal code of the US state it is, or None."""
        code = next((c for c in self.subdivisions if c.startswith("US-")), None)
        return code[3:] if code else None

    @property
    def foreign(self):
        """A region of another country than the US (a country, or a part of one)."""
        return any(c != "US" for c in self.countries) or any(not c.startswith("US-") for c in self.subdivisions)


def regions(index=None):
    """Geofabrik's regions, with their outlines (index: the parsed index instead of asking for it; tests)."""
    found = index if index is not None else ask_json(at(INDEX))
    return [r for r in map(Region, found["features"]) if r.geometry is not None]


def inside(regs, lon, lat):
    """[region, point] -> is the point in it."""
    lon, lat = np.asarray(lon, float), np.asarray(lat, float)
    out = np.zeros((len(regs), len(lon)), bool)
    for i, r in enumerate(regs):
        x0, y0, x1, y1 = r.geometry.bounds
        near = (lon >= x0) & (lon <= x1) & (lat >= y0) & (lat <= y1)
        if near.any():
            shapely.prepare(r.geometry)
            out[i, near] = shapely.contains_xy(r.geometry, lon[near], lat[near])
    return out


def _ancestors(regs):
    by_id = {r.id: r for r in regs}
    out = {}
    for r in regs:
        seen, p = set(), r.parent
        while p and p not in seen and p in by_id:
            seen.add(p)
            p = by_id[p].parent
        out[r.id] = seen
    return out


def osm_regions(regs, within):
    """The extracts to take: for each point, the smallest regions with a shapefile that hold it (none of their parts with a shapefile does).
    Returns (regions, share of the points no extract holds)."""
    shp = np.array([r.shp is not None for r in regs])
    ancestors = _ancestors(regs)
    picked, missed = set(), 0
    for col in range(within.shape[1]):
        holding = [i for i in np.flatnonzero(within[:, col] & shp)]
        if not holding:
            missed += 1
            continue
        for i in holding:
            if not any(regs[i].id in ancestors[regs[j].id] for j in holding if j != i):     # nothing smaller holds it
                picked.add(i)
    return [regs[i] for i in sorted(picked, key=lambda i: regs[i].id)], missed / max(1, within.shape[1])


def _nhd_states(regs):
    return np.array([r.state is not None and r.state in _states() and bool(_states()[r.state].get("water")) for r in regs], bool)


def choose(which, regs, within):
    """(US states for NHD, [point] -> OpenStreetMap is wanted there): the provider named, or (automatic) NHD for the points in a US state and
    OpenStreetMap for the rest. A point near a border lies in both countries' outlines (Geofabrik's reach past the border): it wants both, since
    NHD stops at the border and which side the point is on is not known. With nhd the same, but a map with no point in a US state is an error.
    osm: OpenStreetMap for every point."""
    n = within.shape[1]
    if which == "osm":
        return [], np.ones(n, bool)
    states = _nhd_states(regs)
    foreign = np.array([r.foreign and r.state is None for r in regs], bool)
    in_state = within[states].any(axis=0) if states.any() else np.zeros(n, bool)
    abroad = within[foreign].any(axis=0) if foreign.any() else np.zeros(n, bool)
    if which == "nhd" and not in_state.any():
        raise SystemExit("WATER_PROVIDER nhd: no part of this map is in a US state (NHD covers US states only); use automatic or osm")
    if not in_state.any():
        return [], np.ones(n, bool)
    picked = sorted({regs[i].state for i in np.flatnonzero(states & within[:, in_state].any(axis=1))})
    return picked, abroad | ~in_state


def _osm_path(url):
    """Below the shared folder, as on Geofabrik's server (a US state and a country can have the same name)."""
    return OSM["folder"] + urlparse(url).path.lstrip("/")


def extra_wanted(kind, cell_m, extra="automatic"):
    """Is extra water from a raster considered? When the map's cell is finer than twice the polygons' detail (source detail at most half the
    map's cell, as for heights)."""
    return extra == "automatic" and cell_m is not None and cell_m < 2 * DETAIL_M[kind]


def choose_extra(kind, lon, lat, cell_m, extra="automatic", catalogue=None):
    """(raster provider, its water classes) to add, or None: of those finer than the polygons that cover the map (COVERED of the points), the
    coarsest with cells at most half the map's, else the finest. catalogue: {key: (provider, classes)} instead of the real ones (tests)."""
    if not extra_wanted(kind, cell_m, extra) or not len(lon):
        return None
    if catalogue is None:
        from tiler.core.cover_catalog import MAKE, YEARS, CcapLayer
        catalogue = {k: (MAKE[k](max(YEARS[k])), v) for k, v in EXTRAS.items()} | {"ccap_water": (CcapLayer("water"), [1])}
    fit = [(p, v) for p, v in catalogue.values() if p.cell_m < DETAIL_M[kind] and p.covers(lon, lat).mean() >= COVERED]
    if not fit:
        return None
    fine = [pv for pv in fit if pv[0].cell_m <= cell_m / 2]
    return max(fine, key=lambda pv: pv[0].cell_m) if fine else min(fit, key=lambda pv: pv[0].cell_m)


def plan(points, which, say=print, index=None, cell_m=None, extra="automatic", extras=None):
    """What to download for an area: a dict for the plan file, shaped like the DEM plan (sources, tiles), plus the layer, filter and the file
    inside each download that the water stage reads, and the extra water from a raster ("extra": its source's name and water classes), if any.
    cell_m: the map's cell on the ground; extras: as choose_extra's catalogue (tests)."""
    lon, lat = points
    regs = regions(index)
    within = inside(regs, lon, lat)
    states, osm = choose(which, regs, within)
    warnings, used, tiles = [], [], []
    if states:
        urls = {s: at(NHD_URL.format(_states()[s]["water"])) for s in states}
        say(f"  NHD: {len(states)} state{'s' if len(states) != 1 else ''} ({', '.join(states)})")
        found = sizes(list(urls.values()), say)
        warnings += [f"NHD has no file for {s} at {urls[s]}" for s in states if urls[s] not in found]
        tiles += [(NHD, Tile(f"{NHD['folder']}{u.rsplit('/', 1)[1]}", u, found.get(u))) for u in urls.values() if u in found]
        used.append(NHD)
    if osm.any():
        mine = within[:, osm]
        nhd_has = within[_nhd_states(regs)].any(axis=0)[osm] if states else np.zeros(osm.sum(), bool)
        if states:              # where NHD has the US side, only the other country's extracts: the US state's own would repeat NHD
            us = np.array([r.state is not None or r.countries == ["US"] for r in regs], bool)
            mine = mine & ~(us[:, None] & nhd_has[None, :])
        picked, _ = osm_regions(regs, mine)
        say(f"  OpenStreetMap: {len(picked)} Geofabrik extract{'s' if len(picked) != 1 else ''} ({', '.join(r.name for r in picked)})")
        shp = np.array([r.shp is not None for r in regs], bool)
        lost = ~(mine & shp[:, None]).any(axis=0) & ~nhd_has
        if lost.any():
            warnings.append(f"no Geofabrik extract with shapefiles holds {100 * lost.sum() / len(lon):.1f}% of the map's area points: no water there")
        urls = [at(r.shp) for r in picked]
        found = sizes(urls, say)
        tiles += [(OSM, Tile(_osm_path(r.shp), u, found.get(u))) for r, u in zip(picked, urls) if u in found]
        warnings += [f"{r.shp}: not there" for r, u in zip(picked, urls) if u not in found]
        if picked:
            used.append(OSM)
    first = used[0] if used else (NHD if states else OSM)
    kind = first["name"]
    out = {"version": VERSION, "provider": "+".join(s["name"] for s in used) or kind,
           "layer": first["layer"], "where": first["where"], "inner": first["inner"],         # the first; "polygons" has each
           "polygons": [{k: s[k] for k in ("name", "layer", "where", "inner")} for s in used],
           "sources": [{k: s[k] for k in ("name", "label", "folder", "info")} for s in used], "warnings": warnings,
           "tiles": [{"path": t.path, "url": t.url, "size": t.size, "source": s["name"]} for s, t in tiles]}
    if picked := choose_extra(kind, np.asarray(lon), np.asarray(lat), cell_m, extra, extras):
        p, values = picked
        mine = p.covers(lon, lat)
        more = p.tiles(np.asarray(lon)[mine], np.asarray(lat)[mine], say)
        say(f"  extra water from {p.label} ({p.cell_m:g} m cells, classes {', '.join(map(str, values))}): {len(more)} files")
        if p.cell_m > cell_m / 2:
            warnings.append(f"{p.label} is the finest water there is here: {p.cell_m:g} m cells, the map could show {cell_m / 2:.1f} m")
        out["sources"].append({**p.about(), "values": values})
        out["extra"] = {"source": p.name, "values": values}
        out["tiles"] += [{"path": t.path, "url": t.url, "size": t.size, "source": p.name, **({"window": list(t.window)} if t.window else {})}
                         for t in more]
    elif extra_wanted(kind, cell_m, extra):
        say(f"  no raster finer than {first['label']} covers this map: polygons only")
    return out


def detail_of(plan):
    """What the plan's polygons show on the ground (m): the coarsest of its providers."""
    names = [p["name"] for p in plan.get("polygons", [])] or [plan.get("provider")]
    return max((DETAIL_M.get(n, 0.0) for n in names), default=0.0)


def polygon_groups(plan):
    """[(provider name, layer, where, file inside the download)] of a plan, one per provider of polygons."""
    return [(p["name"], p["layer"], p["where"], p["inner"]) for p in plan.get("polygons", [])] \
        or [(plan["provider"], plan.get("layer"), plan.get("where"), plan.get("inner") or "")]
