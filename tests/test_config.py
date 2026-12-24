"""The tiler's settings: derived values, checks, plate placement."""
import pickle
import re
import zipfile

import numpy as np
import pytest
import shapely
from shapely.geometry import box

from synthetic import ROOT, make_project
from tiler.core import layout
from tiler.core.build_tiles import dual_zone_x, find_prime_tower_spot, write_bambu_project
from tiler.core.config import TEMPLATES, make_config, read_toml


def load(folder, **overrides):
    path = make_project(folder, overrides=overrides)[0]
    return make_config(read_toml(path), path)


def test_derived_values_and_defaults(tmp_path):
    cfg = load(tmp_path)
    assert cfg.SCALE == pytest.approx(500_000) and cfg.SCALE_FROM_SIZE
    assert cfg.MM_TO_M == cfg.SCALE / 1000 and cfg.SEA_Z == cfg.BASE_MM and cfg.TARGET_CELL_M == 134
    assert cfg.MARK_DEPTH_MM == cfg.OCEAN_LAYER_MM and cfg.UNMAPPED_FILAMENT == cfg.LAND_BASE_FILAMENT      # left out in the file
    assert cfg.PAINT_SLOTS == {1, 2, 3, 4, 5}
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
    ("plate_fitting", "DUAL_X_MM", 60, "DUAL_X_MM"),
    ("top_edge", "BULLNOSE_ROWS", 1, "BULLNOSE_ROWS"),
    ("terrain", "TYPO_KEY", 1, "unknown keys"),
])
def test_bad_values_stop_with_a_message(tmp_path, section, key, value, message):
    with pytest.raises(SystemExit, match=message):
        load(tmp_path, **{section: {key: value}})


def test_tiles_are_centred_where_both_nozzles_reach(tmp_path):
    """H2C: 25 to 325 mm on a 330 mm bed. Without DUAL_X_MM the zone is centred on the bed, as on the H2D."""
    fitting = {"BED_W_MM": 330.0, "DUAL_W_MM": 300.0, "DUAL_X_MM": 25.0}
    cfg = load(tmp_path / "a", plate_fitting=fitting)
    tile = box(50, 40, 300, 290)                                       # centred in that zone, with too little room beside it for the tower
    x, y, dx, dy = find_prime_tower_spot(cfg, [tile], 330, 320, "t", 35, 45, 8, movable={0})
    assert dual_zone_x(cfg, 330) == (25, 325) and 30 <= x and x + 35 <= 320
    assert 25 <= 50 + dx and 300 + dx <= 325
    assert dual_zone_x(load(tmp_path / "b"), 350) == (25, 325)

    cfg = load(tmp_path / "c", plate_fitting={**fitting, "PRIME_TOWER_AUTOPLACE": False})
    V = np.array([(0, 0, 0), (250, 0, 0), (250, 250, 0), (0, 250, 0), (0, 0, 10), (250, 0, 10), (250, 250, 10), (0, 250, 10)], dtype=np.float32)
    F = np.array([(0, 2, 1), (0, 3, 2)])
    for is_tile, left in ((True, 50), (None, 40)):                     # a key or template only needs one nozzle: centred on the bed
        path = tmp_path / "plate.3mf"
        write_bambu_project(cfg, path, [{"name": "p", "items": [{"name": "i", "load": lambda: (V, F, is_tile)}]}], 330, 320, bar_label=None)
        with zipfile.ZipFile(path) as z:
            xml = z.read("3D/3dmodel.model").decode()
        assert float(re.search(r'<item [^>]*transform="([^"]+)"', xml)[1].split()[9]) == left


def test_tower_search_skips_only_hopeless_shifts(tmp_path, monkeypatch):
    """The shortcut for convex outlines finds the same spot as trying every shift."""
    cfg = load(tmp_path)
    outlines = [box(175 - w / 2, 160 - d / 2, 175 + w / 2, 160 + d / 2).buffer(-20).buffer(20) for w, d in ((222, 252), (219, 290), (270, 230), (285, 305))]
    find = lambda: [layout.find_prime_tower_spot(cfg, [o], 350, 320, 60, 60, 8, {0}) for o in outlines]
    quick = find()
    monkeypatch.setattr(layout.shapely, "convex_hull", lambda g: box(0, 0, 1e4, 1e4))          # nothing counts as convex: no shortcut
    assert quick == find()
    assert any(s[2:4] != (0, 0) for s in quick) and not quick[-1][4]


def test_built_in_slicer_templates(tmp_path):
    """Used unless the project names a file, or none."""
    path, _ = make_project(tmp_path)
    text = path.read_text(encoding="utf-8")
    for value, file in (("", TEMPLATES["BAMBU_TEMPLATE_3MF"]), ("mine.3mf", tmp_path / "mine.3mf"), ("none", None)):
        path.write_text(re.sub(r'(?m)^BAMBU_TEMPLATE_3MF = .*$', f'BAMBU_TEMPLATE_3MF = "{value}"', text), encoding="utf-8")
        assert make_config(read_toml(path), path).BAMBU_TEMPLATE_3MF == (file and str(file))
    path.write_text(re.sub(r"(?m)^(TEMPLATES_)?BAMBU_TEMPLATE_3MF = .*\n", "", text), encoding="utf-8")
    cfg = make_config(read_toml(path), path)
    assert all(getattr(cfg, key) == str(file) and file.is_file() for key, file in TEMPLATES.items())


def test_shipped_configs_have_every_key():
    for p in ("configs/defaults.toml", "tests/projects/Alaska/project.toml"):
        read_toml(ROOT / p)
