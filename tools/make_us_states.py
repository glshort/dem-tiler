"""Makes configs/us_states.json: which pieces of the national datasets each state needs (see tiler/ui/us_states.py, which uses it).

  python tools/make_us_states.py sources/outlines/us_states/cb_2023_us_state_500k.zip sources/outlines/natural_earth/ne_10m_admin_0_countries_lakes.zip

Only needed again when the agencies offer other files. The arguments are the Census Bureau's state outlines and Natural Earth's countries without the big
lakes; the rest is asked from the USGS server."""
import json
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

import geopandas as gpd
import numpy as np
import shapely

ROOT = Path(__file__).resolve().parents[1]
BUCKET = "https://prd-tnm.s3.amazonaws.com/"
DEM, NHD = "StagedProducts/Elevation/1/TIFF/current/", "StagedProducts/Hydrography/NHD/State/GPKG/"
NOT_COVERED = {"AK", "HI", "PR", "GU", "VI", "AS", "MP"}        # NLCD 2021 ends at the lower 48
CELL = 150_000                                                  # NLCD is asked for in squares of this size (m), EPSG:5070 ...
OFFSET = 15                                                     # ... whose edges lie on edges of its 30 m cells


def listing(prefix):
    """{key: bytes} of everything on the server below a prefix."""
    out, token = {}, None
    while True:
        query = {"list-type": "2", "prefix": prefix} | ({"continuation-token": token} if token else {})
        with urllib.request.urlopen(f"{BUCKET}?{urllib.parse.urlencode(query)}", timeout=60) as r:
            root = ET.fromstring(r.read())
        ns = {"s": root.tag[1:].partition("}")[0]}
        out |= {c.find("s:Key", ns).text: int(c.find("s:Size", ns).text) for c in root.findall("s:Contents", ns)}
        token = root.findtext("s:NextContinuationToken", None, ns)
        if not token:
            return out


def squares(geometry, size, offset=0):
    """(column, row) of the squares of a regular grid that a shape touches."""
    x0, y0, x1, y1 = ((v - offset) // size for v in geometry.bounds)
    cells = [(int(i), int(j)) for i in np.arange(x0, x1 + 1) for j in np.arange(y0, y1 + 1)]
    boxes = [shapely.box(i * size + offset, j * size + offset, (i + 1) * size + offset, (j + 1) * size + offset) for i, j in cells]
    return [c for c, hit in zip(cells, shapely.intersects(geometry, boxes)) if hit]


def on_a_coast(states, countries):
    """{code: whether it has a shore, on the sea or a Great Lake}: more than 8 km of its outline are 5 km or more from any other land."""
    flat = states.to_crs(5070)
    abroad = gpd.read_file(countries, where="ADM0_A3 IN ('CAN', 'MEX')").clip((-130, 20, -60, 55)).to_crs(5070).union_all()
    out = {}
    for s in flat.itertuples():
        others = shapely.union_all([*flat.geometry[(flat.STUSPS != s.STUSPS) & flat.intersects(s.geometry.buffer(20_000))], abroad])
        out[s.STUSPS] = bool(s.geometry.boundary.difference(others.buffer(5_000)).length > 8_000)
    return out


def main():
    states = gpd.read_file(sys.argv[1])
    states = states[~states.STUSPS.isin(NOT_COVERED)].sort_values("NAME")
    tiles = {m[1]: n for k, n in listing(DEM).items() if (m := re.search(r"/(n\d\dw\d\d\d)/USGS_1_\1\.tif$", k))}
    water = {m[1]: n for k, n in listing(NHD).items() if (m := re.search(r"/NHD_H_(\w+)_State_GPKG\.zip$", k))}
    coast, out, used = on_a_coast(states, sys.argv[2]), {}, set()
    for s, near in zip(states.itertuples(), states.geometry.to_crs(5070).buffer(5000)):
        wanted = [f"n{j + 1:02d}w{-i:03d}" for i, j in squares(s.geometry.buffer(0.02), 1)]           # named after their north-west corner
        land = {f"n{j + 1:02d}w{-i:03d}" for i, j in squares(s.geometry, 1)}
        if missing := land - set(tiles):
            print(f"{s.NAME}: no height tiles {', '.join(sorted(missing))}")
        dem = sorted(t for t in wanted if t in tiles)
        used |= set(dem)
        name = s.NAME.replace(" ", "_")
        out[s.STUSPS] = {"name": s.NAME, "bounds": [round(v, 3) for v in s.geometry.bounds], "water": name, "water_bytes": water[name], "coast": coast[s.STUSPS],
                         "dem": dem, "nlcd": squares(near, CELL, OFFSET)}
    data = {"nlcd_cell": CELL, "nlcd_offset": OFFSET, "dem_bytes": {t: tiles[t] for t in sorted(used)}, "states": out}
    text = json.dumps(data, indent=1)
    text = re.sub(r"\[[^\[\]{}]*\]", lambda m: re.sub(r"\s+", " ", m[0]).replace("[ ", "[").replace(" ]", "]"), text)      # short lists on one line
    (ROOT / "configs" / "us_states.json").write_text(text + "\n", encoding="utf-8", newline="\n")
    print(f"{len(out)} states, {len(used)} height tiles")


if __name__ == "__main__":
    main()
