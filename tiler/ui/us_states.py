"""New projects for one or more US states (the lower 48 and DC): their list of source data and the settings that go with it. No Qt in here.

One recipe for all of them; what differs from state to state is in configs/us_states.json, made by tools/make_us_states.py."""
import json
import math
from functools import cache

from pyproj import Transformer

from tiler.core import fetch
from tiler.core.common import parse_crs
from tiler.core.sources import shared_folder
from tiler.ui.project import ROOT, ProjectError

# places in the folder all projects share
OUTLINES = "outlines/us_states/cb_2023_us_state_500k.zip"
RIVERS = "water/hydrorivers/HydroRIVERS_v10_na_shp.zip"
COUNTRIES = "outlines/natural_earth/ne_10m_admin_0_countries_lakes.zip"
HEIGHTS = "elevation/usgs_3dep_1arcsec"
LAND_COVER = "land_cover/nlcd_2021"
RIVER_MM2 = 630                    # rivers drawn as lines: those that drain at least this much on the print (judged on Iowa: 2,000 km2 at 1 : 1.78 million)
NLCD = ("https://www.mrlc.gov/geoserver/mrlc_download/wcs?service=WCS&version=2.0.1&request=GetCoverage&coverageId=mrlc_download__NLCD_2021_Land_Cover_L48"
        "&format=image/geotiff&subset=X({},{})&subset=Y({},{})")
USGS = "https://prd-tnm.s3.amazonaws.com/StagedProducts"
FIXED_BYTES = 3_249_332 + 66_335_898                  # outlines and rivers, the same for every state

HEAD = """# Sources: {name}

Made by the app for a map of {states}. The files are the original downloads, kept as they came (packed ones too), in the repository's `sources` folder, which
all projects share: each file is there once, and only those listed here are used for this map. Everything made from them is in `interim` and can be made
again; your own files (hand edits) are in the project folder.

Format, for people and for the tiler: each `## ` heading is a path in the `sources` folder (a folder ends in `/`, and gives what its files have in
common), followed by `- key: value` lines:
- `url`: direct download. `page`: where to find it by hand, what to look for there in brackets.
- `login`: an account is needed, or `manual`: another reason why a program can't download it. The tiler then says how to get it by hand.
- `size` (bytes) and `sha256`: to check a download. `about`: bytes to expect as long as these aren't known; the first download fills them in.
- `varies`: why they may differ the next time; then they aren't checked. `downloaded`: date.
- `what`, `used by`, `licence`, `cite`, `note`: for people.

## outlines/us_states/cb_2023_us_state_500k.zip
- url: https://www2.census.gov/geo/tiger/GENZ2023/shp/cb_2023_us_state_500k.zip
- page: https://www.census.gov/geographies/mapping-files/time-series/geo/cartographic-boundary.html
- what: US Census Bureau cartographic boundary file: states, 1:500,000, 2023
- used by: LAND_SOURCE, with LAND_WHERE; the ocean border is its outline (OCEAN_MARGIN_MM = 0)
- licence: public domain (US government)
- size: 3249332
- sha256: 4a9b4f5cf993cd23738ac49b58fbb556f1f097fcf5e404a9dc10348dd41f7432

## water/hydrorivers/HydroRIVERS_v10_na_shp.zip
- url: https://data.hydrosheds.org/file/HydroRIVERS/HydroRIVERS_v10_na_shp.zip
- page: https://www.hydrosheds.org/products/hydrorivers
- what: HydroRIVERS v1.0, North America: rivers as lines, with UPLAND_SKM (catchment, km2) and ORD_STRA
- used by: WATER_LINES_SOURCE, with WATER_LINES_WHERE
- licence: HydroSHEDS licence: free, with attribution (see its technical documentation)
- cite: Lehner, B., Grill G. (2013). Hydrological Processes, 27(15): 2171-2186
- size: 66335898
- sha256: 47c2e30041b1a6e07ba3c1d82f07c70f2bfdd376a263153699902cf96ea006ea

## land_cover/nlcd_2021/
- page: https://www.mrlc.gov/data (NLCD 2021 Land Cover, CONUS)
- what: NLCD 2021 land cover, 30 m, EPSG:5070, in squares of 150 km (classes: 41-43 forest, 52 shrub, 71 grassland, 81 pasture/hay, 82 crops, 95 wetland, ...)
- used by: ALL_VEG_SOURCE, FOREST_SOURCE, CROPS_SOURCE
- licence: public domain (US government)
- varies: made by the service on request: the same request may not give the same bytes

## elevation/usgs_3dep_1arcsec/
- page: https://apps.nationalmap.gov/downloader/ (Elevation Products (3DEP), 1 arc-second DEM, current)
- what: USGS 3DEP 1 arc-second DEM (about 30 m), 1 x 1 degree tiles
- used by: DEM_SOURCES
- licence: public domain (US government)
"""

COUNTRIES_BYTES = 5_103_737
COUNTRIES_ENTRY = f"""## {COUNTRIES}
- url: https://naciscdn.org/naturalearth/10m/cultural/ne_10m_admin_0_countries_lakes.zip
- page: https://www.naturalearthdata.com/downloads/10m-cultural-vectors/10m-admin-0-countries/ (without large lakes)
- what: Natural Earth 1:10 million: countries, without the big lakes
- used by: OCEAN_NEIGHBOURS: the strip of sea stays off Canada and Mexico
- licence: public domain
- size: {COUNTRIES_BYTES}
- sha256: 3f1596b05b4a19bd97f3a54731497cffbb4dbed4cda494084e73dd6dd3d37264
"""


@cache
def data():
    return json.loads((ROOT / "configs" / "us_states.json").read_text(encoding="utf-8"))


def names():
    """{code: name}, by name."""
    return {code: s["name"] for code, s in data()["states"].items()}


def on_a_coast(states):
    """Does any of them lie on the sea or a Great Lake?"""
    return any(data()["states"][s]["coast"] for s in states)


def in_words(states):
    words = [names()[s] for s in states]
    return " and ".join([", ".join(words[:-1]), words[-1]] if len(words) > 1 else words)


def _pieces(states):
    """(height tiles, land cover squares), each once: neighbours share some."""
    picked = [data()["states"][s] for s in states]
    return sorted({t for s in picked for t in s["dem"]}), sorted({tuple(c) for s in picked for c in s["nlcd"]})


def _square_bytes():
    return (data()["nlcd_cell"] // 30) ** 2               # a byte per cell of 30 m


def download_bytes(states, sea=False):
    dem, nlcd = _pieces(states)
    return (FIXED_BYTES + (COUNTRIES_BYTES if sea else 0) + sum(data()["dem_bytes"][t] for t in dem) + len(nlcd) * _square_bytes()
            + sum(data()["states"][s]["water_bytes"] for s in states))


def bytes_here(states, sea=False):
    """How much of that another project has brought already."""
    root = shared_folder()
    return sum(f.about_size for ds in fetch.parse(sources_list("", states, sea)) for f in ds.files if (root / f.path).is_file())


def _bounds(states):
    boxes = [data()["states"][s]["bounds"] for s in states]
    return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)


def projection(states):
    """An equal-area conic projection centred on the area: north is up in its middle, and nothing is stretched much."""
    x0, y0, x1, y1 = _bounds(states)
    sixth = (y1 - y0) / 6
    return (f"+proj=aea +lat_1={y0 + sixth:.2f} +lat_2={y1 - sixth:.2f} +lat_0={(y0 + y1) / 2:.2f} +lon_0={(x0 + x1) / 2:.2f} "
            f"+datum=NAD83 +units=m +no_defs")


def rough_scale(states, print_mm):
    """1 : this, with the longer side print_mm long; a little off, because it is worked out from the degrees the area reaches to."""
    crs = parse_crs(projection(states))
    x0, y0, x1, y1 = Transformer.from_crs(crs.geodetic_crs, crs, always_xy=True).transform_bounds(*_bounds(states))
    return max(x1 - x0, y1 - y0) * 1000 / print_mm


def smallest_river_km2(scale):
    """Catchment from which a river is drawn. HydroRIVERS starts at 10 km2."""
    km2 = RIVER_MM2 * (scale / 1e6) ** 2
    digits = 1 - math.floor(math.log10(km2))
    return max(10, int(round(km2, digits)))


def sources_list(name, states, sea=False):
    """The text of SOURCES.md. sea: with what a strip of sea needs."""
    dem, nlcd = _pieces(states)
    cell, offset = data()["nlcd_cell"], data()["nlcd_offset"]
    out = [HEAD.format(name=name, states=in_words(states))] + ([COUNTRIES_ENTRY] if sea else [])
    for t in dem:
        out.append(f"## {HEIGHTS}/USGS_1_{t}.tif\n- url: {USGS}/Elevation/1/TIFF/current/{t}/USGS_1_{t}.tif\n- about: {data()['dem_bytes'][t]}\n")
    for i, j in nlcd:
        x, y = i * cell + offset, j * cell + offset
        out.append(f"## {LAND_COVER}/nlcd_2021_{i}_{j}.tif\n- url: {NLCD.format(x, x + cell, y, y + cell)}\n- about: {_square_bytes()}\n")
    for s in states:
        state = data()["states"][s]
        out.append(f"## {_water(s)}\n- url: {USGS}/Hydrography/NHD/State/GPKG/NHD_H_{state['water']}_State_GPKG.zip\n"
                   f"- page: https://www.usgs.gov/national-hydrography/access-national-hydrography-products\n"
                   f"- what: USGS National Hydrography Dataset (high resolution), {state['name']}\n"
                   f"- used by: WATER_SOURCE: layers NHDWaterbody and NHDArea, FType 390 lake/pond, 436 reservoir, 460 stream/river\n"
                   f"- licence: public domain (US government)\n- about: {state['water_bytes']}\n")
    return "\n".join(out)


def _water(state):
    return f"water/nhd/NHD_H_{data()['states'][state]['water']}_State_GPKG.zip"


def fill(project, states, print_mm, sea_mm=0):
    """Set up a new, empty project for these states, and save it. sea_mm: width of a strip of sea along the coasts, 0 = none."""
    states = sorted(states, key=names().get)
    for stage in ("all_veg", "forest", "crops", "water"):
        project.add_stage(stage)
    project.set("CRS", projection(states))
    project.set("PRINT_SIZE_MM", float(print_mm))
    project.set("CROPS_FILAMENT", 7, section="vegetation")

    def prep(section, **values):
        for key, value in values.items():
            project.set(key, value, "prep", section)

    def source(path):
        return project.to_setting(shared_folder(project.folder) / path)
    codes = ", ".join(f"'{s}'" for s in states)
    prep("ocean_border", OCEAN_MARGIN_MM=0.0, OCEAN_JOIN_ISLANDS_MM=2.0, OCEAN_MIN_PART_MM2=25.0)
    if sea_mm:
        prep("ocean_border", OCEAN_SEA_MM=float(sea_mm), OCEAN_NEIGHBOURS=source(COUNTRIES), OCEAN_NEIGHBOURS_WHERE="ADM0_A3 <> 'USA'")
    prep("land_mask", LAND_SOURCE=source(OUTLINES), LAND_WHERE=f"STUSPS IN ({codes})")
    prep("dem", DEM_SOURCES=[source(HEIGHTS)])
    prep("all_veg", ALL_VEG_SOURCE=source(LAND_COVER), ALL_VEG_CLASSES=[52, 71, 95])
    prep("forest", FOREST_SOURCE=source(LAND_COVER))
    prep("crops", CROPS_SOURCE=source(LAND_COVER))
    water = [source(_water(s)) for s in states]
    prep("water", WATER_SOURCE=water[0] if len(water) == 1 else water, WATER_SOURCE_LAYER=["NHDWaterbody", "NHDArea"],
         WATER_WHERE="FType IN (390, 436, 460)", WATER_LINES_SOURCE=source(RIVERS),
         WATER_LINES_WHERE=f"UPLAND_SKM >= {smallest_river_km2(rough_scale(states, print_mm))}")
    try:
        (project.folder / fetch.LIST).write_text(sources_list(project.name, states, bool(sea_mm)), encoding="utf-8", newline="\n")
    except OSError as e:
        raise ProjectError(f"The list of sources can't be written: {e}")
    project.save()
