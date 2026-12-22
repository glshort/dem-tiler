"""Templates of one's own: a whole project or one group, saved, listed, made into a project or put into a graph."""
import geopandas as gpd
import pytest
import tomlkit
from shapely.geometry import box

from test_graph import basics
from tiler.core import templates
from tiler.core.graph import FILE, Graph, GraphError
from tiler.core.templates import insert_group, own_templates, project_from, save_template, templates_in


def nodes_of(g):
    """What makes the graph, without where it is."""
    doc = tomlkit.parse(g.text)
    doc.pop("template", None)
    return doc.unwrap()


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "Projects" / "Map"
    folder.mkdir(parents=True)
    g = basics(folder)
    (folder / "own").mkdir()
    gpd.GeoDataFrame(geometry=[box(0, 0, 1000, 1000)], crs="EPSG:3857").to_file(folder / "own" / "land.shp")
    g.set("region", "template", "file")
    g.set("region", "source", "own/land.shp")
    (folder / "SOURCES.md").write_text("## water/x.gpkg\n- url: https://example.org/x.gpkg\n", encoding="utf-8")
    (folder / "interim" / "dem").mkdir(parents=True)
    (folder / "interim" / "dem" / "dem.tif").write_bytes(b"a result")
    g.group(["heights_data", "dem"], label="Terrain")
    g.save()
    return g


def test_a_project_template_makes_the_same_graph(project, tmp_path):
    shelf = templates_in(tmp_path / "Projects")
    assert shelf == tmp_path / "Templates" and own_templates(shelf) == []
    t = save_template(project, shelf, "Small map", "A land of my own")
    assert (t.name, t.about, t.kind) == ("Small map", "A land of my own", "project") and own_templates(shelf) == [t]
    files = sorted(p.relative_to(t.folder).as_posix() for p in t.folder.rglob("*") if p.is_file())
    assert files == ["SOURCES.md", FILE, "own/land.cpg", "own/land.dbf", "own/land.prj", "own/land.shp", "own/land.shx"]       # no results
    with pytest.raises(GraphError, match="there is a template Small map already"):
        save_template(project, shelf, "Small map")
    save_template(project, shelf, "Small map", "again", replace=True)
    assert [x.about for x in own_templates(shelf)] == ["again"]
    for bad in ("", "a/b", "nul"):
        with pytest.raises(GraphError):
            save_template(project, shelf, bad)

    made = project_from(own_templates(shelf)[0], tmp_path / "Projects" / "Copy")
    assert nodes_of(made) == nodes_of(project) and Graph.load(made.folder).text == made.text
    assert (made.folder / "own" / "land.shp").is_file()
    assert (made.folder / "SOURCES.md").read_text(encoding="utf-8") == (project.folder / "SOURCES.md").read_text(encoding="utf-8")
    assert {i: made.problems(i) for i in made.ids} == {i: project.problems(i) for i in project.ids}
    assert made.groups == ["group"] and made.members("group") == ["heights_data", "dem"]
    bigger = project_from(own_templates(shelf)[0], tmp_path / "Projects" / "Big", size_mm=500)
    assert bigger.settings("print")["size_mm"] == 500
    with pytest.raises(GraphError, match="holds a project already"):
        project_from(t, made.folder)


def test_a_group_template_goes_into_a_graph(project, tmp_path):
    shelf = templates_in(tmp_path / "Projects")
    t = save_template(project, shelf, "Terrain", group="group")
    saved = Graph.load(t.folder)
    assert t.kind == "group" and saved.ids == ["heights_data", "dem"] and saved.links("dem") == {"data": ["heights_data"]}       # links from outside go
    assert saved.groups == ["group"] and not saved.is_open("group") and not (t.folder / "SOURCES.md").exists()
    assert own_templates(shelf, "group") == [t] and own_templates(shelf, "project") == []

    g = basics(tmp_path / "Projects" / "Other")
    made = insert_group(g, t, (480, 600))
    assert made == "group" and g.members(made) == ["heights_data_2", "dem_2"] and g.group_label(made) == "Terrain" and not g.is_open(made)
    assert g.links("dem_2") == {"data": ["heights_data_2"]} and g.links("heights_data_2") == {}
    assert g.position(made) == (480, 600) and g.position("heights_data_2") == (480, 600)
    again = insert_group(g, t, (0, 900))
    assert again == "group_2" and g.members(again) == ["heights_data_3", "dem_3"]


def test_only_one_outer_border(project, tmp_path):
    shelf = templates_in(tmp_path / "Projects")
    project.group(["region", "print", "border"], label="Start")
    t = save_template(project, shelf, "Start", group="group_2")
    g = basics(tmp_path / "Projects" / "Other")
    with pytest.raises(GraphError, match="only one Outer Border"):
        insert_group(g, t, (0, 0))
    empty = Graph(tmp_path / "Projects" / "Empty")
    insert_group(empty, t, (0, 0))
    assert empty.ids == ["region", "print", "border"] and empty.links("border") == {"outline": ["region"], "print": ["print"]}
    assert (empty.folder / "own" / "land.shp").is_file()                                 # the region's own land came along


def test_shared_sources_are_not_copied(project, tmp_path):
    shared = tmp_path / "Sources" / "land.shp"
    shared.parent.mkdir()
    shared.write_bytes(b"")
    project.set("region", "source", "../../Sources/land.shp")                         # stays as written: Templates/x is as deep as Projects/x
    assert templates.own_files(project, project.ids) == []
    t = save_template(project, templates_in(tmp_path / "Projects"), "Shared")
    assert Graph.load(t.folder).settings("region")["source"] == "../../Sources/land.shp" and not (t.folder / "own").exists()
    assert (t.folder / "../../Sources/land.shp").resolve() == shared.resolve()


def test_the_storage_folders_name(tmp_path):
    assert templates_in(tmp_path / "projects").name == "templates" and templates_in(tmp_path / "Projects").name == "Templates"
    assert templates.name_problem(" ") and not templates.name_problem("Iowa, 1 m")
