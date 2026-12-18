"""New projects for one or more US states (all 50 and DC): their list of source data and the settings that go with it. No Qt in here.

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
COUNTRIES = "outlines/natural_earth/ne_10m_admin_0_countries_lakes.zip"
RIVER_MM2 = 630                    # rivers drawn as lines: those that drain at least this much on the print (judged on Iowa: 2,000 km2 at 1 : 1.78 million)
USGS = "https://prd-tnm.s3.amazonaws.com/StagedProducts"
FIXED_BYTES = 3_249_332                               # the outlines, the same for every state


def rivers(region):
    return f"water/hydrorivers/HydroRIVERS_v10_{region}_shp.zip"


# HydroRIVERS regions: bytes and what to check them with (the Arctic one's sha256 is written in after its first download)
RIVER_FILES = {"na": ("North America", 66_335_898, "size: 66335898\n- sha256: 47c2e30041b1a6e07ba3c1d82f07c70f2bfdd376a263153699902cf96ea006ea"),
               "ar": ("Arctic (North America north of about 60 N, Alaska's Yukon and Kuskokwim)", 22_048_523, "about: 22048523")}


def rivers_entry(region):
    what, _, check = RIVER_FILES[region]
    return (f"## {rivers(region)}\n- url: https://data.hydrosheds.org/file/HydroRIVERS/HydroRIVERS_v10_{region}_shp.zip\n"
            f"- page: https://www.hydrosheds.org/products/hydrorivers\n"
            f"- what: HydroRIVERS v1.0, {what}: rivers as lines, with UPLAND_SKM (catchment, km2) and ORD_STRA\n"
            f"- used by: WATER_LINES_SOURCE, with WATER_LINES_WHERE\n"
            f"- licence: HydroSHEDS licence: free, with attribution (see its technical documentation)\n"
            f"- cite: Lehner, B., Grill G. (2013). Hydrological Processes, 27(15): 2171-2186\n- {check}\n")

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
- used by: LAND_SOURCE, with LAND_WHERE; the outermost border is its outline (BORDER_MARGIN_MM = 0)
- licence: public domain (US government)
- size: 3249332
- sha256: 4a9b4f5cf993cd23738ac49b58fbb556f1f097fcf5e404a9dc10348dd41f7432

Heights and land cover are not listed here: the stages "Collect source DEMs" and "Collect land cover" find them for the map (`interim/dem_plan.json`
and `interim/cover_plan.json` say which).
"""

COUNTRIES_BYTES = 5_103_737
COUNTRIES_ENTRY = f"""## {COUNTRIES}
- url: https://naciscdn.org/naturalearth/10m/cultural/ne_10m_admin_0_countries_lakes.zip
- page: https://www.naturalearthdata.com/downloads/10m-cultural-vectors/10m-admin-0-countries/ (without large lakes)
- what: Natural Earth 1:10 million: countries, without the big lakes
- used by: BORDER_NEIGHBOURS: the strip of sea stays off Canada and Mexico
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


def river_regions(states):
    """The HydroRIVERS regions these states' rivers are in, in a fixed order."""
    wanted = {r for s in states for r in data()["states"][s]["rivers"]}
    return [r for r in RIVER_FILES if r in wanted]


def download_bytes(states, sea=False):
    """Without heights and land cover: the stages that collect them find those for the map."""
    return (FIXED_BYTES + (COUNTRIES_BYTES if sea else 0) + sum(RIVER_FILES[r][1] for r in river_regions(states))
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
    out = [HEAD.format(name=name, states=in_words(states)), *map(rivers_entry, river_regions(states))] + ([COUNTRIES_ENTRY] if sea else [])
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
    prep("info", REGION=in_words(states), REGION_TEMPLATE="US states")
    prep("outer_border", BORDER_MARGIN_MM=0.0, BORDER_JOIN_ISLANDS_MM=2.0, BORDER_MIN_PART_MM2=25.0)
    if sea_mm:
        prep("outer_border", BORDER_SEA_MM=float(sea_mm), BORDER_NEIGHBOURS=source(COUNTRIES), BORDER_NEIGHBOURS_WHERE="ADM0_A3 <> 'USA'")
    prep("land_mask", LAND_SOURCE=source(OUTLINES), LAND_WHERE=f"STUSPS IN ({codes})")
    water = [source(_water(s)) for s in states]
    prep("water", WATER_SOURCE=water[0] if len(water) == 1 else water, WATER_SOURCE_LAYER=["NHDWaterbody", "NHDArea"],
         WATER_WHERE="FType IN (390, 436, 460)")
    lines = [source(rivers(r)) for r in river_regions(states)]
    if lines:                                             # Hawaii: none
        prep("water", WATER_LINES_SOURCE=lines[0] if len(lines) == 1 else lines,
             WATER_LINES_WHERE=f"UPLAND_SKM >= {smallest_river_km2(rough_scale(states, print_mm))}")
    try:
        (project.folder / fetch.LIST).write_text(sources_list(project.name, states, bool(sea_mm)), encoding="utf-8", newline="\n")
    except OSError as e:
        raise ProjectError(f"The list of sources can't be written: {e}")
    project.save()
