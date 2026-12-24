"""New projects for states and provinces of the countries of Europe, North and South America: one, or several of the same country. No Qt in here.

As the Countries recipe (tiler/ui/countries.py) in all but the outline, which comes from GADM 4.1 (its first level; the second in five countries): a small file per country, simplified to
points some 700 m apart. The country's other states are neighbours like the countries around, which come from Eurostat GISCO's countries. The two files
draw the same border a little differently: the map's own land wins, and Unmapped Land Mask closes the gaps. What differs per state is in
configs/country_states.json (tools/make_country_states.py). The US states, Greenland and Svalbard have recipes of their own."""
import json
import math
from functools import cache

from tiler.core import projection as projections
from tiler.core import glacier_catalog, templates
from tiler.core.fetch import size_text
from tiler.core.sources import ROOT, shared_folder
from tiler.ui import countries

NAME = "States and provinces"
FOLDER = "outlines/gadm41"

ENTRY = """## {path}
- url: https://geodata.ucdavis.edu/gadm/gadm4.1/json/{file}
- page: https://gadm.org/download_country.html (GADM 4.1, {country}, GeoJSON, level{level})
- what: GADM 4.1, {country}: administrative areas, level {level}
- used by: Print Region, with its filter (GID_{level}); as its neighbours (the country's other areas): Unmapped Land Mask and the Outer Border's sea strip, where used
- licence: {licence}
- cite: GADM (2022). Database of Global Administrative Areas, version 4.1. https://gadm.org
- size: {size}
"""
LICENCE = "free for academic and other non-commercial use; no redistribution or commercial use without permission (https://gadm.org/license.html)"
OTHER_LICENCE = {"AT": "Creative Commons Attribution-ShareAlike 2.0 (source: Government of Austria)"}


@cache
def data():
    return json.loads((ROOT / "configs" / "country_states.json").read_text(encoding="utf-8"))["countries"]


@cache
def _all():
    return {code: (country, state) for country, c in data().items() for code, state in c["states"].items()}


def codes():
    return tuple(_all())


def country_of(places):
    """The country they are in; ValueError if there are several."""
    found = {_all()[p][0] for p in places}
    if len(found) != 1:
        raise ValueError(f"Places of one country at a time: {', '.join(places)}")
    return found.pop()


def _states(places):
    return [_all()[p][1] for p in places]


def in_words(places):
    """Names for a project: up to three, else how many."""
    names = [s["n"] for s in _states(places)]
    if len(names) > 3:
        return f"{countries.data()[country_of(places)]['n']}, {len(names)} areas"
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _around(boxes):
    """One extent (west, south, east, north) around several; west < -180 where it is shorter across 180 degrees."""
    def one(bs):
        return min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs)
    plain, east = one(boxes), one([(b[0] + 360, b[1], b[2] + 360, b[3]) if b[0] + b[2] < 0 else b for b in boxes])
    return plain if plain[2] - plain[0] <= east[2] - east[0] else (east[0] - 360, east[1], east[2] - 360, east[3])


def bounds(places):
    return _around([s["b"] for s in _states(places)])


def box(places):
    """Only the land within this, if any of them has parts far off; else None."""
    states = _states(places)
    return [round(v, 3) for v in _around([s.get("box", s["b"]) for s in states])] if any("box" in s for s in states) else None


def projection(places):
    """A CRS setting: the UTM zone for a small area, else an equal-area projection centred on it (core/projection.py)."""
    crs = projections.suggest(bounds(places))
    return f"EPSG:{crs}" if isinstance(crs, int) else crs


def rough_scale(places, print_mm):
    """1 : this, with the longer side print_mm long; from the extent in degrees."""
    x0, y0, x1, y1 = bounds(places)
    widest = 0.0 if y0 < 0 < y1 else min(abs(y0), abs(y1))
    return max((x1 - x0) * 111_320 * math.cos(math.radians(widest)), (y1 - y0) * 111_200) * 1000 / print_mm


def on_a_coast(places):
    return any(s["coast"] for s in _states(places))


def has_glaciers(places):
    return any(s.get("ice") for s in _states(places))


def gadm(places):
    """Their file, below the shared sources folder."""
    return f"{FOLDER}/{data()[country_of(places)]['file']}"


def _ids(units):
    return ", ".join(f"'{u}'" for u in units)


def _level(places):
    """GADM's level that has them."""
    return data()[country_of(places)].get("level", 1)


def where(places):
    return f"GID_{_level(places)} IN ({_ids(u for s in _states(places) for u in s['g'])})"


def others_where(places):
    """The country's other areas; big lakes, which GADM has as areas of their own, are no land."""
    return f"GID_{_level(places)} NOT IN ({_ids([*(u for s in _states(places) for u in s['g']), *data()[country_of(places)].get('water', [])])})"


def sources_list(name, places):
    code = country_of(places)
    c = data()[code]
    entry = ENTRY.format(path=gadm(places), file=c["file"], country=countries.data()[code]["n"], level=_level(places), size=c["bytes"], licence=OTHER_LICENCE.get(code, LICENCE))
    return "\n".join([countries.HEAD.format(name=name, country=in_words(places)), entry,
                      countries.GISCO_ENTRY.replace("Print Region, with its filter (CNTR_ID) and box; as its neighbours (the other countries): ",
                                                    "Print Region's neighbours (the other countries): ")])


def _files(places, sea_mm, around):
    """{path: bytes}: the countries' file only counts where the neighbours do."""
    return {gadm(places): data()[country_of(places)]["bytes"], **({countries.GISCO: countries.GISCO_BYTES} if sea_mm or around else {})}


def left_to_download(places, sea_mm=0, around=False):
    """Bytes, besides heights, land cover and lakes, which the data nodes find."""
    return sum(size for path, size in _files(places, sea_mm, around).items() if not (shared_folder() / path).is_file())


def about(places, print_mm, sea_mm=0, around=False):
    """What the New project dialog says."""
    left, scale = left_to_download(places, sea_mm, around), rough_scale(places, print_mm)
    found = "heights, land cover, lakes and glaciers" if has_glaciers(places) else "heights, land cover and lakes"
    return (f"{len(places)} selected, " + (f"~{size_text(left)} to download" if left else "nothing to download")
            + f" besides {found} (found by the data nodes). Scale ~1 : {float(f'{scale:.2g}'):,.0f}. Outline: GADM 4.1 (non-commercial use)."
            + (" Far-off parts left out." if box(places) else "")
            + (" Extends past the border; neighbours in one colour, sea all round." if around
               else f" Edge: {sea_mm:g} mm offshore, else the border." if sea_mm else " Edge: the border.")
            + " No river lines yet."
            + (f" Scale is finer than ~1 : {countries.SOURCE_SCALE / 4:,.0f}: coast and borders will look coarse." if scale < countries.SOURCE_SCALE / 4 else ""))


def graph(folder, places, print_mm, sea_mm=0, around=False):
    """The graph of a new project for these places (not saved); sea_mm and around as in countries.graph()."""
    code = country_of(places)
    own, world = templates.source(folder, gadm(places)), templates.source(folder, countries.GISCO)
    far = box(places)
    region = {"crs": projection(places), "source": own, "where": where(places), **({"box": far} if far else {}),
              "neighbours": world, "neighbours_where": countries.others_where(code)}
    border = {} if around else {"margin_mm": 0.0, **({"sea_mm": float(sea_mm)} if sea_mm else {})}
    unmapped = {"source": [own, world], "where": [others_where(places), countries.others_where(code)]} if around else None
    return templates.chain(folder, print_mm, region, border=border, unmapped=unmapped, cover=["all_vegetation", "forest"],
                           glacier_data={} if has_glaciers(places) else None, water_data={}, info={"region": in_words(places)})


def fill(folder, places, print_mm, sea_mm=0, around=False):
    """A new project for these places in `folder`, written; see graph()."""
    made = graph(folder, places, print_mm, sea_mm, around)
    return templates.save_new(made, sources_list(made.folder.name, places))
