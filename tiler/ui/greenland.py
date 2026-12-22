"""A new project for Greenland: its list of source data and the settings that go with it. No Qt in here.

Coast and glaciers from GIMP's 2020 masks (NSIDC-0714 v1.2), both drawn from the same Landsat 8 scenes, so ice and coast agree at the calving
fronts; floating ice tongues count as land and ice, as GIMP, BedMachine and PROMICE have it. Polar stereographic north (EPSG:3413), their own
projection. The masks come in three cell sizes; the stages take the coarsest that is fine enough for the print, and download only that one."""
from tiler.core import accounts, templates
from tiler.core.fetch import size_text
from tiler.core.gimp import BYTES, CELLS, GIMP_ABOUT, ICE, OCEAN, files, folder, url
from tiler.core.sources import shared_folder
from tiler.ui import us_states

NAME = "Greenland"
CODES = ("GL",)                  # ISO 3166: the places it makes projects for
CRS = "EPSG:3413"
OSM = "water/osm_greenland/greenland-latest-free.shp.zip"
OSM_WATER = f"{OSM}/gis_osm_water_a_free_1.shp"
OSM_BYTES = 58_671_554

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

Heights and land cover are not listed here: the nodes Elevation Data and Land Cover Data find them for the map (their `plan.json`
in `interim` says which).
"""

OSM_ENTRY = f"""## {OSM}
- url: https://download.geofabrik.de/north-america/greenland/greenland-latest-free.shp.zip
- page: https://download.geofabrik.de/north-america/greenland.html (Shapefile, .shp.zip)
- what: OpenStreetMap data for Greenland, as Geofabrik extracts it; the layer gis_osm_water_a_free_1 holds lakes, reservoirs and wide rivers
- used by: Surface Water Data, with its filter
- licence: Open Database License (ODbL): free, with attribution
- cite: Map data (c) OpenStreetMap contributors, https://www.openstreetmap.org/copyright
- varies: Geofabrik makes it anew every day
- about: {OSM_BYTES}
"""


def gimp_entries(kind):
    used = {"Ocean": "Print Region (land = 0), and through it the Outer Border", "Ice": "Glaciers (ice = 1)"}[kind]
    out = [f"## {folder(kind)}/\n" + GIMP_ABOUT.format(what={"Ocean": "Ocean", "Ice": "Land Ice"}[kind], cells=", ".join(map(str, CELLS)), used=used)]
    for cell in CELLS:
        for path in files(kind, cell):
            size = f"- size: {BYTES[cell][kind]}\n" if cell == 90 else ""
            out.append(f"## {path}\n- url: {url(path)}\n{size}")
    return out


CANADA_ENTRY = us_states.CANADA_ENTRY.replace("- used by: Unmapped Land Mask: Canada, as land around the state",
                                              "- used by: Unmapped Land Mask: Canada (Ellesmere and Baffin Island), as land around Greenland")
COUNTRIES_ENTRY = (us_states.COUNTRIES_ENTRY.split("- used by:")[0] + "- used by: Unmapped Land Mask: the countries around but Greenland and Canada "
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
            + " besides heights and land cover, which the data nodes find for the map. Coast and glaciers come from GIMP's 2020 "
            "masks, at the cell size the print needs (90 m for all of Greenland; 30 or 15 m for a small part of it, up to "
            f"{size_text(BYTES[15])}). The map goes on past the coast, with Canada in one plain colour and sea all round. "
            f"By hand, when its node asks: {', '.join(by_hand())}.")


def graph(folder, print_mm):
    """The graph of a new project for Greenland (not saved): the land around in one colour, sea all round."""
    src = lambda path: templates.source(folder, path)
    files, wheres = zip(*[(src(path), where) for path, where, _ in neighbours()])
    return templates.chain(folder, print_mm, {"crs": CRS, "source": src(f"{OCEAN}/{{cell}}m"), "values": [0], "cells": CELLS},
                           unmapped={"source": list(files), "where": list(wheres)}, cover=["all_vegetation"],
                           glaciers={"source": src(f"{ICE}/{{cell}}m"), "values": [1], "cells": CELLS},
                           water_data={"files": src(OSM_WATER), "where": "fclass IN ('water', 'reservoir', 'river')"}, info={"region": NAME})


def fill(folder, print_mm):
    """A new project for Greenland in `folder`, written."""
    made = graph(folder, print_mm)
    return templates.save_new(made, sources_list(made.folder.name))
