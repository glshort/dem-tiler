"""Loading and checking project files."""
import pickle

import pytest

from synthetic import ROOT, make_project
from tiler.core.config import load_config, read_toml


def load(folder, **overrides):
    return load_config(make_project(folder, overrides=overrides)[0])


def test_derived_values_and_defaults(tmp_path):
    cfg = load(tmp_path)
    assert cfg.SCALE == pytest.approx(500_000) and cfg.SCALE_FROM_SIZE
    assert cfg.MM_TO_M == cfg.SCALE / 1000 and cfg.SEA_Z == cfg.BASE_MM and cfg.TARGET_CELL_M == 134
    assert cfg.MARK_DEPTH_MM == cfg.OCEAN_LAYER_MM and cfg.UNMAPPED_FILAMENT == cfg.LAND_BASE_FILAMENT      # left out in the file
    assert cfg.PAINT_SLOTS == {2, 3, 4, 5, 6}
    assert cfg.DEM_PATH == str(tmp_path / "interim" / "dem.tif")


def test_read_only_and_picklable(tmp_path):
    cfg = load(tmp_path)
    with pytest.raises(AttributeError):
        cfg.BASE_MM = 1.0
    assert vars(pickle.loads(pickle.dumps(cfg))) == vars(cfg)          # this is how workers get it


@pytest.mark.parametrize("section, key, value, message", [
    ("print", "CRS", 4326, "not projected"),
    ("print", "PRINT_SIZE_MM", "", "PRINT_SIZE_MM"),
    ("colours", "OUTPUT_FORMAT", "obj", "OUTPUT_FORMAT"),
    ("land_modifier", "LAND_BASE_FILAMENT", 0, "LAND_BASE_FILAMENT"),
    ("land_modifier", "MODIFIER_ABOVE_SEA_MM", 0.5, "MODIFIER_ABOVE_SEA_MM"),
    ("top_edge", "BULLNOSE_ROWS", 1, "BULLNOSE_ROWS"),
    ("terrain", "TYPO_KEY", 1, "unknown keys"),
])
def test_bad_values_stop_with_a_message(tmp_path, section, key, value, message):
    with pytest.raises(SystemExit, match=message):
        load(tmp_path, **{section: {key: value}})


def test_shipped_configs_have_every_key():
    for p in ("configs/defaults.toml", "projects/alaska/project.toml"):
        read_toml(ROOT / p)
