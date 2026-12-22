"""Groups: a way of looking at the graph. Making, opening and undoing them changes no result and puts nothing out of date."""
import pytest

from synthetic import make_project, run
from test_graph import synthetic_graph
from tiler.core.graph import Graph, GraphError
from tiler.core.prep_tools import content_id
from tiler.core.runner import status


def results(folder):
    """{file: its content} of every node's results (gpkg by what is in them, not their bytes, which hold the time they were written)."""
    return {p.relative_to(folder): content_id(p) for p in (folder / "interim").rglob("*") if p.suffix in (".gpkg", ".tif", ".json") and p.name != "node.json"}


def states(g):
    return {s["node"]: s["state"] for s in status(g)}


def test_grouping_puts_nothing_out_of_date(tmp_path):
    make_project(tmp_path)
    synthetic_graph(tmp_path)
    assert "6 of 6 nodes run" in run("tiler.core.graph", tmp_path)
    plain = results(tmp_path)
    g = Graph.load(tmp_path)
    group = g.group(["land", "heights", "dem"])
    g.set_group(group, "label", "Terrain")
    g.set_group(group, "open", True)
    g.move(group, 240, 96)
    g.save()
    assert group == "group" and "[groups.group]" in g.text and g.group_of("dem") == group and g.group_label(group) == "Terrain" and g.is_open(group)
    assert set(states(g).values()) == {"current"}
    assert "0 of 6 nodes run" in run("tiler.core.graph", tmp_path)

    # the same results from nothing, with the group in place
    for p in (tmp_path / "interim").rglob("node.json"):
        p.unlink()
    assert "6 of 6 nodes run" in run("tiler.core.graph", tmp_path, "--force")
    assert results(tmp_path) == plain and len(plain) >= 6

    g = Graph.load(tmp_path)
    g.ungroup(group)
    assert "groups" not in g.text and g.position(group) is None and set(states(g).values()) == {"current"}


def test_sockets_of_a_group(tmp_path):
    make_project(tmp_path)
    g = synthetic_graph(tmp_path)
    group = g.group(["land", "heights", "dem"])
    ins, outs = g.sockets(group)
    assert ins == [("outline", "outline", False, [("land", "outline")])]
    assert outs == [("Elevation Model", "dem")]                       # land and heights are used inside only
    g.add("tile_grid", "grid")
    g.add("build_tiles", "tiles")
    g.connect("land", "tiles", "mapped_land")
    assert [name for name, _ in g.sockets(group)[1]] == ["Mapped Land Mask", "Elevation Model"]

    # inputs of the same name that get the same links are one socket; a noodle to it goes to all of them
    g2 = Graph(tmp_path / "other")
    for i in ("a", "b"):
        g2.add("grow", i)
    g2.add("land_mask", "land")
    both = g2.group(["a", "b"], "both")
    assert [(s[0], s[3]) for s in g2.sockets(both)[0]] == [("in", [("a", "in"), ("b", "in")])]
    g2.connect("land", both, "in")
    assert g2.links("a") == g2.links("b") == {"in": ["land"]}
    g2.disconnect("land", "b", "in")
    assert [s[0] for s in g2.sockets(both)[0]] == ["in", "in 2"]
    assert g2.refusal("land", both, "nothing") == "both has no input nothing"


def test_group_rules(tmp_path):
    make_project(tmp_path)
    g = synthetic_graph(tmp_path)
    group = g.group(["land", "heights"], "terrain")
    with pytest.raises(GraphError, match="in Group already"):
        g.group(["heights", "dem"])
    with pytest.raises(GraphError, match="already"):
        g.group(["dem"], "land")
    with pytest.raises(GraphError, match="already"):
        g.add("dem", "terrain")
    assert g.add("dem") == "dem_2"

    g.remove("heights")
    assert g.members(group) == ["land"]
    g.leave_group("land")
    assert group not in g.groups and "groups" not in g.text

    # ids that aren't there (typed by hand) are kept in the file, but not counted
    text = g.text + '\n[groups.typed]\nnodes = ["dem", "nothing"]\n'
    g = Graph(tmp_path, text)
    assert g.members("typed") == ["dem"] and '"nothing"' in g.text and g.group_of("dem") == "typed"
