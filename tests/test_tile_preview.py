"""The tile preview: the same land, heights and colours as the tile that is built."""
import subprocess
import sys

import numpy as np
import pytest

from synthetic import ROOT, make_project
from tiler.core import build_tiles, tile_preview
from tiler.core.config import load_config
from tiler.core.tile_preview import MATERIALS, picture, read_tile


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    build, prep = make_project(tmp_path_factory.mktemp("map"), variant="full")
    subprocess.run([sys.executable, "-m", "tiler.core.prep_inputs", str(prep)], cwd=ROOT, check=True, capture_output=True)
    return build


def at(tile, cfg, dx, dy, east=True, north=True):
    """What lies dx, dy metres from the island's centre, where four tiles meet. east, north: which of them this one is."""
    h, w = tile.material.shape
    pixel = tile.pixel_mm * cfg.MM_TO_M
    col = int(dx / pixel) if east else w - 1 - int(-dx / pixel)
    row = h - 1 - int(dy / pixel) if north else int(-dy / pixel)
    return MATERIALS[tile.material[row, col]]


def test_every_colour_is_in_its_place(project):
    cfg = load_config(project)
    tile = read_tile(cfg, "4")                                       # north-east
    for place, what in (((500, 500), "SURFACE_ICE_FILAMENT"), ((4_000, 3_000), "SURFACE_WATER_FILAMENT"), ((6_000, 500), "ALL_VEG_FILAMENT"),
                        ((1_000, 9_000), "LAND_BASE_FILAMENT"), ((14_000, 10_000), "BAMBU_SEA_FILAMENT")):
        assert at(tile, cfg, *place) == what
    assert at(read_tile(cfg, "tile_03"), cfg, -4_500, 300, east=False) == "FOREST_FILAMENT"
    south_east = read_tile(cfg, "2")
    assert at(south_east, cfg, 15_000, -3_000, north=False) == "UNMAPPED_FILAMENT"
    h, w = tile.material.shape
    assert (w * tile.pixel_mm, h * tile.pixel_mm) == tile.size_mm and 40 <= tile.size_mm[0] < 44 and 30 <= tile.size_mm[1] < 34      # with the rounded edge


def test_as_high_and_as_wide_as_the_tile_that_is_built(project):
    cfg = load_config(project)
    tile = read_tile(cfg, "4")
    build_tiles.build(cfg, tiles=["4"])
    V, F, _, paint = build_tiles.read_tile_3mf(build_tiles.output_path(cfg, "tile_04"))
    assert V[:, 2].max() - cfg.SEA_Z == pytest.approx(tile.highest_mm(cfg.VERT_EXAG), abs=0.05)
    assert sorted(np.ptp(V[:, :2], axis=0)) == pytest.approx(sorted(tile.size_mm), abs=0.2)
    tri = V[F]
    flat = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])[:, 2] / 2
    land = flat[(flat > 0) & (tri[:, :, 2].mean(axis=1) > cfg.SEA_Z + 0.01)].sum()
    assert (tile.material > tile_preview.SEA).sum() * tile.pixel_mm ** 2 == pytest.approx(land, rel=0.01)


def test_light_and_exaggeration(project):
    """Lit from the north-west; with another exaggeration only the slopes change."""
    cfg = load_config(project)
    colours = {m: (100, 100, 100) for m in MATERIALS}
    bright = {}
    for name in "23":                                               # south-east and north-west of the summit
        tile = read_tile(cfg, name)
        land = tile.material > tile_preview.SEA
        plain, steep = (picture(tile, colours, x) for x in (0.001, 4))
        assert set(plain[land][:, 0]) <= {89, 90} and (plain[~land & (tile.material > 0)] == steep[~land & (tile.material > 0)]).all()
        assert not plain[tile.material == 0][:, 3].any()
        bright[name] = steep[land][:, 0].mean()
    assert bright["3"] > 92 > 85 > bright["2"]
    assert tile.highest_mm(4) - tile.step_mm == pytest.approx(2 * (tile.highest_mm(2) - tile.step_mm))


def test_one_filament_without_painting(project):
    tile = read_tile(load_config(project, OUTPUT_FORMAT="stl"), "4")
    assert set(np.unique(tile.material)) <= {0, tile_preview.SEA} and tile.highest_m > 0


def test_command_line(project, tmp_path):
    out = tmp_path / "t.npz"
    run = [sys.executable, "-m", "tiler.core.tile_preview", str(project), "--out", str(out), "--tile"]
    subprocess.run([*run, "4"], cwd=ROOT, check=True, capture_output=True)
    a, b = tile_preview.load(out), read_tile(load_config(project), "4")
    assert (a.material == b.material).all() and a[3:] == b[3:] and isinstance(a.pixel_mm, float)
    bad = subprocess.run([*run, "9"], cwd=ROOT, capture_output=True, text=True)
    assert bad.returncode and "There is no tile '9'" in bad.stderr
