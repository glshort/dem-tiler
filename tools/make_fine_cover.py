"""Makes configs/fine_cover.json: regional 1 m land cover sold as files per county (or one file for many), each with its size, year and the
outline it covers (simplified, in degrees), so a plan can pick the files a map needs without asking the servers.

    python tools/make_fine_cover.py

- chesapeake: Chesapeake Bay Program land use / land cover, 2024 edition, 1 m, one GeoTIFF per county and year (about 2013, 2017, 2021) on
  ScienceBase's public S3 storage; every county of the Chesapeake Bay watershed (DC, DE, MD, NY, PA, VA, WV).
- epa_region3: EPA's 1 m land cover of the 98 counties of PA, WV and VA outside the watershed (2020-2022), one zip of 3.9 GB.
- ccap_2016: NOAA C-CAP 1 m 2016, Massachusetts per county and Connecticut in one file.
- texas_10m: Texas statewide 10 m land cover 2021, one zip on Zenodo.
- ccap_layers: NOAA C-CAP's 1 m canopy and water layers, one COG each per state (25 states; Hawaii per county), fetched in blocks.

County outlines from the Census Bureau's TIGERweb map service. Standard library only; a minute or so."""
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "configs" / "fine_cover.json"
CLIENT = {"User-Agent": "file-download/1.0"}
CHESAPEAKE = "66d099c9d34e98e8a924e574"              # ScienceBase: Chesapeake Bay Land Use/Land Cover Database 2024 Edition
EPA = "https://enviroatlas.epa.gov/download/EnviroAtlas_PA_WV_VA_98_Counties_HighRes_LandCover_w_metadata.zip"
EPA_INNER = "EnviroAtlas_PA_WV_VA_98_Counties_HighRes_LandCover_w_metadata/"
COUNTIES = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/State_County/MapServer/1/query"


def get(url, data=None, method=None, tries=5):
    for i in range(tries):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, data, CLIENT, method=method), timeout=120)
        except OSError:
            if i == tries - 1:
                raise
            time.sleep(3)


def outlines(geoids):
    """{GEOID: GeoJSON geometry} of counties, in degrees, simplified to about 100 m."""
    out = {}
    ids = sorted(geoids)
    for k in range(0, len(ids), 40):
        q = urllib.parse.urlencode({"where": "GEOID IN (%s)" % ",".join(f"'{g}'" for g in ids[k:k + 40]), "outFields": "GEOID", "outSR": 4326,
                                    "f": "geojson", "maxAllowableOffset": 0.001, "geometryPrecision": 5}).encode()
        for f in json.load(get(COUNTIES, q))["features"]:
            out[f["properties"]["GEOID"]] = f["geometry"]
    missing = set(ids) - set(out)
    assert not missing, f"TIGERweb has no outline for {sorted(missing)}"
    return out


def chesapeake():
    items, off = [], 0
    while True:
        page = json.load(get(f"https://www.sciencebase.gov/catalog/items?parentId={CHESAPEAKE}&format=json&max=100&offset={off}&fields=title,files"))
        items += page["items"]
        off += 100
        if len(page["items"]) < 100:
            break
    files = []
    for item in items:
        m = re.match(r"Land Use/Land Cover \(LULC\) Rasters: .*\((\d{5})\)$", item["title"])
        if not m:
            continue
        for f in item.get("files", []):
            y = re.search(r"_lulc_(\d{4})_2024-Edition\.tif$", f["name"])
            if y and f.get("publishedS3Uri"):
                files.append({"name": f["name"], "url": f["publishedS3Uri"], "bytes": f["size"], "year": int(y.group(1)), "county": m.group(1)})
    return files


def epa():
    size = int(get(EPA, method="HEAD").headers["Content-Length"])
    names = re.findall(rb"_(\d{5})_landcover_\d{4}\.tif", _central_directory(size))
    return {"name": EPA.rsplit("/", 1)[1], "url": EPA, "bytes": size, "year": 2021, "counties": sorted({n.decode() for n in names})}


def _central_directory(size):
    """The zip's list of members, read from its end (a few KB, not 3.9 GB)."""
    import struct
    tail = get_range(EPA, size - 65536, size - 1)
    e = tail.rfind(b"PK\x05\x06")
    count, cd_size, cd_off = struct.unpack("<HII", tail[e + 10:e + 20])
    return get_range(EPA, cd_off, cd_off + cd_size - 1)


def get_range(url, a, b):
    return urllib.request.urlopen(urllib.request.Request(url, headers=CLIENT | {"Range": f"bytes={a}-{b}"}), timeout=120).read()


NOAA_2016 = "https://chs.coast.noaa.gov/htdata/raster1/landcover/bulkdownload/hires/"
STATES = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/State_County/MapServer/0/query"


def ccap_2016():
    """NOAA C-CAP 1 m 2016: Massachusetts county by county (MassGIS's land cover), Connecticut in one file (UConn CLEAR's)."""
    names = [u for u in get(NOAA_2016 + "ma/urllist-ma.txt").read().decode().split() if u.endswith(".tif")]
    q = urllib.parse.urlencode({"where": "STATE='25'", "outFields": "NAME,GEOID", "f": "json", "returnGeometry": "false"})
    geoid = {f["attributes"]["NAME"].lower().replace(" county", "").replace(" ", "_"): f["attributes"]["GEOID"]
             for f in json.load(get(f"{COUNTIES}?{q}"))["features"]}
    files = [{"url": u, "county": geoid[re.match(r"ma_(.+)_2016_ccap", u.rsplit("/", 1)[1]).group(1)]} for u in names]
    files.append({"url": NOAA_2016 + "ct/ct_2016_ccap_hires_landcover_20200915.tif", "state": "09"})
    for f in files:
        f["name"], f["bytes"], f["year"] = f["url"].rsplit("/", 1)[1], int(get(f["url"], method="HEAD").headers["Content-Length"]), 2016
    return files


def state_outline(fips):
    q = urllib.parse.urlencode({"where": f"STATE='{fips}'", "outSR": 4326, "f": "geojson", "maxAllowableOffset": 0.001, "geometryPrecision": 5}).encode()
    return json.load(get(STATES, q))["features"][0]["geometry"]


TEXAS = "https://zenodo.org/api/records/8200761"


def texas():
    """Texas statewide 10 m land cover 2021 (Texas A&M Forest Service), one zip on Zenodo."""
    f = next(f for f in json.load(get(TEXAS))["files"] if f["key"] == "TX_10m_landcover_2021.zip")
    return {"name": f["key"], "url": f["links"]["self"], "bytes": f["size"], "year": 2021, "outline": state_outline("48")}


CCAP_LAYERS = "https://ocmgeodatastor1.blob.core.windows.net/ccap/bulk_download/C-CAP_High-Resolution_Data/Initial_C-CAP_High-Resolution_Land_Cover_Layers/"
CCAP_STATES = "al ca ct fl ga il in la ma me mi mn ms nc nh nj ny oh or pa ri sc tx wa wi".split()
CCAP_HAWAII = {"hawaii": "15001", "honolulu": "15003", "kauai": "15007", "maui": "15009"}


def ccap_layers():
    """NOAA C-CAP's first 1 m layers, canopy (1 trees, 2 scrub / shrub) and open water (1), one COG per state (Hawaii: per county), found by
    HEAD requests over the years they were made in."""
    from concurrent.futures import ThreadPoolExecutor

    def find(kind, region, stem):
        for year in (2021, 2022, 2020, 2023, 2019):
            url = f"{CCAP_LAYERS}{kind.title()}/{region}/{stem}_{year}_ccap_v2_hires_{kind}.tif"
            try:
                return url, year, int(get(url, method="HEAD", tries=2).headers["Content-Length"])
            except OSError:
                continue
        return None

    places = [("CONUS", st, {"state": st}) for st in CCAP_STATES] + [("Pacific", f"hi_{c}", {"county": g}) for c, g in CCAP_HAWAII.items()]
    with ThreadPoolExecutor(8) as pool:
        found = list(pool.map(lambda p: (p, find("canopy", p[0], p[1]), find("water", p[0], p[1])), places))
    fips = {}
    q = urllib.parse.urlencode({"where": "1=1", "outFields": "STUSAB,STATE", "f": "json", "returnGeometry": "false"})
    for f in json.load(get(f"{STATES}?{q}"))["features"]:
        fips[f["attributes"]["STUSAB"].lower()] = f["attributes"]["STATE"]
    out = []
    for (region, stem, where), canopy, water in found:
        assert canopy and water, f"C-CAP layers of {stem} not found"
        out.append({"name": stem, "canopy": canopy[0], "canopy_year": canopy[1], "canopy_bytes": canopy[2], "water": water[0], "water_year": water[1],
                    "water_bytes": water[2], **({"state": fips[where["state"]]} if "state" in where else where)})
    return out


def main():
    ches, region3, noaa = chesapeake(), epa(), ccap_2016()
    layers = ccap_layers()
    shapes = outlines({f["county"] for f in ches} | set(region3["counties"]) | {f["county"] for f in noaa if "county" in f}
                      | {f["county"] for f in layers if "county" in f})
    for f in layers:
        f["outline"] = shapes[f.pop("county")] if "county" in f else state_outline(f.pop("state"))
    out = {"chesapeake": [{k: f[k] for k in ("name", "url", "bytes", "year")} | {"outline": shapes[f["county"]], "county": f["county"]} for f in ches],
           "epa_region3": [{k: region3[k] for k in ("name", "url", "bytes", "year")} | {"counties": region3["counties"],
                                                                                         "outlines": [shapes[c] for c in region3["counties"]]}],
           "ccap_2016": [{k: f[k] for k in ("name", "url", "bytes", "year")} | {"outline": shapes[f["county"]] if "county" in f else state_outline(f["state"])}
                         for f in noaa],
           "texas_10m": [texas()],
           "ccap_layers": layers}
    OUT.write_text(json.dumps(out, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"{OUT}: Chesapeake {len({f['county'] for f in ches})} counties, {len(ches)} files, {sum(f['bytes'] for f in ches) / 1e9:.1f} GB; "
          f"EPA region 3 {len(region3['counties'])} counties, {region3['bytes'] / 1e9:.1f} GB; C-CAP 2016 {len(noaa)} files, "
          f"{sum(f['bytes'] for f in noaa) / 1e9:.1f} GB")


if __name__ == "__main__":
    sys.exit(main())
