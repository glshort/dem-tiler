"""Makes configs/iowa_hrlc.json: the 99 county files of Iowa's 2009 high resolution land cover (1 m, Iowa DNR), each with its size and the
county's outline (simplified, in degrees), so a plan can pick the counties a map needs without asking about all 99.

    python tools/make_iowa_hrlc.py

Outlines from the Census Bureau's TIGERweb map service (62 KB). The files are numbered 01-99 in alphabetical order of the counties, as Iowa's
county FIPS codes 001-197 (odd) are: number = (FIPS + 1) / 2. Sizes from HEAD requests. Standard library only; a few seconds."""
import json
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

URL = "https://iowageodata2.s3.amazonaws.com/imageryBaseMapsEarthCover/earthCover/Land_cover_2009_1m/HRLC_2009_{:02d}.zip"
COUNTIES = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/State_County/MapServer/1/query?" + urllib.parse.urlencode(
    {"where": "STATE='19'", "outFields": "NAME,COUNTY", "outSR": 4326, "f": "geojson", "maxAllowableOffset": 0.001, "geometryPrecision": 5})
OUT = Path(__file__).resolve().parents[1] / "configs" / "iowa_hrlc.json"
CLIENT = {"User-Agent": "file-download/1.0"}


def get(url, method="GET"):
    return urllib.request.urlopen(urllib.request.Request(url, method=method, headers=CLIENT), timeout=60)


def main():
    features = json.load(get(COUNTIES))["features"]
    by_number = {(int(f["properties"]["COUNTY"]) + 1) // 2: f for f in features}
    assert sorted(by_number) == list(range(1, 100)), "Iowa should have 99 counties, FIPS 001-197"
    with ThreadPoolExecutor(8) as pool:
        sizes = list(pool.map(lambda n: int(get(URL.format(n), "HEAD").headers["Content-Length"]), range(1, 100)))
    out = {f"{n:02d}": {"name": by_number[n]["properties"]["NAME"], "bytes": size, "outline": by_number[n]["geometry"]}
           for n, size in zip(range(1, 100), sizes)}
    OUT.write_text(json.dumps({"url": URL, "raster": "HRLC_2009_{:02d}.img", "counties": out}, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"{OUT}: {len(out)} counties, {sum(sizes) / 1e9:.1f} GB")


if __name__ == "__main__":
    sys.exit(main())
