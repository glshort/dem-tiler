"""New projects for one or more US states (all 50 and DC): their list of source data and the settings that go with it. No Qt in here.

One recipe for all of them; what differs from state to state is in configs/us_states.json, made by tools/make_us_states.py."""
import json
import math
import re
from functools import cache

from pyproj import Transformer

from tiler.core import fetch
from tiler.core.common import parse_crs
from tiler.core.sources import shared_folder
from tiler.ui.project import ROOT, ProjectError

NAME = "US states"                 # REGION_TEMPLATE of its projects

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
  A file with a `url` whose `login` names an account the app knows (NASA Earthdata) downloads by itself once that login is stored in App settings.
- `size` (bytes) and `sha256`: to check a download. `about`: bytes to expect as long as these aren't known; the first download fills them in.
- `varies`: why they may differ the next time; then they aren't checked. `downloaded`: date.
- `what`, `used by`, `licence`, `cite`, `note`: for people.

## outlines/us_states/cb_2023_us_state_500k.zip
- url: https://www2.census.gov/geo/tiger/GENZ2023/shp/cb_2023_us_state_500k.zip
- page: https://www.census.gov/geographies/mapping-files/time-series/geo/cartographic-boundary.html
- what: US Census Bureau cartographic boundary file: states, 1:500,000, 2023
- used by: LAND_SOURCE, with LAND_WHERE (but Alaska alone: the DNR coastline); UNMAPPED_SOURCE (the other states), if the map shows the land around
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
- used by: BORDER_NEIGHBOURS: the strip of sea stays off Canada and Mexico; or UNMAPPED_SOURCE: the countries around but Canada (Mexico, Russia, ...)
- licence: public domain
- size: {COUNTRIES_BYTES}
- sha256: 3f1596b05b4a19bd97f3a54731497cffbb4dbed4cda494084e73dd6dd3d37264
"""

# The land around the state: Canada in detail (Statistics Canada's own site turns programs away)
CANADA = "outlines/canada_provinces/lpr_000b21a_e.zip"
CANADA_BYTES = 133_730_024
CANADA_ENTRY = f"""## {CANADA}
- url: https://www12.statcan.gc.ca/census-recensement/2021/geo/sip-pis/boundary-limites/files-fichiers/lpr_000b21a_e.zip
- page: https://www12.statcan.gc.ca/census-recensement/2021/geo/sip-pis/boundary-limites/index2021-eng.cfm?year=21 (provinces/territories, cartographic boundary file, shapefile)
- what: Statistics Canada 2021 census, provinces and territories (cartographic boundary file)
- used by: UNMAPPED_SOURCE: Canada, as land around the state
- licence: Statistics Canada Open Licence
- manual: the site refuses scripted downloads
- size: {CANADA_BYTES}
- sha256: d28bbb15d7b49e3d1828755a5f1b4ebcee699ad70efe8b0f1b902d29ebffd20b
"""

# Alaska alone: the state's own coastline, 1:63,360, read from its map service
DNR = "outlines/alaska_coast_dnr/Alaska_excluding_small_islands.json"
DNR_BYTES = 64_072_837                # as it came on 2026-12-17
DNR_ENTRY = f"""## {DNR}
- service: https://arcgis.dnr.alaska.gov/arcgis/rest/services/OpenData/Physical_AlaskaCoast/MapServer/0
- page: https://gis.data.alaska.gov (Alaska Coastline, layer "Alaska excluding small islands 1:63,360")
- what: Alaska Department of Natural Resources coastline, "Alaska excluding small islands 1:63,360" (polygons, Alaska Albers), as Esri JSON
- used by: LAND_SOURCE, and through it the outermost border
- licence: Alaska DNR open data
- varies: made by the map service on request, so its bytes differ each time
- about: {DNR_BYTES}
"""

# Alaska alone: lakes and rivers from 3DHP, NHD's successor, drawn from the IfSAR heights (with other states NHD: the attributes differ)
HYDRO_3DHP = "water/3dhp/3dhp_all_Alaska_20260112_GPKG.zip"
HYDRO_3DHP_BYTES = 3_399_862_311
HYDRO_3DHP_ENTRY = f"""## {HYDRO_3DHP}
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Hydrography/3DHP/Annual/GPKG/3dhp_all_GPKG_FY26_Alaska_20260112/3dhp_all_Alaska_20260112_GPKG.zip
- page: https://www.usgs.gov/3d-hydrography-program
- what: USGS 3D Hydrography Program (3DHP), Alaska, release 2026-01-12
- used by: WATER_SOURCE, layer hydro_3dhp_all_waterbody, WATER_WHERE = "featuretypelabel IN ('Lake', 'River')"
- licence: public domain (US government)
- size: {HYDRO_3DHP_BYTES}
- sha256: 876b2ede18ecf3aa7dc936d8c34c6f781efc7c6f928d2abe808f2fb46845247d
"""

# Glacier outlines; both need a NASA Earthdata login
ALASKA_ICE = "ice/alaska_glaciers_2020/AK_2020_overall_glacier_covered_area.shp"
ALASKA_ICE_BYTES = 52_101_844 + 114_284 + 13_688_609 + 433
ALASKA_ICE_ENTRY = """## ice/alaska_glaciers_2020/
- page: https://nsidc.org/data/g10040 (Glacier Covered Area for the State of Alaska, 1985-2020, v1)
- login: NASA Earthdata
- what: 2020 overall glacier covered area (AK_2020_overall_glacier_covered_area)
- used by: ICE_SOURCE
- cite: doi:10.7265/8esq-w553
- note: one shapefile, offered as separate files: all four are needed

## ice/alaska_glaciers_2020/AK_2020_overall_glacier_covered_area.shp
- size: 52101844
- sha256: 1cdc33738f34a3d31cfbb0a50dc31465f4dd1168366ee1c713fb3b2482348a8f

## ice/alaska_glaciers_2020/AK_2020_overall_glacier_covered_area.shx
- size: 114284
- sha256: 9a9e71d11603eeb0630565b552b837984eef6cf5abcae33e82700c34a8ab7992

## ice/alaska_glaciers_2020/AK_2020_overall_glacier_covered_area.dbf
- size: 13688609
- sha256: 828649e95cdc713558e5d61a224827f5d3cf90d58c7a98ca811e90776ad7c69f

## ice/alaska_glaciers_2020/AK_2020_overall_glacier_covered_area.prj
- size: 433
- sha256: 0f5829bc66b6e00ab5312f33557e28fb8d122265c315a738a2e70ada6aa2228b
"""
# The West's glaciers and perennial snowfields: one small open file for WA, OR, CA, ID, MT, WY, CO and NV. Its server refuses programs (403),
# so it is taken in by hand (browser, no login).
WEST_ICE_ZIP = "ice/glaciers_american_west/Glacier_Outlines_24K.zip"
WEST_ICE = WEST_ICE_ZIP + "/Glacier_Outlines_24K.shp"
WEST_ICE_BYTES = 7_552_384
WEST_ICE_ENTRY = f"""## {WEST_ICE_ZIP}
- page: https://pdxscholar.library.pdx.edu/geology_data/4/ (Data Sets: Glacier_Outlines_24K.zip)
- manual: the server refuses programs; download it in a browser (no login)
- what: Glaciers and perennial snowfields of the American West (1 : 24,000 maps, revised on NAIP imagery), 5,036 outlines
- used by: ICE_SOURCE
- licence: CC0 1.0
- cite: Fountain, A. G., Glenn, B. and Basagic, H. J. (2023). Data From: The Geography of Glaciers and Perennial Snowfields in the American West. Portland State University, Geology Faculty Datasets 4. https://doi.org/10.15760/geology-data.04
- size: {WEST_ICE_BYTES}
- sha256: 550F2A813A8A038140214C999C1A8C9F3E5224132B84FE04A60D49C72B2A8FB4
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


def alaska_alone(states):
    return list(states) == ["AK"]


def near_canada(states):
    return any(data()["states"][s]["canada"] for s in states)


def land_around(states):
    """The land around these states, for the unmapped stage: [(path in the shared folder, filter, its SOURCES.md entry)]."""
    codes = ", ".join(f"'{s}'" for s in states)
    return [*([(OUTLINES, f"STUSPS NOT IN ({codes})", None)] if not set(states) <= {"AK", "HI"} else []),   # neighbouring states
            *([(CANADA, "", CANADA_ENTRY)] if near_canada(states) else []),
            (COUNTRIES, "ADM0_A3 NOT IN ('USA', 'CAN')", COUNTRIES_ENTRY)]                                  # Mexico, Russia, ...


def states_of(project):
    """The states a project of this template is for: from LAND_WHERE, or Alaska alone with the DNR coastline; [] if neither says."""
    where = project.get("LAND_WHERE", "", "prep") or ""
    if m := re.search(r"STUSPS\s+(?:IN\s*\(([^)]*)\)|=\s*('[A-Z]{2}'))", where, re.I):
        return [s for s in re.findall(r"'([A-Z]{2})'", m[1] or m[2]) if s in data()["states"]]
    return ["AK"] if str(project.get("LAND_SOURCE", "", "prep") or "").endswith(DNR) else []


def neighbours(project):
    """For the unmapped stage added to a project of this template: what land_around gives for its states; [] if they aren't known."""
    states = states_of(project)
    return land_around(states) if states else []


def glaciers(states):
    """The glacier inventories these states need: "alaska", "west"."""
    return sorted({data()["states"][s]["glaciers"] for s in states} - {""})


def has_unknown_sizes(states):
    """Are there files on the list whose size isn't known before they come? None since the West's glaciers replaced RGI."""
    return False


def download_bytes(states, sea=False, around=False):
    """Without heights and land cover: the stages that collect them find those for the map. Files of unknown size count 0."""
    kinds = glaciers(states)
    return (FIXED_BYTES + (COUNTRIES_BYTES if sea or around else 0) + (CANADA_BYTES if around and near_canada(states) else 0)
            + (DNR_BYTES if alaska_alone(states) else 0) + (ALASKA_ICE_BYTES if "alaska" in kinds else 0) + (WEST_ICE_BYTES if "west" in kinds else 0)
            + sum(RIVER_FILES[r][1] for r in river_regions(states))
            + (HYDRO_3DHP_BYTES if alaska_alone(states) else sum(data()["states"][s]["water_bytes"] for s in states)))


def bytes_here(states, sea=False, around=False):
    """How much of that another project has brought already."""
    root = shared_folder()
    return sum(f.about_size or 0 for ds in fetch.parse(sources_list("", states, sea, around)) for f in ds.files if (root / f.path).is_file())


def by_hand(states, around=False):
    """Names of the datasets on the list that have to be downloaded by hand (with a login, or in a browser)."""
    return ([*(["Statistics Canada's provinces"] if around and near_canada(states) else []),
             *(["Alaska's glacier outlines (NASA Earthdata login)"] if "alaska" in glaciers(states) else []),
             *(["glacier outlines of the American West (browser, no login)"] if "west" in glaciers(states) else [])])


def _bounds(states):
    boxes = [data()["states"][s]["bounds"] for s in states]
    return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)


STANDARD = {("AK",): "EPSG:3338"}                         # a standard projection where there is one for the area: Alaska Albers


def projection(states):
    """The area's standard projection if it has one (STANDARD); else an equal-area conic projection centred on the area: north is up in its
    middle, and nothing is stretched much."""
    if standard := STANDARD.get(tuple(sorted(states))):
        return standard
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


def sources_list(name, states, sea=False, around=False):
    """The text of SOURCES.md. sea: with what a strip of sea needs; around: with the land around the states."""
    kinds = glaciers(states)
    out = [HEAD.format(name=name, states=in_words(states)), *map(rivers_entry, river_regions(states)),
           *([COUNTRIES_ENTRY] if sea or around else []), *([CANADA_ENTRY] if around and near_canada(states) else []),
           *([DNR_ENTRY] if alaska_alone(states) else []), *([ALASKA_ICE_ENTRY] if "alaska" in kinds else []),
           *([WEST_ICE_ENTRY] if "west" in kinds else []), *([HYDRO_3DHP_ENTRY] if alaska_alone(states) else [])]
    for s in ([] if alaska_alone(states) else states):
        state = data()["states"][s]
        out.append(f"## {_water(s)}\n- url: {USGS}/Hydrography/NHD/State/GPKG/NHD_H_{state['water']}_State_GPKG.zip\n"
                   f"- page: https://www.usgs.gov/national-hydrography/access-national-hydrography-products\n"
                   f"- what: USGS National Hydrography Dataset (high resolution), {state['name']}\n"
                   f"- used by: WATER_SOURCE: layers NHDWaterbody and NHDArea, FType 390 lake/pond, 436 reservoir, 460 stream/river\n"
                   f"- licence: public domain (US government)\n- about: {state['water_bytes']}\n")
    return "\n".join(out)


def _water(state):
    return f"water/nhd/NHD_H_{data()['states'][state]['water']}_State_GPKG.zip"


def fill(project, states, print_mm, sea_mm=0, around=False):
    """Set up a new, empty project for these states, and save it. sea_mm: width of a strip of sea along the coasts, 0 = none.
    around: the map goes on past the state line, with the land around in one plain colour and sea all round (a margin of BORDER_MARGIN_MM);
    sea_mm then counts for nothing."""
    states = sorted(states, key=names().get)
    kinds = glaciers(states)
    for stage in ("all_veg", "forest", "crops", *(["ice"] if kinds else []), "water", *(["unmapped"] if around else [])):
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
    prep("info", REGION=in_words(states), REGION_TEMPLATE=NAME)
    if around:                                            # the border around the land as new projects have it (Alaska's own recipe)
        sea_mm = 0
        files, wheres = zip(*[(source(path), where) for path, where, _ in land_around(states)])
        prep("unmapped", UNMAPPED_SOURCE=files[0] if len(files) == 1 else list(files),
             UNMAPPED_WHERE=wheres[0] if len(wheres) == 1 else list(wheres))
    else:
        prep("outer_border", BORDER_MARGIN_MM=0.0, BORDER_JOIN_ISLANDS_MM=2.0, BORDER_MIN_PART_MM2=25.0)
    if sea_mm:
        prep("outer_border", BORDER_SEA_MM=float(sea_mm), BORDER_NEIGHBOURS=source(COUNTRIES), BORDER_NEIGHBOURS_WHERE="ADM0_A3 <> 'USA'")
    if alaska_alone(states):
        prep("land_mask", LAND_SOURCE=source(DNR))
    else:
        prep("land_mask", LAND_SOURCE=source(OUTLINES), LAND_WHERE=f"STUSPS IN ({codes})")
    if kinds:
        ice = [source({"alaska": ALASKA_ICE, "west": WEST_ICE}[k]) for k in kinds]
        prep("ice", ICE_SOURCE=ice[0] if len(ice) == 1 else ice)
    if alaska_alone(states):
        prep("water", WATER_SOURCE=source(HYDRO_3DHP), WATER_SOURCE_LAYER="hydro_3dhp_all_waterbody", WATER_WHERE="featuretypelabel IN ('Lake', 'River')")
    else:
        water = [source(_water(s)) for s in states]
        prep("water", WATER_SOURCE=water[0] if len(water) == 1 else water, WATER_SOURCE_LAYER=["NHDWaterbody", "NHDArea"],
             WATER_WHERE="FType IN (390, 436, 460)")
    lines = [source(rivers(r)) for r in river_regions(states)]
    if lines:                                             # Hawaii: none
        prep("water", WATER_LINES_SOURCE=lines[0] if len(lines) == 1 else lines,
             WATER_LINES_WHERE=f"UPLAND_SKM >= {smallest_river_km2(rough_scale(states, print_mm))}")
    try:
        (project.folder / fetch.LIST).write_text(sources_list(project.name, states, bool(sea_mm), around), encoding="utf-8", newline="\n")
    except OSError as e:
        raise ProjectError(f"The list of sources can't be written: {e}")
    project.save()
