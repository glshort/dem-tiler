"""New projects for one or more US states: the settings that go with them. No Qt in here. What is known about the states is in core/us_states.py."""
import re

from tiler.core import fetch
from tiler.core.sources import shared_folder
from tiler.core.us_states import *  # noqa: F401,F403  (the app and its other recipes take them from here)
from tiler.ui.project import ProjectError

NAME = "US states"                 # REGION_TEMPLATE of its projects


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
    else:                                                 # NHD's state files, found by Collect surface water, with finer water added at fine scales
        prep("water_collect", WATER_PROVIDER="nhd")      # not automatic: the margin may reach Canada or Mexico, and NHD is wanted all the same
        prep("water", WATER_SOURCE="")
    lines = [source(rivers(r)) for r in river_regions(states)]
    if lines:                                             # Hawaii: none
        prep("water", WATER_LINES_SOURCE=lines[0] if len(lines) == 1 else lines,
             WATER_LINES_WHERE=f"UPLAND_SKM >= {smallest_river_km2(rough_scale(states, print_mm))}")
    try:
        (project.folder / fetch.LIST).write_text(sources_list(project.name, states, bool(sea_mm), around), encoding="utf-8", newline="\n")
    except OSError as e:
        raise ProjectError(f"The list of sources can't be written: {e}")
    project.save()
