"""Makes configs/us_states.json: what the recipe for US states needs to know about each state (see tiler/ui/us_states.py, which uses it).

  python tools/make_us_states.py sources/outlines/us_states/cb_2023_us_state_500k.zip sources/outlines/natural_earth/ne_10m_admin_0_countries_lakes.zip

Only needed again when the agencies offer other files. The arguments are the Census Bureau's state outlines and Natural Earth's countries without the big
lakes; the size of each state's water file is asked from the USGS server. Heights and land cover aren't listed: the stages that collect them find them."""
import json
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

import geopandas as gpd
import shapely

ROOT = Path(__file__).resolve().parents[1]
BUCKET = "https://prd-tnm.s3.amazonaws.com/"
NHD = "StagedProducts/Hydrography/NHD/State/GPKG/"
TERRITORIES = {"PR", "GU", "VI", "AS", "MP"}                    # not states
LOWER_48 = lambda code: code not in ("AK", "HI")                # NLCD's own map covers these (and DC)
# HydroRIVERS regions with each state's rivers: they are cut along whole basins, and Alaska's Yukon and Kuskokwim are in the Arctic one.
# Hawaii is in none of them that cover North America.
RIVERS = {"AK": ["na", "ar"], "HI": []}
# Glacier outlines: Alaska's own 2020 inventory; for the West, Fountain et al.'s glaciers and perennial snowfields (1 : 24,000 maps revised on
# NAIP), whose file holds these eight states (checked 2026-12-19: 5,036 outlines)
GLACIERS = {"AK": "alaska"} | dict.fromkeys(("WA", "OR", "CA", "ID", "MT", "WY", "CO", "NV"), "west")       # the states in Fountain's file (no Utah)
NEAR_KM = 300                                                   # a neighbouring country this close may be on a map with the land around the state


def near_canada(states, countries):
    """{code: whether Canada lies within NEAR_KM}: then its detailed outline is worth getting for the land around the state."""
    canada = gpd.read_file(countries, where="ADM0_A3 = 'CAN'").to_crs(5070).union_all()
    return {s.STUSPS: bool(s.geometry.distance(canada) < NEAR_KM * 1000) for s in states.to_crs(5070).itertuples()}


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


def bounds(geometry):
    """(west, south, east, north) in degrees; across the antimeridian (the Aleutians) the parts east of it count from -180 on, so west < -180."""
    boxes = [p.bounds for p in shapely.get_parts(geometry)]
    if geometry.bounds[2] - geometry.bounds[0] > 180:
        boxes = [(x0 - 360, y0, x1 - 360, y1) if x0 > 0 else (x0, y0, x1, y1) for x0, y0, x1, y1 in boxes]
    return [round(v, 3) for v in (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))]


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
    states = states[~states.STUSPS.isin(TERRITORIES)].sort_values("NAME")
    water = {m[1]: n for k, n in listing(NHD).items() if (m := re.search(r"/NHD_H_(\w+)_State_GPKG\.zip$", k))}
    coast, canada, out = on_a_coast(states, sys.argv[2]), near_canada(states, sys.argv[2]), {}
    for s in states.itertuples():
        name = s.NAME.replace(" ", "_")
        out[s.STUSPS] = {"name": s.NAME, "bounds": bounds(s.geometry), "water": name, "water_bytes": water[name], "coast": coast[s.STUSPS],
                         "lower_48": LOWER_48(s.STUSPS), "rivers": RIVERS.get(s.STUSPS, ["na"]), "canada": canada[s.STUSPS],
                         "glaciers": GLACIERS.get(s.STUSPS, "")}
    text = json.dumps({"states": out}, indent=1)
    text = re.sub(r"\[[^\[\]{}]*\]", lambda m: re.sub(r"\s+", " ", m[0]).replace("[ ", "[").replace(" ]", "]"), text)      # short lists on one line
    (ROOT / "configs" / "us_states.json").write_text(text + "\n", encoding="utf-8", newline="\n")
    print(f"{len(out)} states")


if __name__ == "__main__":
    main()
