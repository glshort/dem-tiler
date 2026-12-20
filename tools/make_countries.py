"""Makes configs/countries.json: what the Countries recipe (tiler/ui/countries.py) needs to know of each country of Europe, North and South America,
read from Eurostat GISCO's countries at 1 : 1 million (one GeoPackage for the whole world) and the place tree (configs/world_regions.json).

Per country: the filter that picks it out of the GISCO file, a box in degrees that leaves out far-off parts (French Guiana, the Canaries, Alaska; only
where there are any), the projection for what is left, its size in km and whether it has a coast. Places that GISCO keeps inside another country
(Guadeloupe in France, Åland in Finland) are that country's feature cut to a box of their own.

Run: python tools/make_countries.py <CNTR_RG_01M_2024_4326.gpkg>
(https://gisco-services.ec.europa.eu/distribution/v2/countries/gpkg/CNTR_RG_01M_2024_4326.gpkg)"""
import json
import sys
from pathlib import Path

import geopandas as gpd
import shapely
from pyproj import Transformer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tiler.core import projection                                       # noqa: E402

CONTINENTS = ("Europe", "North America", "South America")
LEFT_OUT = {"GL": "own recipe (Greenland)", "UM": "a dozen specks spread over the Pacific"}
GISCO_ID = {"GR": "EL", "GB": "UK"}                                     # GISCO's own codes, where they differ from ISO 3166
# Disputed areas: with the country that administers them
ALSO = {"GY": ["XXY"], "BZ": ["XXT", "XXW"]}
# Places inside another country's feature: (that country, box west, south, east, north, km2 to expect within 10%)
INSIDE = {"GP": ("FR", -61.9, 15.8, -60.9, 16.6, 1_630), "MQ": ("FR", -61.3, 14.3, -60.7, 14.95, 1_130),
          "MF": ("FR", -63.2, 18.0, -62.9, 18.2, 53), "GF": ("FR", -54.7, 2.0, -51.5, 6.0, 83_500),
          "AX": ("FI", 19.2, 59.6, 21.15, 60.6, 1_580)}
FAR_KM = 500                # parts further than this from the main part (through others) are left out, by the box
PAD_DEG = 0.02              # the box around what is kept


def laea(geom_ll):
    c = geom_ll.representative_point()
    return f"+proj=laea +lat_0={c.y:.2f} +lon_0={c.x:.2f} +datum=WGS84 +units=m +no_defs"


def clusters(parts, far):
    """Parts that lie within about `far` (m) of each other, directly or through others: lists of parts, the biggest group first. Each part grown
    by half of it (coarsely: only which grown parts touch matters), and the pieces of their union are the groups."""
    grown = shapely.buffer(shapely.simplify(parts, far / 20), far / 2, quad_segs=2)
    blobs = list(shapely.get_parts(shapely.union_all(grown)))
    tree, out = shapely.STRtree(blobs), {}
    for p in parts:
        hits = tree.query(p.representative_point(), predicate="intersects")
        out.setdefault(int(hits[0]), []).append(p)
    return sorted(out.values(), key=lambda ps: -sum(q.area for q in ps))


def describe(geom_ll, crs):
    """(lon/lat bounds, size in km, km2) of a geometry in degrees."""
    bounds = projection.lonlat_bounds(gpd.GeoDataFrame(geometry=list(shapely.get_parts(geom_ll)), crs=4326))
    proj = gpd.GeoSeries([geom_ll], crs=4326).to_crs(crs).iloc[0]
    x0, y0, x1, y1 = proj.bounds
    return bounds, [round((x1 - x0) / 1000, 1), round((y1 - y0) / 1000, 1)], proj.area / 1e6


def main(path):
    g = gpd.read_file(path)
    g["geometry"] = shapely.make_valid(g.geometry.values)
    by_id = {r.CNTR_ID: r.geometry for r in g.itertuples()}
    tree = shapely.STRtree(g.geometry.values)
    world = json.loads((ROOT / "configs" / "world_regions.json").read_text(encoding="utf-8"))["world"]
    out, report = {}, []
    for continent in (c for c in world if c["n"] in CONTINENTS):
        for node in continent["k"]:
            code, name = node["c"], node["n"]
            if code in LEFT_OUT:
                report.append(f"{code} {name}: left out, {LEFT_OUT[code]}")
                continue
            if code in INSIDE:
                of, *box, km2 = INSIDE[code]
                ids = [GISCO_ID.get(of, of)]
                geom = shapely.clip_by_rect(by_id[ids[0]], *box)
                kept_box = box
            else:
                ids = [GISCO_ID.get(code, code), *ALSO.get(code, [])]
                if ids[0] not in by_id:
                    report.append(f"{code} {name}: not in GISCO, left out")
                    continue
                whole = shapely.union_all([by_id[i] for i in ids])
                crs = laea(whole)
                parts = list(shapely.get_parts(gpd.GeoSeries([whole], crs=4326).to_crs(crs).iloc[0]))
                groups = clusters(parts, FAR_KM * 1000)
                back = Transformer.from_crs(crs, 4326, always_xy=True).transform
                geom = shapely.ops.transform(back, shapely.union_all(groups[0])) if len(groups) > 1 else whole
                kept_box = None
                if len(groups) > 1:
                    total = sum(p.area for p in parts)
                    report.append(f"{code} {name}: left out " + ", ".join(
                        f"{sum(q.area for q in ps) / total:.2%} at {shapely.union_all(ps).distance(shapely.union_all(groups[0])) / 1000:,.0f} km"
                        for ps in groups[1:]))
            bounds, size, area = describe(geom, laea(geom))
            if code in INSIDE and abs(area / km2 - 1) > 0.1:
                raise SystemExit(f"{code}: {area:,.0f} km2 in its box, {km2:,} expected")
            if kept_box is None and code not in INSIDE and len(shapely.get_parts(geom)) < len(shapely.get_parts(shapely.union_all([by_id[i] for i in ids]))):
                x0, y0, x1, y1 = bounds
                kept_box = [round(x0 - PAD_DEG, 3), round(y0 - PAD_DEG, 3), round(x1 + PAD_DEG, 3), round(y1 + PAD_DEG, 3)]
            crs = projection.suggest(bounds)
            _, size, area = describe(geom, crs if isinstance(crs, str) else f"EPSG:{crs}")
            near = [k for k in tree.query(shapely.box(*geom.bounds).buffer(0.1)) if g.CNTR_ID.iloc[k] not in ids]
            others = shapely.clip_by_rect(shapely.union_all(g.geometry.values[near]), *shapely.box(*geom.bounds).buffer(0.1).bounds) if near else shapely.Polygon()
            edge = gpd.GeoSeries([geom.boundary], crs=4326).to_crs(laea(geom)).iloc[0]
            shared = edge.intersection(gpd.GeoSeries([others], crs=4326).to_crs(laea(geom)).iloc[0].buffer(1000)).length if near else 0.0
            out[code] = {"n": name, "where": "CNTR_ID " + (f"= '{ids[0]}'" if len(ids) == 1 else f"IN ({', '.join(repr(i) for i in ids)})"),
                         **({"box": [float(v) for v in kept_box]} if kept_box else {}), "crs": crs, "km": size, "km2": round(area),
                         "coast": bool(shared < 0.99 * edge.length), "ids": ids, **({"of": INSIDE[code][0]} if code in INSIDE else {})}
    data = {"about": "made by tools/make_countries.py from GISCO CNTR_RG_01M_2024_4326.gpkg and configs/world_regions.json", "countries": out}
    (ROOT / "configs" / "countries.json").write_text(json.dumps(data, ensure_ascii=False, indent=0) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(out)} countries")
    print("\n".join(report))


if __name__ == "__main__":
    import shapely.ops  # noqa: F401
    main(sys.argv[1])
