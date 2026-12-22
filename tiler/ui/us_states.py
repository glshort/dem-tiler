"""New projects for one or more US states: the graph and the list of sources that go with them. No Qt in here. What is known about the states is in
core/us_states.py."""
from tiler.core import templates
from tiler.core.us_states import *  # noqa: F401,F403  (the app and its other recipes take them from here)

NAME = "US states"


def states_of(project):
    """The states an old project of this template is for: from LAND_WHERE, or Alaska alone with the DNR coastline; [] if neither says."""
    import re
    where = project.get("LAND_WHERE", "", "prep") or ""
    if m := re.search(r"STUSPS\s+(?:IN\s*\(([^)]*)\)|=\s*('[A-Z]{2}'))", where, re.I):
        return [s for s in re.findall(r"'([A-Z]{2})'", m[1] or m[2]) if s in data()["states"]]
    return ["AK"] if str(project.get("LAND_SOURCE", "", "prep") or "").endswith(DNR) else []


def neighbours(project):
    """For the unmapped stage added to an old project of this template."""
    states = states_of(project)
    return land_around(states) if states else []


def graph(folder, states, print_mm, sea_mm=0, around=False):
    """The graph of a new project for these states (not saved). sea_mm: width of a strip of sea along the coasts, 0 = none. around: the map goes on
    past the state line, with the land around in one plain colour and sea all round (the Outer Border's own margin); sea_mm then counts for nothing."""
    states = sorted(states, key=names().get)
    src = lambda path: templates.source(folder, path)
    kinds = glaciers(states)
    border = {} if around else {"margin_mm": 0.0, **({"sea_mm": float(sea_mm)} if sea_mm else {})}
    ice = [src({"alaska": ALASKA_ICE, "west": WEST_ICE}[k]) for k in kinds]
    if alaska_alone(states):                              # the user's 3DHP file; NHD for the others, found by Surface Water Data
        water_data = {"files": src(HYDRO_3DHP), "layer": "hydro_3dhp_all_waterbody", "where": "featuretypelabel IN ('Lake', 'River')"}
    else:
        water_data = {"provider": "nhd"}                  # not automatic: the margin may reach Canada or Mexico, and NHD is wanted all the same
    lines = [src(rivers(r)) for r in river_regions(states)]
    return templates.chain(folder, print_mm, {"template": "us_states", "places": [f"US-{s}" for s in states]}, border=border,
                           unmapped={} if around else None, cover=templates.LAYERS, glaciers={"source": ice[0] if len(ice) == 1 else ice} if ice else None,
                           water_data=water_data, water={"rivers": lines[0] if len(lines) == 1 else lines} if lines else {})


def fill(folder, states, print_mm, sea_mm=0, around=False):
    """A new project for these states in `folder`, written; see graph()."""
    made = graph(folder, states, print_mm, sea_mm, around)
    return templates.save_new(made, sources_list(made.folder.name, sorted(states, key=names().get), bool(sea_mm) and not around, around))
