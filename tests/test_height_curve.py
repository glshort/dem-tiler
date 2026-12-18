"""HEIGHT_CURVE: heights bent by a power, the map's highest land left where it is, the same rule for every tile and the preview."""
import subprocess
import sys

import numpy as np
import pytest

from synthetic import ROOT, make_project
from test_heights_from import high_dem
from tiler.core import build_tiles, relief
from tiler.core.config import load_config
from tiler.core.tile_preview import read_tile


def test_the_curve():
    z = np.array([-5, 0, 10, 100, 1000, 4000], dtype=np.float32)
    assert relief.curve(z, 1.0, 4000) is z
    bent = relief.curve(z, 0.5, 4000)
    assert bent.dtype == np.float32 and bent[0] == -5 and bent[1] == 0                  # the sea stays
    assert bent[-1] == pytest.approx(4000) and (np.diff(bent[1:]) > 0).all()           # the top stays, the order too
    assert (bent[2:-1] > z[2:-1]).all() and bent[2] == pytest.approx(200)              # low ground rises: 4000 * sqrt(10 / 4000)
    assert (relief.curve(z, 1.5, 4000)[2:-1] < z[2:-1]).all()


def test_off_unless_set(tmp_path, monkeypatch):
    high_dem(tmp_path / "dem.tif")
    project, _ = make_project(tmp_path / "p")
    off, one, half = (load_config(project, DEM_PATH=str(tmp_path / "dem.tif"), **more) for more in ({}, {"HEIGHT_CURVE": 1}, {"HEIGHT_CURVE": 0.5}))
    assert off.HEIGHT_CURVE == 1.0
    z = np.array([0, 100, 800], dtype=np.float32)
    assert build_tiles.bend(off, z) is z and build_tiles.map_top(half) == pytest.approx(800)
    assert build_tiles.bend(half, z)[1] == pytest.approx(800 * (100 / 800) ** 0.5)
    monkeypatch.setattr(build_tiles, "input_ids", lambda cfg: ())
    assert build_tiles.tile_signature(off) == build_tiles.tile_signature(one) != build_tiles.tile_signature(half)
    for wrong in (0, 3, "x", True):
        with pytest.raises(SystemExit, match="HEIGHT_CURVE"):
            load_config(project, HEIGHT_CURVE=wrong)


def test_from_the_lowest_land_the_top_is_measured_from_there(tmp_path):
    high_dem(tmp_path / "dem.tif")
    project, _ = make_project(tmp_path / "p")
    cfg = load_config(project, DEM_PATH=str(tmp_path / "dem.tif"), HEIGHTS_FROM_LOWEST_LAND=True, HEIGHT_CURVE=0.5)
    assert build_tiles.map_top(cfg) == pytest.approx(800 - 600 + cfg.MIN_LAND_ELEV_M)


def test_the_suggestion_follows_the_curve(tmp_path):
    high_dem(tmp_path / "dem.tif")
    straight, bent = (relief.suggest(tmp_path / "dem.tif", 80_000, True, p) for p in (1.0, 0.3))
    assert bent.highest_mm / bent.factor == pytest.approx(straight.highest_mm / straight.factor)     # the top stays
    assert bent.relief_mm / bent.factor != pytest.approx(straight.relief_mm / straight.factor, rel=0.01)


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    build, prep = make_project(tmp_path_factory.mktemp("map"), variant="full")
    subprocess.run([sys.executable, "-m", "tiler.core.prep_inputs", str(prep)], cwd=ROOT, check=True, capture_output=True)
    return build


def test_the_preview_bends_as_the_tile_is_built(project):
    cfg = load_config(project, HEIGHT_CURVE=0.5)
    straight = read_tile(cfg, "4")
    assert straight.curve == 1.0 and straight.top_m > 0
    tile = straight.bent(0.5)
    assert tile.bent(0.5) is tile and tile.highest_m >= straight.highest_m and tile.heights.mean() > straight.heights.mean() + 50
    build_tiles.build(cfg, tiles=["4"])
    V, _, _, _ = build_tiles.read_tile_3mf(build_tiles.output_path(cfg, "tile_04"))
    assert V[:, 2].max() - cfg.SEA_Z == pytest.approx(tile.highest_mm(cfg.VERT_EXAG), abs=0.05)
    land = V[V[:, 2] > cfg.SEA_Z + 0.01, 2] - cfg.SEA_Z
    low = (straight.heights[straight.heights > 0].min() * straight.mm_per_m * cfg.VERT_EXAG + straight.step_mm)
    assert np.percentile(land, 5) > low + 0.2                       # the low ground stands higher than it would straight
