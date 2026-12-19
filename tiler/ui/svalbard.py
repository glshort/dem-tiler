"""A new project for Svalbard: its list of source data and the settings that go with it. No Qt in here.

Coast, glaciers and lakes all from one product, the Norwegian Polar Institute's S100 Kartdata (one zip of shapefiles, no login), so they agree with
each other. ETRS89 / UTM 33N (EPSG:25833), the institute's own projection. Every island is kept (Bjørnøya and Hopen lie far off and get tiles of their
own). No neighbouring land: sea all round. Heights and land cover from the collect stages (Copernicus, WorldCover)."""
from tiler.core.fetch import size_text
from tiler.core.sources import shared_folder
from tiler.ui.greenland import HEAD
from tiler.ui import us_states
from tiler.ui.project import ProjectError

NAME = "Svalbard"
CODES = ("NO-21",)               # ISO 3166-2: Svalbard, under Norway
CRS = "EPSG:25833"
S100 = "outlines/npi_s100/NP_S100_SHP.zip"
S100_BYTES = 290_492_599                       # 2023-10-27, as downloaded 2026-12-18
LAND = f"{S100}/NP_S100_SHP/S100_Land_f.shp"
ICE = f"{S100}/NP_S100_SHP/S100_Isbreer_f.shp"
WATER = f"{S100}/NP_S100_SHP/S100_Vann_f.shp"
# lakes (Innsjø) and rivers drawn as polygons (ElvBekk), not dry lake beds (TørrInnsjø). In ASCII on purpose: GDAL reads Vann_f as ISO-8859-1 and a
# filter with 'ø' in it matches nothing there
WATER_WHERE = "OBJTYPE NOT LIKE 'T%'"

S100_ENTRY = f"""## {S100}
- url: https://public.data.npolar.no/kartdata/NP_S100_SHP.zip
- page: https://data.npolar.no/dataset/645336c7-adfe-4d5a-978d-9426fe788ee3
- what: Kartdata Svalbard 1:100 000 (S100 Kartdata)
- used by: LAND_SOURCE (and through it the outermost border), ICE_SOURCE, WATER_SOURCE with WATER_WHERE
- licence: CC BY 4.0: credit the Norwegian Polar Institute; not for navigation
- cite: Norwegian Polar Institute (2014). Kartdata Svalbard 1:100 000 (S100 Kartdata) / Map Data [Data set]. Norwegian Polar Institute. https://doi.org/10.21334/npolar.2014.645336c7
- note: shapefiles in ETRS89 / UTM 33N: land (S100_Land_f, glaciers and lakes included), glaciers (S100_Isbreer_f), lakes and rivers (S100_Vann_f), and more. Parts of it are of older dates; the glacier outlines carry no date. The attribute text is ISO-8859-10 ('SnøIsbre', 'Innsjø'): write filters in plain ASCII
- varies: the institute updates it several times a year
- about: {S100_BYTES}
"""


COUNTRIES_ENTRY = (us_states.COUNTRIES_ENTRY.split("- used by:")[0] + "- used by: UNMAPPED_SOURCE: the land around Svalbard (Russia's islands), "
                   "if the stage is added\n" + us_states.COUNTRIES_ENTRY.split("- used by:")[1].split("\n", 1)[1])


def neighbours(project=None):
    """None of the recipe's own: sea all round. Added by hand, the unmapped stage gets the countries but Norway (Franz Josef Land lies far east)."""
    return [(us_states.COUNTRIES, "ADM0_A3 <> 'NOR'", COUNTRIES_ENTRY)]


def sources_list(name):
    head = HEAD.format(name=name).replace("for a map of Greenland", "for a map of Svalbard")
    return "\n".join([head, S100_ENTRY])


def download_bytes():
    """Bytes to download (heights and land cover not counted)."""
    return S100_BYTES


def bytes_here():
    path = shared_folder() / S100
    return path.stat().st_size if path.is_file() else 0


def by_hand():
    """Nothing: the zip needs no login."""
    return []


def about(left):
    """What the New project dialog says; left: bytes still to download."""
    return ((f"About {size_text(left)} to download" if left else "Nothing to download")
            + " besides heights and land cover, which the stages find for the map. Coast, glaciers and lakes come from the Norwegian Polar Institute's "
            "S100 map data. Every island is kept, Bjørnøya and Hopen too (each gets a tile of its own), with sea all round.")


def fill(project, print_mm):
    """Set up a new, empty project for Svalbard, and save it."""
    for stage in ("all_veg", "ice", "water"):
        project.add_stage(stage)
    project.set("CRS", CRS)
    project.set("PRINT_SIZE_MM", float(print_mm))

    def prep(section, **values):
        for key, value in values.items():
            project.set(key, value, "prep", section)

    def source(path):
        return project.to_setting(shared_folder(project.folder) / path)
    prep("info", REGION=NAME, REGION_TEMPLATE=NAME)
    prep("outer_border", BORDER_MIN_PART_PERCENT=0.0)          # keeps Bjørnøya (0.3% of the land) and Hopen (0.08%)
    prep("land_mask", LAND_SOURCE=source(LAND))
    prep("ice", ICE_SOURCE=source(ICE))
    prep("water", WATER_SOURCE=source(WATER), WATER_WHERE=WATER_WHERE)
    try:
        (project.folder / "SOURCES.md").write_text(sources_list(project.name), encoding="utf-8", newline="\n")
    except OSError as e:
        raise ProjectError(f"The list of sources can't be written: {e}")
    project.save()
