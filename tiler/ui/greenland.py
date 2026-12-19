"""A new project for Greenland: its list of source data and the settings that go with it. No Qt in here.

Coast and glaciers from GIMP's 2020 masks (NSIDC-0714 v1.2), both drawn from the same Landsat 8 scenes, so ice and coast agree at the calving
fronts; floating ice tongues count as land and ice, as GIMP, BedMachine and PROMICE have it. Polar stereographic north (EPSG:3413), their own
projection. The masks come in three cell sizes; the stages take the coarsest that is fine enough for the print, and download only that one."""
from tiler.core import accounts
from tiler.core.fetch import size_text
from tiler.core.sources import shared_folder
from tiler.ui import us_states
from tiler.ui.project import ProjectError

NAME = "Greenland"
CODES = ("GL",)                  # ISO 3166: the places it makes projects for
CRS = "EPSG:3413"
CELLS = [90, 30, 15]               # m: GIMP's sizes; 90 m is one file per mask, the others 36 tiles of 249.3 x 450 km
TILES = [f"tile{r}_{c}" for r in range(6) for c in range(6)]
NSIDC = "https://data.nsidc.earthdatacloud.nasa.gov/nsidc-cumulus-prod-protected/MEASURES/NSIDC-0714/1/2020/07/01"
OCEAN = "outlines/gimp_2020_ocean"
ICE = "ice/gimp_2020_ice"
OSM = "water/osm_greenland/greenland-latest-free.shp.zip"
OSM_WATER = f"{OSM}/gis_osm_water_a_free_1.shp"
# bytes as they came on 2026-12-18 (90 m) or as NASA's catalogue gives them for both masks together (30 m, 15 m)
BYTES = {90: {"Ocean": 4_233_888, "Ice": 5_026_072}, 30: 69_000_000, 15: 253_000_000}
OSM_BYTES = 58_671_554

GIMP_ABOUT = """- page: https://nsidc.org/data/nsidc-0714/versions/1 (2020 masks)
- what: MEaSUREs Greenland Ice Mapping Project (GIMP) {what} Mask, version 1.2, 2020 (Landsat 8, July to October 2020, digitized by hand), {cells} m
- used by: {used}, with {key}_VALUES; {key}_CELLS picks the size
- licence: NASA data, free to use with citation
- login: NASA Earthdata
- cite: Howat, I. 2017. MEaSUREs Greenland Ice Mapping Project (GIMP) Land Ice and Ocean Classification Mask, Version 1. Boulder, Colorado USA. NASA National Snow and Ice Data Center Distributed Active Archive Center. https://doi.org/10.5067/B8X58MQBFUPA. And: Howat, I. M., A. Negrete, and B. E. Smith. 2014. The Greenland Ice Mapping Project (GIMP) land classification and surface elevation data sets, The Cryosphere. 8. 1509-1518. https://doi.org/10.5194/tc-8-1509-2014
- note: one folder per cell size (90m, 30m, 15m); a map downloads only the one its scale needs
"""

HEAD = """# Sources: {name}

Made by the app for a map of Greenland. The files are the original downloads, kept as they came (packed ones too), in the `Sources` folder all
projects share: each file is there once, and only those listed here are used for this map. Everything made from them is in `interim` and can be made
again; your own files (hand edits) are in the project folder.

Format, for people and for the tiler: each `## ` heading is a path in the `Sources` folder (a folder ends in `/`, and gives what its files have in
common), followed by `- key: value` lines:
- `url`: direct download. `page`: where to find it by hand, what to look for there in brackets.
- `login`: an account is needed, or `manual`: another reason why a program can't download it. The tiler then says how to get it by hand.
  A file with a `url` whose `login` names an account the app knows (NASA Earthdata) downloads by itself once that login is stored in App settings.
- `size` (bytes) and `sha256`: to check a download. `about`: bytes to expect as long as these aren't known; the first download fills them in.
- `varies`: why they may differ the next time; then they aren't checked. `downloaded`: date.
- `what`, `used by`, `licence`, `cite`, `note`: for people.

Heights and land cover are not listed here: the stages "Collect source DEMs" and "Collect land cover" find them for the map (`interim/dem_plan.json`
and `interim/cover_plan.json` say which).
"""

OSM_ENTRY = f"""## {OSM}
- url: https://download.geofabrik.de/north-america/greenland/greenland-latest-free.shp.zip
- page: https://download.geofabrik.de/north-america/greenland.html (Shapefile, .shp.zip)
- what: OpenStreetMap data for Greenland, as Geofabrik extracts it; the layer gis_osm_water_a_free_1 holds lakes, reservoirs and wide rivers
- used by: WATER_SOURCE, with WATER_WHERE
- licence: Open Database License (ODbL): free, with attribution
- cite: Map data (c) OpenStreetMap contributors, https://www.openstreetmap.org/copyright
- varies: Geofabrik makes it anew every day
- about: {OSM_BYTES}
"""


def folder(kind):
    """kind: Ocean or Ice."""
    return OCEAN if kind == "Ocean" else ICE


def file_name(kind, cell, tile=None):
    return f"Gimp{kind}Mask_{cell}m_2020_{tile + '_' if tile else ''}v1.2.tif"


def files(kind, cell):
    """Paths below the shared folder of one mask at one cell size."""
    return [f"{folder(kind)}/{cell}m/{file_name(kind, cell, t)}" for t in ([None] if cell == 90 else TILES)]


def gimp_entries(kind):
    used = {"Ocean": "LAND_SOURCE (land = 0), and through it the outermost border", "Ice": "ICE_SOURCE (ice = 1)"}[kind]
    out = [f"## {folder(kind)}/\n" + GIMP_ABOUT.format(what={"Ocean": "Ocean", "Ice": "Land Ice"}[kind], cells=", ".join(map(str, CELLS)), used=used,
                                                        key={"Ocean": "LAND_SOURCE", "Ice": "ICE_SOURCE"}[kind])]
    for cell in CELLS:
        for path in files(kind, cell):
            size = f"- size: {BYTES[cell][kind]}\n" if cell == 90 else ""
            out.append(f"## {path}\n- url: {NSIDC}/{path.rsplit('/', 1)[1]}\n{size}")
    return out


CANADA_ENTRY = us_states.CANADA_ENTRY.replace("- used by: UNMAPPED_SOURCE: Canada, as land around the state",
                                              "- used by: UNMAPPED_SOURCE: Canada (Ellesmere and Baffin Island), as land around Greenland")
COUNTRIES_ENTRY = (us_states.COUNTRIES_ENTRY.split("- used by:")[0] + "- used by: UNMAPPED_SOURCE: the countries around but Greenland and Canada "
                   "(Iceland, Svalbard)\n" + us_states.COUNTRIES_ENTRY.split("- used by:")[1].split("\n", 1)[1])


def neighbours(project=None):
    """The land around Greenland, for the unmapped stage: [(path in the shared folder, filter, its SOURCES.md entry)]."""
    return [(us_states.CANADA, "", CANADA_ENTRY), (us_states.COUNTRIES, "ADM0_A3 NOT IN ('GRL', 'CAN')", COUNTRIES_ENTRY)]


def sources_list(name):
    return "\n".join([HEAD.format(name=name), *gimp_entries("Ocean"), *gimp_entries("Ice"), OSM_ENTRY, CANADA_ENTRY, COUNTRIES_ENTRY])


def download_bytes(cell=90):
    """Bytes to download for a map whose masks come at this cell size (heights and land cover not counted); Statistics Canada's file is by hand."""
    gimp = sum(BYTES[90].values()) if cell == 90 else BYTES[cell]
    return gimp + OSM_BYTES + us_states.COUNTRIES_BYTES


def bytes_here():
    """Of download_bytes(90), what the shared folder holds already."""
    root = shared_folder()
    paths = [*files("Ocean", 90), *files("Ice", 90), OSM, us_states.COUNTRIES]
    return sum((root / p).stat().st_size for p in paths if (root / p).is_file())


def by_hand():
    """What a person has to get: Statistics Canada's provinces always; the GIMP masks while no Earthdata token or login is stored."""
    out = ["Statistics Canada's provinces and territories (its site turns programs away)"]
    if not accounts.usable(accounts.ACCOUNTS["earthdata"]):
        out.append("the GIMP masks, unless you store a NASA Earthdata token or login in App settings, Logins")
    return out


def about(left):
    """What the New project dialog says; left: bytes still to download."""
    return ((f"About {size_text(left)} to download" if left else "Nothing to download")
            + " besides heights and land cover, which the stages find for the map. Coast and glaciers come from GIMP's 2020 "
            "masks, at the cell size the print needs (90 m for all of Greenland; 30 or 15 m for a small part of it, up to "
            f"{size_text(BYTES[15])}). The map goes on past the coast, with Canada in one plain colour and sea all round. "
            f"By hand, when its stage asks: {', '.join(by_hand())}.")


def fill(project, print_mm):
    """Set up a new, empty project for Greenland, and save it."""
    for stage in ("all_veg", "ice", "water", "unmapped"):
        project.add_stage(stage)
    project.set("CRS", CRS)
    project.set("PRINT_SIZE_MM", float(print_mm))

    def prep(section, **values):
        for key, value in values.items():
            project.set(key, value, "prep", section)

    def source(path):
        return project.to_setting(shared_folder(project.folder) / path)
    prep("info", REGION=NAME, REGION_TEMPLATE=NAME)
    prep("land_mask", LAND_SOURCE=source(f"{OCEAN}/{{cell}}m"), LAND_SOURCE_VALUES=[0], LAND_SOURCE_CELLS=CELLS)
    prep("ice", ICE_SOURCE=source(f"{ICE}/{{cell}}m"), ICE_SOURCE_VALUES=[1], ICE_SOURCE_CELLS=CELLS)
    files, wheres = zip(*[(source(path), where) for path, where, _ in neighbours(project)])
    prep("unmapped", UNMAPPED_SOURCE=list(files), UNMAPPED_WHERE=list(wheres))
    prep("water", WATER_SOURCE=source(OSM_WATER), WATER_WHERE="fclass IN ('water', 'reservoir', 'river')")
    try:
        (project.folder / "SOURCES.md").write_text(sources_list(project.name), encoding="utf-8", newline="\n")
    except OSError as e:
        raise ProjectError(f"The list of sources can't be written: {e}")
    project.save()
