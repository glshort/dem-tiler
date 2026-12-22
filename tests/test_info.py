"""Citations & Info: a page about the map with citations, colours, scale and exaggeration."""
import shutil

from synthetic import run
from test_graph_tiles import tiles_graph
from test_nodes import add, states
from tiler.core import about


def test_info_page(tmp_path):
    g = tiles_graph(tmp_path)
    shared = tmp_path / "sources" / "elevation" / "testdem"            # the heights from the shared folder, listed with a citation
    shared.mkdir(parents=True)
    shutil.move(tmp_path / "dem_source.tif", shared / "dem_source.tif")
    g.set("heights", "files", ["sources/elevation/testdem/"])
    (tmp_path / "SOURCES.md").write_text("# Sources\n\n## elevation/testdem/\n- what: Test DEM, 100 m\n- page: https://example.org/dem\n"
                                         "- licence: CC BY 4.0\n- cite: Someone, A. (2020). The test DEM. https://doi.org/10.0/x\n- downloaded: 2026-01-02\n\n"
                                         "## elevation/testdem/dem_source.tif\n", encoding="utf-8")
    add(g, "info", "page", {}, region="Test Island")
    g.save()
    out = run("tiler.core.graph", tmp_path, "--to", "page")
    page = (tmp_path / "interim" / "page" / "info.md").read_text(encoding="utf-8")
    assert states(g)["page"] == "current"
    assert page.startswith("# Test Island: citations and info")
    assert "Someone, A. (2020). The test DEM. https://doi.org/10.0/x. Accessed 2026-01-02." in page and "Licence: CC BY 4.0" in page
    assert "**Test DEM, 100 m**, for terrain heights" in page
    assert "land_source.gpkg: no source recorded" in page and "no source recorded for land_source.gpkg" in out      # a file of the project's own
    assert "Vertical exaggeration: x 2" in page and "printed as 4 tiles" in page and "1 : " in page
    assert "Real-world width (east-west): " in page and "Real-world height (north-south): " in page
    assert "forest" in page and "glaciers and ice fields" in page and "lakes and rivers" in page and "neighbouring land" in page
    assert "## Blurbs to start from" in page and "Credit line:** Data: Test DEM, 100 m." in page

    g.set("build", "vert_exag", 3.0)                                      # what it tells of is set in Build Tiles too
    g.save()
    assert states(g)["page"] == "outdated"
    run("tiler.core.graph", tmp_path, "--to", "page")
    assert "Vertical exaggeration: x 3" in (tmp_path / "interim" / "page" / "info.md").read_text(encoding="utf-8")


def test_colour_names_and_citations():
    assert about.colour_name("#0163A6") == "dark blue" and about.colour_name("#FFFFFF") == "white" and about.colour_name("#22624F") == "dark green"
    assert about.colour_name("nonsense") == ""
    e = {"name": "Glaciers 2020", "what": "Glacier outlines, 2020", "cite": "doi:10.1/abc", "url": "", "page": "https://x.org/g", "downloaded": "2026-12-14"}
    assert about.citation(e) == "Glacier outlines, 2020. doi:10.1/abc. Accessed 2026-12-14."
    usgs = {**e, "name": "USGS 3DEP 1/3", "what": "", "cite": "U.S. Geological Survey, 3D Elevation Program"}
    assert about.citation(usgs) == "U.S. Geological Survey, 3D Elevation Program. https://x.org/g. Accessed 2026-12-14."
    bare = {"name": "Lakes", "what": "", "cite": "", "url": "https://x.org/l.zip", "page": "", "downloaded": ""}
    assert about.citation(bare).startswith("Lakes. https://x.org/l.zip.") and "No citation listed" in about.citation(bare)
