"""Node projects: graph.toml (reading, checking, changing), the runner on made-up nodes, and the real nodes against the prep stages."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from shapely.geometry import box

from synthetic import ROOT, make_project
from test_dem_collect import tile_from
from test_fetch import server  # noqa: F401  (a fixture)
from synthetic import in_main, run
from tiler.core import archive, dem_catalog, fetch, prep_tools, templates
from tiler.core.dem_catalog import copernicus
from tiler.core.graph import Graph, GraphError
from tiler.core.nodes.base import REGISTRY, In, Node, Out
from tiler.core.runner import STOPPED, Job, Processes, Run, status
from tiler.core.settings import Setting

IOWA = """# my map
format = 1

[nodes.region]
type = "region"
template = "us_states"
places = ["US-IA"]                 # one state

[nodes.print]
type = "print"
size_mm = 1000
axis = "width"

[nodes.border]
type = "border"
inputs = { outline = "region", print = "print" }
margin_mm = 0

[nodes.land]
type = "land_mask"
inputs = { outline = "region" }

[nodes.magic]
type = "from_the_future"
inputs = { land = ["land"] }
strength = [1, 2]

[nodes.heights]
type = "heights_data"
inputs = { extents = ["land"] }

[nodes.dem]
type = "dem"
inputs = { data = "heights", extents = ["land"] }

[view]
region = [0, 0]
"""


def write(folder, text):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "graph.toml").write_bytes(text.encode("utf-8"))
    return Graph.load(folder)


# ---------------------------------------------------------------- the file
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_saving_leaves_the_file_as_it_is(tmp_path, newline):
    text = IOWA.replace("\n", newline)
    g = write(tmp_path, text)
    g.set("land", "clip_pad_km", 30)
    g.save()
    assert (tmp_path / "graph.toml").read_bytes().decode() == text.replace('inputs = { outline = "region" }' + newline,
                                                                         'inputs = { outline = "region" }' + newline + "clip_pad_km = 30" + newline)
    g.set("land", "clip_pad_km", 20)                                  # the default isn't written
    g.save()
    assert (tmp_path / "graph.toml").read_bytes().decode() == text


def test_inputs_under_their_old_names(tmp_path):
    old = IOWA.replace("extents = ", "land = ") + '\n[nodes.beyond]\ntype = "unmapped_land"\ninputs = {land = "land"}\n'
    g = write(tmp_path, old)
    assert g.links("heights") == {"extents": ["land"]} and g.links("beyond") == {"mapped_land": ["land"]} and g.links("dem")["extents"] == ["land"]
    assert not g.problems("heights") and not g.problems("beyond")
    g.save()
    saved = (tmp_path / "graph.toml").read_text(encoding="utf-8")
    assert saved == IOWA + '\n[nodes.beyond]\ntype = "unmapped_land"\ninputs = {mapped_land = "land"}\n'


def test_problems_are_named_and_nothing_is_dropped(tmp_path):
    g = write(tmp_path, IOWA)
    assert {i: g.problems(i) for i in g.ids if g.problems(i)} == {"magic": ["unknown node type: 'from_the_future'"]}
    g = write(tmp_path, IOWA.replace('axis = "width"', 'axis = "up"\nsize = 3').replace("margin_mm = 0", 'margin_mm = "wide"')
              .replace('{ outline = "region" }', '{ outline = "print" }').replace('data = "heights", ', "").replace('["US-IA"]', '["US-XX"]'))
    found = {i: " | ".join(g.problems(i)) for i in g.ids}
    assert "Along the must be one of long, width, height" in found["print"] and "unknown setting: size" in found["print"]
    assert "Coast margin must be a number" in found["border"] and "print gives print, outline is needed" in found["land"]
    assert found["dem"] == "input data is not connected" and found["region"] == "not a US state: US-XX"
    g = write(tmp_path, IOWA.replace("[nodes.border]", '[nodes.border2]\ntype = "border"\ninputs = { outline = "region", print = "print" }\n\n[nodes.border]'))
    assert g.problems("border2") == [] and "only one Outer Border node, and there is border2 already" in g.problems("border")[0]
    assert "there is no Outer Border node" in write(tmp_path, 'format = 1\n[nodes.a]\ntype = "dem"\n').problems("a")[-1]
    assert "can't be used as a node id" in write(tmp_path, 'format = 1\n[nodes.NUL]\ntype = "print"\nsize_mm = 100\n').problems("NUL")[0]
    for bad, why in (("format = 2", "has format 2"), ("format = 1\nnodes = 3", "nodes has to be a table"), ("format = ", "can't be read")):
        with pytest.raises(GraphError, match=why):
            write(tmp_path, bad)


def test_changes_that_are_refused(tmp_path, numbers):
    g = write(tmp_path, IOWA)
    before = g.doc.as_string()
    for change, why in ((lambda: g.connect("land", "border", "outline"), "land gives mask, outline is needed"),
                        (lambda: g.connect("nobody", "border", "outline"), "there is no node 'nobody'"),
                        (lambda: g.connect("region", "border", "print2"), "border has no input print2"),
                        (lambda: g.add("border"), "only one Outer Border node"), (lambda: g.add("print", "Land"), "there is a node Land already"),
                        (lambda: g.add("print", "a b"), "can't be used as a node id"), (lambda: g.add("nothing"), "unknown node type"),
                        (lambda: g.set("land", "size", 3), "land has no setting size")):
        with pytest.raises(GraphError, match=why):
            change()
    assert g.doc.as_string() == before

    a, b, c = (g.add("t_sum", i) for i in "abc")
    g.connect(a, b, "of")
    g.connect(b, c, "of")
    for source, target in ((c, a), (a, a)):
        with pytest.raises(GraphError, match="that would be a loop"):
            g.connect(source, target, "of")
    looped = write(tmp_path, 'format = 1\n[nodes.a]\ntype = "t_sum"\ninputs = { of = ["b"] }\n[nodes.b]\ntype = "t_sum"\ninputs = { of = ["a"] }\n')
    assert ["loop" in looped.problems(i)[0] for i in "ab"] == [True, True] and [s["state"] for s in status(looped)] == ["problem"] * 2
    assert go(tmp_path)[1].keys() == {"a", "b"}


def test_building_a_graph(tmp_path):
    g = Graph(tmp_path)
    region = g.add("region", at=(0, 0), template="us_states", places=["US-IA"])
    first, second = g.add("land_mask"), g.add("land_mask")
    assert (region, first, second) == ("region", "land_mask", "land_mask_2")
    heights = g.add("heights_data")
    g.connect(region, first, "outline")
    g.connect(first, heights, "extents")
    g.connect(second, heights, "extents", index=0)
    g.save()
    g = Graph.load(tmp_path)
    assert g.links(heights) == {"extents": ["land_mask_2", "land_mask"]} and g.links(first) == {"outline": ["region"]}
    g.disconnect(first, heights, "extents")
    g.remove(second)
    assert g.links(heights) == {} and "inputs" not in g.raw(heights) and g.ids == ["region", "land_mask", "heights_data"]
    g.remove(region)
    assert g.links(first) == {} and "region" not in g.doc["view"]


# ---------------------------------------------------------------- the runner, on nodes that add numbers
class Counted(Node):
    outputs = (Out("sum", "mask", "sum.txt"),)

    def write(self, ctx, n):
        RAN.append(ctx.id)
        tmp = ctx.out("sum.part")
        tmp.write_text(str(n), encoding="utf-8")
        ctx.put(tmp, ctx.out("sum.txt"))


RAN = []


@pytest.fixture
def numbers():
    """Three node types, there only for the test."""
    class Number(Counted):
        type, label = "t_number", "Number"
        settings = (Setting("n", "N", "number", default=1.0, minimum=-10), Setting("sign", "Sign", "toggle", default=True))

        def run(self, ctx):
            self.write(ctx, abs(ctx.s.n))                             # the sign makes no difference to the result

    class Sum(Counted):
        type, label = "t_sum", "Sum"
        inputs = (In("of", "mask", many=True),)

        def run(self, ctx):
            if any(p.endswith("bad") for p in ctx.inputs["of"]):
                raise SystemExit("no")
            self.write(ctx, sum(float(open(p, encoding="utf-8").read()) for p in ctx.inputs["of"]))

    class Double(Counted):
        type, label, passes_on = "t_double", "Double", True
        inputs = (In("of", "mask"),)

        def run(self, ctx):
            self.write(ctx, 2 * float(open(ctx.inputs["of"], encoding="utf-8").read()))
    RAN.clear()
    yield
    for cls in (Number, Sum, Double):
        del REGISTRY[cls.type]


SUMS = """format = 1

[nodes.one]
type = "t_number"

[nodes.five]
type = "t_number"
n = 5

[nodes.double]
type = "t_double"
inputs = { of = "five" }

[nodes.sum]
type = "t_sum"
inputs = { of = ["one", "double"] }

[nodes.apart]
type = "t_number"
n = 7
"""


def go(folder, to=None, fails=(), **kw):
    """Runs the graph in this process; returns (the ids that ran, {id: why not})."""
    RAN.clear()
    g = Graph.load(folder)

    def start(i):
        try:
            if i in fails:
                raise SystemExit("broken")
            Job(g, i).run(force=kw.get("force", False))
            return ""
        except SystemExit as e:
            return str(e)
    left = Run(g, to, start, at_once=1, say=lambda text: None, **kw).run()
    return list(RAN), left


def value(folder, node):
    return float((folder / "interim" / node / "sum.txt").read_text())


def states(folder):
    return {s["node"]: s["state"] for s in status(Graph.load(folder))}


def test_pace_holds_back_what_comes_after(tmp_path, numbers):
    """--pace: the nodes after one that ran start that much later (the app's pings); nodes that were up to date hold nothing back."""
    write(tmp_path, SUMS)
    g, starts, ends, told = Graph.load(tmp_path), {}, {}, []

    def start(i):
        starts[i] = time.monotonic()
        Job(g, i).run()
        ends[i] = time.monotonic()
        return ""
    assert Run(g, "double", start, at_once=1, say=lambda text: None, pace=0.4, event=lambda **e: told.append(e)).run() == {}
    assert starts["double"] - ends["five"] >= 0.4
    assert {e["node"] for e in told if e.get("ran")} == {"five", "double"}
    t0 = time.monotonic()
    assert Run(g, "sum", start, at_once=1, say=lambda text: None, pace=0.4).run() == {}
    assert starts["sum"] - ends["one"] >= 0.4 and set(starts) == {"five", "double", "one", "sum"}   # five, double: up to date, no wait for them
    assert time.monotonic() - t0 < 2.0


def test_only_what_changed_runs(tmp_path, numbers):
    g = write(tmp_path, SUMS)
    assert states(tmp_path) == {"one": "new", "five": "new", "double": "waiting", "sum": "waiting", "apart": "new"}
    assert go(tmp_path, to="double") == (["five", "double"], {})                      # Run to here: nothing that isn't needed
    assert go(tmp_path) == (["one", "apart", "sum"], {}) and value(tmp_path, "sum") == 11 and value(tmp_path, "apart") == 7
    assert set(states(tmp_path).values()) == {"current"} and go(tmp_path) == ([], {})
    g.move("one", 300, 40)                                                             # moving, naming: nothing
    g.set("one", "label", "First")
    g.save()
    assert go(tmp_path) == ([], {})
    g.set("five", "n", -5)                                                             # the same result: the nodes after it needn't run
    g.save()
    assert states(tmp_path)["five"] == "outdated" and {s["node"]: s["text"] for s in status(Graph.load(tmp_path))}["double"] == "out of date"
    assert states(tmp_path)["double"] == "outdated" and go(tmp_path) == (["five"], {})          # shown out of date, skipped when five is the same
    g.set("five", "n", 6)
    g.save()
    assert go(tmp_path) == (["five", "double", "sum"], {}) and value(tmp_path, "sum") == 13
    assert go(tmp_path, to="double", force=True) == (["five", "double"], {})
    assert go(tmp_path, to="double", force={"double"}) == (["double"], {})                   # Rerun: only that one


def test_muting(tmp_path, numbers):
    g = write(tmp_path, SUMS)
    go(tmp_path)
    g.set("double", "muted", True)                                                     # a filter: passed on
    g.save()
    assert states(tmp_path)["double"] == "off" and go(tmp_path) == (["sum"], {}) and value(tmp_path, "sum") == 6
    g.set("double", "muted", False)
    g.set("one", "muted", True)                                                        # anything else: left out
    g.save()
    assert go(tmp_path) == (["sum"], {}) and value(tmp_path, "sum") == 10
    g.set("five", "muted", True)
    g.save()
    assert g.problems("double") == ["input of: Number is muted"] and go(tmp_path)[1].keys() == {"double", "sum"}


def test_a_failure_stops_only_what_depends_on_it(tmp_path, numbers):
    write(tmp_path, SUMS)
    ran, left = go(tmp_path, fails=["five"])
    assert ran == ["one", "apart"] and left == {"five": "broken", "double": "left out: it needs Number", "sum": "left out: it needs Double"}
    assert states(tmp_path)["five"] == "new"
    assert go(tmp_path) == (["five", "double", "sum"], {})


def test_not_kept_on_disk(tmp_path, numbers):
    g = write(tmp_path, SUMS)
    g.set("double", "keep", False)
    g.save()
    file = tmp_path / "interim" / "double" / "sum.txt"
    assert go(tmp_path)[0] == ["one", "five", "apart", "double", "sum"] and not file.exists()
    assert set(states(tmp_path).values()) == {"current"} and go(tmp_path) == ([], {})
    g.set("one", "n", 2)                                                               # the sum needs it again
    g.save()
    assert states(tmp_path)["one"] == "outdated"
    assert go(tmp_path) == (["one", "double", "sum"], {}) and value(tmp_path, "sum") == 12 and not file.exists()


def test_stopped_and_edited_by_hand(tmp_path, numbers, monkeypatch):
    g = write(tmp_path, SUMS)
    go(tmp_path)
    g.set("five", "n", 8)
    g.save()

    def stop(*a):
        raise KeyboardInterrupt
    with monkeypatch.context() as m:                                                   # right after the new file came, before the record says so
        m.setattr(prep_tools.Record, "done", stop)
        with pytest.raises(KeyboardInterrupt):
            Job(g, "five").run()
    seen = {s["node"]: s for s in status(Graph.load(tmp_path))}["five"]
    assert seen["state"] == "outdated" or seen["state"] == "new"
    assert not seen["edited"] and go(tmp_path) == (["five", "double", "sum"], {}) and value(tmp_path, "sum") == 17

    result = tmp_path / "interim" / "five" / "sum.txt"
    result.write_text("100")                                                           # edited: used, but not replaced unasked
    os.utime(result, (time.time() + 5, time.time() + 5))
    assert go(tmp_path) == (["double", "sum"], {}) and value(tmp_path, "sum") == 201
    g.set("five", "n", 9)
    g.save()
    ran, left = go(tmp_path)
    assert ran == [] and "edited by hand" in left["five"] and result.read_text() == "100"
    Job(Graph.load(tmp_path), "five").run(overwrite=True)
    assert result.read_text() == "9.0"


# ---------------------------------------------------------------- the real nodes
def synthetic_graph(folder, **border):
    g = Graph(folder)
    g.add("region", source="land_source.gpkg", crs="EPSG:3338")
    g.add("print", size_mm=80.0)
    g.add("border", **border)
    g.connect("region", "border", "outline")
    g.connect("print", "border", "print")
    g.add("land_mask", "land")
    g.connect("region", "land", "outline")
    g.add("heights_data", "heights", files=["dem_source.tif"])
    g.connect("land", "heights", "extents")
    g.add("dem", fill_max_dist_km=5.0, fill_smoothing=0)
    g.connect("heights", "dem", "data")
    g.connect("land", "dem", "extents")
    g.save()
    return g


def cells(path):
    with rasterio.open(path) as src:
        return src.read(1), src.transform, src.crs.to_wkt(), src.nodata


def same_raster(a, b):
    (x, *about), (y, *other) = cells(a), cells(b)
    return about == other and np.array_equal(x, y)


@pytest.mark.parametrize("margin", [0.0, 4.0])
def test_same_results_as_the_stages(tmp_path, margin):
    _, prep = make_project(tmp_path, overrides={"paths": {"BORDER_PATH": "interim/outer_border.gpkg", "OVERHANG_PATH": "interim/outer_border.gpkg"}})
    border = {"margin_mm": margin, "close_gaps_mm": 10.0, "smooth_mm": 1.0, "straight_min_mm": 30.0}
    keys = {"margin_mm": "BORDER_MARGIN_MM", "close_gaps_mm": "BORDER_CLOSE_GAPS_MM", "smooth_mm": "BORDER_SMOOTH_MM", "straight_min_mm": "BORDER_STRAIGHT_MIN_MM"}
    prep.write_text(prep.read_text(encoding="utf-8") + "[outer_border]\n" + "".join(f"{keys[k]} = {v}\n" for k, v in border.items())
                    + "BORDER_SMOOTH_PASSES = 4\nBORDER_MIN_PART_PERCENT = 5.0\nBORDER_JOIN_ISLANDS_MM = 2.0\nBORDER_MIN_PART_MM2 = 25.0\n", encoding="utf-8")
    synthetic_graph(tmp_path, **border)
    out = run("tiler.core.graph", tmp_path)
    assert "[dem] " in out and "6 of 6 nodes run" in out, out
    interim = tmp_path / "interim"
    assert "0 of 6 nodes run, 6 up to date" in run("tiler.core.graph", tmp_path)
    if os.environ.get("DEM_TILER_COMPARE"):
        os.rename(tmp_path / "graph.toml", tmp_path / "graph.away")                   # as `main` sees it
        r = in_main("tiler.core.prep_inputs", prep, "--only", "outer_border,land_mask,dem")
        os.rename(tmp_path / "graph.away", tmp_path / "graph.toml")
        assert r.returncode == 0, r.stdout + r.stderr
        for old, new in (("outer_border.gpkg", "border/outer_border.gpkg"), ("land_mask.gpkg", "land/land_mask.gpkg")):
            assert prep_tools.content_id(interim / old) == prep_tools.content_id(interim / new), old
        assert same_raster(interim / "dem.tif", interim / "dem" / "dem.tif") and same_raster(interim / "dem_mosaic.tif", interim / "dem" / "dem_mosaic.tif")

    if margin:
        g = Graph.load(tmp_path)                                                       # another printer: the border doesn't mind
        g.set("print", "printer", "P1S")
        g.save()
        out = run("tiler.core.graph", tmp_path)
        assert "1 of 6 nodes run, 5 up to date" in out, out
        line = gpd.read_file(interim / "border" / "outer_border.gpkg")                 # an edited border: kept, and the rest follows it
        x0, y0, x1, y1 = line.total_bounds
        gpd.GeoDataFrame(geometry=[box(x0 - 500, y0, x1, y1)], crs=line.crs).to_file(interim / "border" / "outer_border.gpkg", layer="outer_border",
                                                                                     driver="GPKG")
        os.utime(interim / "border" / "outer_border.gpkg", (time.time() + 5, time.time() + 5))
        g.set("print", "size_mm", 90.0)
        g.save()
        out = run("tiler.core.graph", tmp_path)
        assert "Border: out of date, but edited by hand: kept as it is" in out and "[dem] " in out, out
        assert gpd.read_file(interim / "border" / "outer_border.gpkg").total_bounds[0] == pytest.approx(x0 - 500)
        assert "border: out of date, edited by hand" in run("tiler.core.graph", tmp_path, "--status")


def test_two_of_a_kind(tmp_path):
    make_project(tmp_path)
    g = synthetic_graph(tmp_path, margin_mm=4.0)
    g.add("dem", "rough", resampling="nearest", fill_max_dist_km=5.0)
    g.connect("heights", "rough", "data")
    g.connect("land", "rough", "extents")
    g.save()
    run("tiler.core.graph", tmp_path)
    assert not same_raster(tmp_path / "interim" / "dem" / "dem.tif", tmp_path / "interim" / "rough" / "dem.tif")


def test_heights_found_and_downloaded(tmp_path, server, monkeypatch):  # noqa: F811
    """The search, the download and the DEM as in the prep stages; --status asks no server; the archive knows whose the files are."""
    monkeypatch.setenv(dem_catalog.STAND_IN, server.url)
    project = tmp_path / "Projects" / "map"
    make_project(project)
    name = copernicus.SOURCES[1].tile_name(50, -154)
    url = f"/copernicus-dem-30m.s3.amazonaws.com/{name}/{name}.tif"
    server.files[url] = tile_from(project, 50, -154)
    g = synthetic_graph(project, margin_mm=4.0)
    g.set("heights", "files", [])
    g.save()
    assert "heights: waiting for" in run("tiler.core.graph", project, "--status") and not server.asked
    out = run("tiler.core.graph", project)
    assert "bare ground (automatic" in out and "Copernicus DEM GLO-30 (30 m, surface): 1 tiles" in out, out
    shared, path = tmp_path / "sources", f"elevation/copernicus_glo30/{name}.tif"
    assert (shared / path).read_bytes() == server.files[url]

    prep = project / "prep.toml"
    if os.environ.get("DEM_TILER_COMPARE"):                                            # main's stages, with the same border
        lines = [ln for ln in prep.read_text(encoding="utf-8").splitlines() if not ln.startswith("DEM_SOURCES")]
        prep.write_text("\n".join(lines) + '\nDEM_SOURCES = []\n[dem_collect]\nDEM_KIND = "automatic"\n', encoding="utf-8")
        (project / "outer_border.gpkg").write_bytes((project / "interim" / "border" / "outer_border.gpkg").read_bytes())
        os.rename(project / "graph.toml", project / "graph.away")                      # as `main` sees it
        r = in_main("tiler.core.prep_inputs", prep, "--only", "land_mask,dem_collect,dem")
        os.rename(project / "graph.away", project / "graph.toml")
        assert r.returncode == 0, r.stdout + r.stderr
        assert same_raster(project / "interim" / "dem.tif", project / "interim" / "dem" / "dem.tif")
    prep.unlink()
    (project / "project.toml").unlink()

    projects = tmp_path / "Projects"
    (shared / "elevation" / "stray.tif").write_bytes(b"x")
    g.disconnect("heights", "dem", "data")                                             # still this project's: unconnected, muted
    g.set("heights", "muted", True)
    g.save()
    entries = archive.inventory(shared, projects)
    assert [e.used_by for e in entries if path in e.files] == [["map"]] and [e.unlisted for e in archive.unused(entries)] == [["elevation/stray.tif"]]
    assert archive.graph_projects(projects) == []
    g.connect("heights", "dem", "data")
    g.set("heights", "muted", False)
    g.save()

    server.asked.clear()
    (shared / path).unlink()                                                           # gone: it is got again
    assert "heights: found, 1 file to download" in run("tiler.core.graph", project, "--status") and not server.asked
    run("tiler.core.graph", project)
    assert (shared / path).is_file()

    plan = project / "interim" / "heights" / "plan.json"
    text = plan.read_text(encoding="utf-8")
    plan.write_text("{", encoding="utf-8")
    assert archive.graph_projects(projects) == ["map"]                                 # can't be told what it uses
    plan.write_text(text, encoding="utf-8")
    write(project, g.saved + '\n[nodes.new]\ntype = "from_the_future"\n')
    assert archive.graph_projects(projects) == ["map"]


def test_what_nodes_know_themselves_is_listed(tmp_path):
    write(tmp_path, IOWA)
    assert [ds.path for ds in fetch.listed_datasets(tmp_path)] == ["outlines/us_states/cb_2023_us_state_500k.zip"]
    g = write(tmp_path, IOWA.replace("margin_mm = 0", "margin_mm = 0\nsea_mm = 5").replace("US-IA", "US-ME"))
    assert [ds.path for ds in fetch.listed_datasets(tmp_path)][1:] == ["outlines/natural_earth/ne_10m_admin_0_countries_lakes.zip"]
    seen = {s["node"]: s for s in status(g)}
    assert seen["region"]["text"] == "not run yet, 1 file to download" and seen["magic"]["state"] == "problem" and seen["print"]["state"] == "new"


def test_land_around_the_region(tmp_path):
    """Unmapped Land without a source of its own: from the region, and listed; it follows the region's settings."""
    g = write(tmp_path, IOWA)
    g.add("unmapped_land", "beyond")
    g.connect("land", "beyond", "mapped_land")

    def seen():
        g.save()
        node = g.kind("beyond")
        ctx = g.ctx("beyond")
        return [Path(p).name for p in node.sources(ctx)], node.params(ctx), g.problems("beyond"), [Path(ds.path).name for ds in fetch.listed_datasets(tmp_path) or []]
    states, world, canada = "cb_2023_us_state_500k.zip", "ne_10m_admin_0_countries_lakes.zip", "lpr_000b21a_e.zip"
    assert seen() == ([states, world], {"filters": ["STUSPS NOT IN ('IA')", "ADM0_A3 NOT IN ('USA', 'CAN')"]}, [], [states, world])
    g.set("region", "places", ["US-ME", "US-IA"])
    files, params, wrong, listed = seen()
    assert files == [states, canada, world] and "'IA', 'ME'" in params["filters"][0] and not wrong and set(listed) == {states, canada, world}
    g.set("region", "places", [])
    assert seen()[0] == [] and seen()[2] == []                                                  # the region says what is wrong
    g.set("region", "places", ["US-IA"])
    g.set("beyond", "where", "a = 1")
    assert "need an own source" in seen()[2][0]
    g.set("beyond", "source", "mine.gpkg")
    assert seen() == (["mine.gpkg"], {}, [], [states])


def test_events_and_stopping(tmp_path):
    """Killed half way: its children end, too, and the next run goes on from there."""
    make_project(tmp_path)
    synthetic_graph(tmp_path, margin_mm=4.0)
    p = subprocess.Popen([sys.executable, "-m", "tiler.core.graph", str(tmp_path), "--events"], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         encoding="utf-8")
    seen = []
    for line in p.stdout:
        assert line.startswith("\x1e"), line
        seen.append(json.loads(line[1:]))
        if seen[-1].get("node") == "border" and seen[-1]["event"] == "node" and seen[-1]["state"] == "running":
            break
    p.kill()
    p.communicate(timeout=30)                                                          # comes back once no child holds the pipe any more
    assert {"region", "print"} <= {e["node"] for e in seen if e["event"] == "node" and e["state"] == "current"}
    assert any(e["event"] == "text" and e["node"] == "region" for e in seen)
    out = run("tiler.core.graph", tmp_path)
    assert "2 up to date" in out and "edited" not in out, out
    r = subprocess.run([sys.executable, "-m", "tiler.core.graph", str(tmp_path), "--to", "nobody"], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 1 and "there is no node 'nobody'; there are: region, print" in r.stderr


def test_steps_are_told_when_they_start(capsys, monkeypatch):
    """Each event starts a line of its own, also inside a step; without --events the line is written in two halves, as before."""
    monkeypatch.setattr(prep_tools, "EVENTS", True)
    with prep_tools.step("Outer"):
        prep_tools.chunk_progress(1, 2, "Tiles")
        with prep_tools.step("Inner"):
            pass
    lines = capsys.readouterr().out.rstrip("\n").split("\n")             # splitlines() would split at \x1e, too
    assert [json.loads(x[1:]).get("text", "Tiles") for x in lines if x.startswith("\x1e")] == ["Outer", "Tiles", "Inner"]
    assert [x for x in lines if "\x1e" not in x] == ["  Inner ... done (0s)", "  Outer ... done (0s)"] and len(lines) == 5
    monkeypatch.setattr(prep_tools, "EVENTS", False)
    with prep_tools.step("Plain"):
        assert capsys.readouterr().out == "  Plain ..."
    assert capsys.readouterr().out == " done (0s)\n"


def test_a_node_stopped_while_its_process_starts(tmp_path):
    make_project(tmp_path)
    processes = Processes(synthetic_graph(tmp_path, margin_mm=4.0))
    ended = []
    thread = threading.Thread(target=lambda: ended.append(processes("region")), daemon=True)
    thread.start()
    while not processes.alive and thread.is_alive():
        time.sleep(0.001)
    processes.cancel("region")
    thread.join(20)
    assert ended == [STOPPED] and processes("region") == STOPPED and not processes.alive


def test_one_node_is_stopped(tmp_path):
    """The rest of the run goes on, what needs it is left out, and the next run makes it."""
    make_project(tmp_path)
    synthetic_graph(tmp_path, margin_mm=4.0)
    p = subprocess.Popen([sys.executable, "-m", "tiler.core.graph", str(tmp_path), "--events", "--listen", "--at-once", "1"], cwd=ROOT,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8")
    ends = {}
    for line in p.stdout:
        assert line.startswith("\x1e"), line
        e = json.loads(line[1:])
        if e["event"] == "node" and e["state"] != "running":
            ends[e["node"]] = e["state"]
        elif e["event"] == "node" and e["node"] == "region":                           # one running, one that waits for its turn
            p.stdin.write("nonsense\nstop nobody\nstop region\nstop dem\n")
            p.stdin.flush()
    assert p.wait(30) == 1 and ends["region"] == ends["dem"] == "stopped" and ends["print"] == "current", ends
    assert {ends[i] for i in ("border", "land", "heights")} == {"skipped"}, ends
    p.stdin.close()
    assert "Traceback" not in run("tiler.core.graph", tmp_path) and set(states(tmp_path).values()) == {"current"}


# ---------------------------------------------------------------- what the editor needs
def basics(folder, size_mm=300.0):
    """A small graph from a US state to its terrain, wired: what the editor's tests work on."""
    g = Graph(folder)                                               # places: on the dots of the canvas, 24 apart
    g.add("region", at=(0, 0), template="us_states")
    g.add("print", at=(0, 144), size_mm=size_mm)
    g.add("border", at=(264, 48), margin_mm=0)
    g.add("land_mask", at=(264, 216))
    g.add("heights_data", at=(528, 120))
    g.add("dem", at=(792, 192))
    for link, node_id, name in (("region", "border", "outline"), ("print", "border", "print"), ("region", "land_mask", "outline"),
                                ("land_mask", "heights_data", "extents"), ("heights_data", "dem", "data"), ("land_mask", "dem", "extents")):
        g.connect(link, node_id, name)
    return g


def test_empty_project_is_wired_and_placed(tmp_path):
    g = templates.empty(tmp_path / "Map", 400)
    assert g.ids == ["region", "print", "border", "land", "heights", "dem", "grid", "paint", "tiles", "bambu", "info"]       # no layers: as main's empty project
    assert g.settings("print")["size_mm"] == 400
    assert all(g.position(i) for i in g.ids) and len({g.position(i) for i in g.ids}) == len(g.ids)
    assert all(not x % 24 for i in g.ids for x in g.position(i))                     # on the dots
    assert [i for i in g.ids if g.problems(i)] == ["region"]                           # only the place is missing
    assert set(g.links("tiles")) == {"heights", "mapped_land", "paint", "grid"}


def test_refusal_says_why_and_changes_nothing(tmp_path):
    g = basics(tmp_path / "Map")
    before = g.text
    assert g.refusal("region", "land_mask", "outline") == ""
    assert "outline is needed" in g.refusal("print", "land_mask", "outline")
    assert g.refusal("dem", "border", "outline") and g.text == before


def test_what_a_change_puts_behind(tmp_path):
    """behind(): from the graph alone, before anything has run."""
    make_project(tmp_path)
    g = synthetic_graph(tmp_path)
    was = g.wiring()
    for i in g.ids:
        assert was[i][0] in was[i][1]
    assert g.behind(was) == set()
    g.move("border", 500, 500)
    g.set("border", "label", "Edge")
    assert g.behind(was) == set()
    for i in g.ids:                                                 # whatever changes: itself and all that depends on it, by the frame or by a noodle
        other = Graph(g.folder, g.text)
        other._raw(i)
        other.doc["nodes"][i]["muted"] = True
        other._forget()
        assert other.behind(was) >= {i} | {n for n in g.ids if i in g.before(n)}, i
    behind = {n for n in g.ids if "border" in g.before(n)}
    assert any(g.kind(n).needs_frame and not any("border" in x for x in g.links(n).values()) for n in behind)      # there are some without a noodle to it
    key = next(s.key for s in g.kind("border").settings if s.kind == "number" and g.settings("border")[s.key] is not None)
    old = g.settings("border")[key]
    g.set("border", key, old + 3)
    assert g.behind(was) == {"border"} | behind
    g.set("border", key, old)                                       # as it was: at once nothing is
    assert g.behind(was) == set()


def test_what_a_graph_remembers_is_never_stale(tmp_path):
    """Its answers are kept until the next change: after each one they are those of the same file read anew."""
    g = basics(tmp_path, 200)

    def answers(g):
        return {i: (g.raw(i), type(g.kind(i)), g.kind(i).outputs, g.label(i), g.settings(i), g.links(i), g.outputs(i), g.deps(i), g.deps(i, muting=False), g.before(i),
                    g.problems(i)) for i in g.ids}, g.order(), g.frames(), g.sizer()

    def check():
        assert answers(g) == answers(Graph(tmp_path, g.text))
    check()
    land = next(i for i in g.ids if g.raw(i)["type"] == "land_mask")
    border = g.frames()[0]
    name, (link, *_) = next(iter(g.links(land).items()))
    made = []
    for act in (lambda: g.set(land, "label", "Mine"), lambda: g.set(land, "muted", True), lambda: g.set(land, "muted", False),
                lambda: g.disconnect(link, land, name), lambda: g.connect(link, land, name),
                lambda: made.append(g.add("file")), lambda: g.set(made[0], "kind", "heights"), lambda: g.set(made[0], "kind", "mask"),
                lambda: made.append(g.add("grow")), lambda: g.connect(land, made[1], g.kind(made[1]).inputs[0].name),
                lambda: g.swap(border, "frame_picker"), lambda: g.swap(border, "border"),
                lambda: g.note(land, "classes_from", "x"), lambda: g.note(land, "classes_from", ""),
                lambda: g.remove(land), lambda: g.remove(border)):
        act()
        check()
    g.raw("region")["type"] = "other"                                                  # a copy: changing it changes nothing
    g.ids.clear()
    g.deps(made[1]).append("x")
    check()
