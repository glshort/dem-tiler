"""End-to-end run on the synthetic map: prep stages, then the tiler, as separate processes (build_tiles reads its config from
sys.argv at import time, so it cannot be imported here until plan step 2)."""
import subprocess
import sys
import zipfile

import geopandas as gpd
import numpy as np
import pytest
import rasterio

from synthetic import NODATA, ROOT, make_project


def run(module, *args):
    r = subprocess.run([sys.executable, "-m", module, *map(str, args)], cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    folder = tmp_path_factory.mktemp("map")
    build, prep = make_project(folder, n_workers=2)      # 2: also covers the "spawn" workers re-importing the module
    run("tiler.core.prep_inputs", prep)
    return folder, build, prep


def test_prep_outputs(project):
    folder, _, prep = project
    land = gpd.read_file(folder / "interim" / "land_mask.gpkg")
    assert land.area_km2.sum() == pytest.approx(380, abs=2)
    with rasterio.open(folder / "interim" / "dem_mosaic.tif") as before, rasterio.open(folder / "interim" / "dem.tif") as after:
        assert after.res == (134.0, 134.0)               # 0.67 x 0.4 mm nozzle at 1 : 500,000
        assert (before.read(1) == NODATA).any()
        z = after.read(1)
        assert np.isfinite(z).all() and (z != NODATA).all()
    again = run("tiler.core.prep_inputs", prep)
    assert "Land mask: up to date" in again and "DEM: up to date" in again


def test_build_tiles(project):
    folder, build, _ = project
    out = run("tiler.core.build_tiles", build)
    assert "4 built" in out and "FAILED" not in out and "NOT WATERTIGHT" not in out, out
    tiles = sorted((folder / "tiles").glob("*.3mf"))
    assert [t.name for t in tiles] == [f"tile_{i:02d}.3mf" for i in (1, 2, 3, 4)]
    for t in tiles:
        with zipfile.ZipFile(t) as z:
            assert z.testzip() is None
            assert any(b"paint_color" in z.read(n) for n in z.namelist() if n.endswith(".model"))
