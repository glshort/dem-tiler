"""Makes configs/glaciers.json: where on Earth there are glaciers, so a plan asks for the right regional files of the Randolph Glacier Inventory (RGI)
only, and none where there is no ice.

    python tools/make_glaciers.py <00_rgi60_attribs.zip> <ne_10m_admin_0_countries_lakes.zip> <cb_2023_us_state_500k.zip>

The first is RGI 6.0's attribute table (7 MB, https://cluster.klima.uni-bremen.de/~oggm/rgi/www.glims.org/RGI/rgi60_files/); the other two are
in the shared sources already (outlines/natural_earth, outlines/us_states). A few seconds.

What it holds:
- cells: {region number: [[row, first column, last column]]}, cells of `cell` degrees counted from 90 S, 180 W, that a glacier of the region can reach
  into: those within its greatest length (Lmax) of its centre;
- areas: simplified outlines (GeoJSON, degrees) of Greenland, Alaska and the eight western states, for the inventories that hold only those;
- countries: ISO codes of configs/countries.json with at least MIN_KM2 of glaciers, inside the country's box if it has one."""
import json
import math
import sys
import zipfile
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

ROOT = Path(__file__).resolve().parents[1]
CELL = 0.5
KM_PER_DEGREE = 111.32
MIN_KM2 = 1.0
SPARE_KM = 1.0                     # around each glacier
WEST = ("WA", "OR", "CA", "ID", "MT", "WY", "CO", "NV")
OF = {"GF": "FR", "GP": "FR", "MQ": "FR", "MF": "FR", "AX": "FI"}        # places inside another country's feature: never any ice


def table(path):
    """Every glacier: region, lon, lat, km2, km (greatest length)."""
    out = []
    with zipfile.ZipFile(path) as z:
        for name in sorted(n for n in z.namelist() if n.endswith(".csv")):
            t = pd.read_csv(z.open(name), encoding="latin-1", usecols=["CenLon", "CenLat", "Area", "Lmax"])
            # no length (-9): that of a circle of its area, doubled
            km = np.where(t.Lmax > 0, t.Lmax / 1000.0, 4 * np.sqrt(t.Area / math.pi))
            out.append(pd.DataFrame({"region": int(name.split("_")[0]), "lon": t.CenLon, "lat": t.CenLat, "km2": t.Area, "km": km}))
    return pd.concat(out, ignore_index=True)


def cells(t):
    """[[row, first column, last column]] of the cells these glaciers can reach into; columns wrap at 180."""
    rows, width = {}, round(360 / CELL)
    for lon, lat, km in zip(t.lon, t.lat, t.km + SPARE_KM):
        up = km / KM_PER_DEGREE
        side = min(180.0, up / max(0.01, math.cos(math.radians(min(89.0, abs(lat) + up)))))
        for r in range(math.floor((lat - up + 90) / CELL), math.floor((lat + up + 90) / CELL) + 1):
            rows.setdefault(r, set()).update(c % width for c in range(math.floor((lon - side + 180) / CELL), math.floor((lon + side + 180) / CELL) + 1))
    out = []
    for r in sorted(rows):
        for c in sorted(rows[r]):
            if out and out[-1][0] == r and out[-1][2] == c - 1:
                out[-1][2] = c
            else:
                out.append([r, c, c])
    return out


def outline(gdf):
    """One simplified outline a little outside the real one, so that a point on the coast is in it."""
    g = shapely.simplify(shapely.union_all(gdf.to_crs(4326).geometry.values).buffer(0.05), 0.03)
    return json.loads(shapely.to_geojson(shapely.set_precision(g, 0.001)))


def main(attributes, countries, states):
    t = table(attributes)
    world = gpd.read_file(f"zip://{countries}")
    us = gpd.read_file(f"zip://{states}")
    data = json.loads((ROOT / "configs" / "countries.json").read_text(encoding="utf-8"))["countries"]
    points = gpd.GeoDataFrame(t, geometry=gpd.points_from_xy(t.lon, t.lat), crs=4326)
    at = gpd.sjoin(points, world[["ISO_A2_EH", "geometry"]].to_crs(4326), predicate="within")
    icy = []
    for code, c in data.items():
        mine = at[at.ISO_A2_EH == OF.get(code, code)]
        if "box" in c:
            w, s, e, n = c["box"]
            lon = mine.lon.where(mine.lon >= w, mine.lon + 360)            # a box can go on past 180
            mine = mine[(lon >= w) & (lon <= e) & (mine.lat >= s) & (mine.lat <= n)]
        if mine.km2.sum() >= MIN_KM2:
            icy.append(code)
            print(f"  {code} {c['n']}: {len(mine):,} glaciers, {mine.km2.sum():,.0f} km2")
    out = {"about": "made by tools/make_glaciers.py from the attributes of RGI 6.0 (CC BY 4.0), Natural Earth and US Census outlines", "cell": CELL,
           "cells": {f"{r:02d}": cells(t[t.region == r]) for r in sorted(t.region.unique())},
           "areas": {"greenland": outline(world[world.ADM0_A3 == "GRL"]), "alaska": outline(us[us.STUSPS == "AK"]), "west": outline(us[us.STUSPS.isin(WEST)])},
           "countries": sorted(icy)}
    path = ROOT / "configs" / "glaciers.json"
    path.write_text(json.dumps(out, separators=(",", ":")) + "\n", encoding="utf-8", newline="\n")
    print(f"{path}: {len(t):,} glaciers, {sum(b - a + 1 for v in out['cells'].values() for _, a, b in v):,} cells, {path.stat().st_size / 1024:,.0f} KB")


if __name__ == "__main__":
    main(*sys.argv[1:4])
