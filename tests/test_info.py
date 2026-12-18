"""The stage Citations & Info: a page about the map with citations, colours, scale and exaggeration."""
import shutil

from synthetic import make_project
from test_pipeline import run, states
from tiler.core import about


def set_line(path, key, value):
    path.write_text("\n".join(f"{key} = {value}" if line.split("=")[0].strip() == key else line
                              for line in path.read_text(encoding="utf-8").splitlines()) + "\n", encoding="utf-8")


def test_info_page(tmp_path):
    cfg, prep = make_project(tmp_path, variant="full")
    shared = tmp_path / "sources" / "elevation" / "testdem"            # the heights from the shared folder, listed with a citation
    shared.mkdir(parents=True)
    shutil.move(tmp_path / "dem_source.tif", shared / "dem_source.tif")
    set_line(prep, "DEM_SOURCES", '["sources/elevation/testdem/"]')
    (tmp_path / "SOURCES.md").write_text("# Sources\n\n## elevation/testdem/\n- what: Test DEM, 100 m\n- page: https://example.org/dem\n"
                                         "- licence: CC BY 4.0\n- cite: Someone, A. (2020). The test DEM. https://doi.org/10.0/x\n- downloaded: 2026-01-02\n\n"
                                         "## elevation/testdem/dem_source.tif\n", encoding="utf-8")
    prep.write_text(prep.read_text(encoding="utf-8") + '\n[info]\nREGION = "Test Island"\n', encoding="utf-8")
    assert states(prep)["info"] == ("waiting", False)                 # for the DEM
    out = run("tiler.core.prep_inputs", prep)
    page = (tmp_path / "interim" / "info.md").read_text(encoding="utf-8")
    assert states(prep)["info"] == ("current", False)
    assert page.startswith("# Test Island: citations and info")
    assert "Someone, A. (2020). The test DEM. https://doi.org/10.0/x. Accessed 2026-01-02." in page and "Licence: CC BY 4.0" in page
    assert "**Test DEM, 100 m**, for terrain heights" in page
    assert "land_source.gpkg: no source recorded" in page and "no source recorded for land_source.gpkg" in out      # a file of the project's own
    assert "Vertical exaggeration: x 2" in page and "printed as 4 tiles" in page and "1 : " in page
    assert "Real-world width (east-west): 40 km (25 mi)" in page and "Real-world height (north-south): 30 km (19 mi)" in page
    assert "forest" in page and "glaciers and ice fields" in page and "lakes and rivers" in page and "neighbouring land" in page
    assert "## Blurbs to start from" in page and "Credit line:** Data: Test DEM, 100 m." in page

    set_line(cfg, "VERT_EXAG", "3.0")                                   # what it tells of is set in project.toml too
    assert states(prep)["info"] == ("outdated", False)
    run("tiler.core.prep_inputs", prep, "--only", "info")
    assert "Vertical exaggeration: x 3" in (tmp_path / "interim" / "info.md").read_text(encoding="utf-8")


def test_colour_names_and_citations():
    assert about.colour_name("#0163A6") == "dark blue" and about.colour_name("#FFFFFF") == "white" and about.colour_name("#22624F") == "dark green"
    assert about.colour_name("nonsense") == ""
    e = {"name": "Glaciers 2020", "what": "Glacier outlines, 2020", "cite": "doi:10.1/abc", "url": "", "page": "https://x.org/g", "downloaded": "2026-12-14"}
    assert about.citation(e) == "Glacier outlines, 2020. doi:10.1/abc. Accessed 2026-12-14."
    usgs = {**e, "name": "USGS 3DEP 1/3", "what": "", "cite": "U.S. Geological Survey, 3D Elevation Program"}
    assert about.citation(usgs) == "U.S. Geological Survey, 3D Elevation Program. https://x.org/g. Accessed 2026-12-14."
    bare = {"name": "Lakes", "what": "", "cite": "", "url": "https://x.org/l.zip", "page": "", "downloaded": ""}
    assert about.citation(bare).startswith("Lakes. https://x.org/l.zip.") and "No citation listed" in about.citation(bare)
