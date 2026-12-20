"""New projects for a country of Europe, North or South America (one per project): a basic recipe, the same for all of them. No Qt in here.

The outline comes from Eurostat GISCO's countries at 1 : 1 million: one GeoPackage for the whole world, downloaded once for every country project, and
the neighbours in it share their borders exactly. Far-off parts (French Guiana, the Canaries, Alaska) are left out with LAND_BOX; places GISCO keeps
inside another country (Guadeloupe, Åland) are that country cut to a box. Heights, land cover and lakes and rivers come from the collect stages,
vegetation from the land cover. No glaciers or rivers as lines yet. What differs per country is in configs/countries.json (tools/make_countries.py).

A country tuned later gets a module of its own, listed before this recipe in regions.recipes(); this one then leaves it alone."""
import json
from functools import cache

from pyproj import Transformer

from tiler.core import fetch
from tiler.core.common import parse_crs
from tiler.core.fetch import size_text
from tiler.core.sources import shared_folder
from tiler.ui.project import ROOT, ProjectError

NAME = "Countries"                 # REGION_TEMPLATE of its projects
GISCO = "outlines/gisco_countries/CNTR_RG_01M_2024_4326.gpkg"
GISCO_BYTES = 23_912_448           # as listed 2026-09-25
SOURCE_SCALE = 1_000_000           # the outlines' own scale
STAGES = ("all_veg", "forest", "water")

HEAD = """# Sources: {name}

Made by the app for a map of {country}. The files are the original downloads, kept as they came (packed ones too), in the `Sources` folder all
projects share: each file is there once, and only those listed here are used for this map. Everything made from them is in `interim` and can be made
again; your own files (hand edits) are in the project folder.

Format, for people and for the tiler: each `## ` heading is a path in the `Sources` folder (a folder ends in `/`, and gives what its files have in
common), followed by `- key: value` lines:
- `url`: direct download. `page`: where to find it by hand, what to look for there in brackets.
- `login`: an account is needed, or `manual`: another reason why a program can't download it. The tiler then says how to get it by hand.
- `size` (bytes) and `sha256`: to check a download. `about`: bytes to expect as long as these aren't known; the first download fills them in.
- `varies`: why they may differ the next time; then they aren't checked. `downloaded`: date.
- `what`, `used by`, `licence`, `cite`, `note`: for people.

Heights, land cover and lakes are not listed here: the stages "Collect source DEMs", "Collect land cover" and "Collect surface water" find them for
the map (`interim/dem_plan.json`, `interim/cover_plan.json` and `interim/water_plan.json` say which).
"""

GISCO_ENTRY = f"""## {GISCO}
- url: https://gisco-services.ec.europa.eu/distribution/v2/countries/gpkg/CNTR_RG_01M_2024_4326.gpkg
- page: https://ec.europa.eu/eurostat/web/gisco/geodata/administrative-units/countries (Countries 2024, 1:1 Million, GeoPackage, polygons RG, EPSG:4326)
- what: Eurostat GISCO, countries 2024, 1:1 million, polygons
- used by: LAND_SOURCE, with LAND_WHERE (CNTR_ID) and LAND_BOX; UNMAPPED_SOURCE and BORDER_NEIGHBOURS (the other countries), where used
- licence: (c) EuroGeographics for the administrative boundaries; free for non-commercial use with this credit, commercial use by permission (see the page)
- cite: (c) EuroGeographics for the administrative boundaries. Eurostat GISCO, Countries 2024, 1:1 million.
- note: GISCO's codes are ISO 3166 alpha-2 but EL (Greece) and UK; disputed areas have codes of their own (XXY Essequibo, XXT, XXW by Belize)
- varies: GISCO corrects the 2024 edition now and then
- about: {GISCO_BYTES}
"""


@cache
def data():
    return json.loads((ROOT / "configs" / "countries.json").read_text(encoding="utf-8"))["countries"]


def codes():
    return tuple(data())


def projection(code):
    """A CRS setting: the UTM zone for a small country, else an equal-area projection centred on it (core/projection.py)."""
    crs = data()[code]["crs"]
    return f"EPSG:{crs}" if isinstance(crs, int) else crs


def rough_scale(code, print_mm):
    """1 : this, with the longer side print_mm long."""
    return max(data()[code]["km"]) * 1e6 / print_mm


def on_a_coast(code):
    return data()[code]["coast"]


def own_ids(code):
    return data()[code]["ids"]


def others_where(code):
    ids = ", ".join(f"'{i}'" for i in own_ids(code))
    return f"CNTR_ID NOT IN ({ids})"


def neighbours(project=None):
    """The land around the country, for the unmapped stage: the other countries of the same file. [] if the project's country isn't known."""
    code = country_of(project) if project is not None else None
    return [(GISCO, others_where(code), None)] if code else []


def country_of(project):
    """The country a project of this recipe is for (REGION_CODE), or None."""
    code = project.get("REGION_CODE", "", "prep") or ""
    return code if code in data() else None


def sources_list(name, code):
    return "\n".join([HEAD.format(name=name, country=data()[code]["n"]), GISCO_ENTRY])


def download_bytes(code=None):
    """Bytes to download besides heights, land cover and lakes, which the stages find."""
    return GISCO_BYTES


def bytes_here(code=None):
    path = shared_folder() / GISCO
    return path.stat().st_size if path.is_file() else 0


def check_scale(code, print_mm):
    """A warning when the print is finer than the outline (1 : 1 million) can follow, else ""."""
    scale = rough_scale(code, print_mm)
    return (f"Scale ~1 : {scale:,.0f} is finer than the outline's 1 : {SOURCE_SCALE:,}: coast and borders will look coarse."
            if scale < SOURCE_SCALE / 4 else "")


def about(code, print_mm, left, around=False, sea_mm=0):
    """What the New project dialog says; left: bytes still to download."""
    c = data()[code]
    scale = float(f"{rough_scale(code, print_mm):.2g}")
    cut = (f" Cut out of {data()[c['of']]['n']}." if "of" in c else " Far-off parts left out." if "box" in c else "")
    return ((f"~{size_text(left)} to download" if left else "Nothing to download")
            + f" besides heights, land cover and lakes (found by the stages). Scale ~1 : {scale:,.0f}. Outline: GISCO 1 : 1M.{cut} "
            + ("Extends past the border; neighbours in one colour, sea all round." if around
               else f"Edge: {sea_mm:g} mm offshore, else the border." if sea_mm else "Edge: the border.")
            + " No glaciers or river lines yet." + (f" {w}" if (w := check_scale(code, print_mm)) else ""))


def fill(project, code, print_mm, sea_mm=0, around=False):
    """Set up a new, empty project for this country, and save it. sea_mm: strip of sea along the coasts (0 = none); around: the map goes on past
    the border, the neighbours in one plain colour, sea all round (sea_mm then counts for nothing)."""
    c = data()[code]
    for stage in (*STAGES, *(["unmapped"] if around else [])):
        project.add_stage(stage)
    project.set("CRS", projection(code))
    project.set("PRINT_SIZE_MM", float(print_mm))

    def prep(section, **values):
        for key, value in values.items():
            project.set(key, value, "prep", section)
    gisco = project.to_setting(shared_folder(project.folder) / GISCO)
    prep("info", REGION=c["n"], REGION_TEMPLATE=NAME, REGION_CODE=code)
    if around:
        sea_mm = 0
        prep("unmapped", UNMAPPED_SOURCE=gisco, UNMAPPED_WHERE=others_where(code))
    else:
        prep("outer_border", BORDER_MARGIN_MM=0.0, BORDER_JOIN_ISLANDS_MM=2.0, BORDER_MIN_PART_MM2=25.0)
    if sea_mm:
        prep("outer_border", BORDER_SEA_MM=float(sea_mm), BORDER_NEIGHBOURS=gisco, BORDER_NEIGHBOURS_WHERE=others_where(code))
    prep("land_mask", LAND_SOURCE=gisco, LAND_WHERE=c["where"])
    if "box" in c:
        prep("land_mask", LAND_BOX=c["box"])
    try:
        (project.folder / fetch.LIST).write_text(sources_list(project.name, code), encoding="utf-8", newline="\n")
    except OSError as e:
        raise ProjectError(f"The list of sources can't be written: {e}")
    project.save()
