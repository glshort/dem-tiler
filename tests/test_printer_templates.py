"""The slicer templates that come with the tiler: one for tiles and one for the layout, for every printer in the app."""
import json
import zipfile
from types import SimpleNamespace

import numpy as np
import pytest
import shapely

from synthetic import make_project, tiler_config
from tiler.core.config import PRINTER_TEMPLATES, TEMPLATES, built_in_template
from tiler.core.layout import (clear_shift, exclude_tag, find_prime_tower_spot, template_bed_size, template_exclude, tile_problem,
                               tower_box)
from tiler.core.config import template_printer
from tiler.core.printers import PRINTERS

TILES, LAYOUT = TEMPLATES


def settings(path):
    with zipfile.ZipFile(path) as z:
        return json.loads(z.read("Metadata/project_settings.config"))


@pytest.mark.parametrize("printer", PRINTERS, ids=lambda p: p.name)
@pytest.mark.parametrize("key", TEMPLATES)
def test_every_printer_has_templates(printer, key):
    path = built_in_template(key, printer.name)
    ours, master = settings(path), settings(TEMPLATES[key])
    assert template_printer(path) == printer.name and template_bed_size(ours, 0, 0) == (printer.bed_w, printer.bed_d)
    by_hand = master["different_settings_to_system"][0]
    assert by_hand and ours["different_settings_to_system"][0] == by_hand                          # Studio shows them as changed, too
    assert all(ours[k] == master[k] for k in by_hand.split(";")) and ours["filament_colour"] == master["filament_colour"]
    assert max(map(float, ours["min_layer_height"])) <= 0.08 and min(map(float, ours["max_layer_height"])) >= 0.2          # the variable layer height needs them
    assert len(ours["filament_settings_id"]) == len(master["filament_settings_id"])
    with zipfile.ZipFile(path) as z:
        assert b'<metadata name="DesignerUserId"></metadata>' in z.read("3D/3dmodel.model")       # nobody's account number: the repository is public


def test_what_was_set_by_hand():
    ours = settings(built_in_template(TILES, "P1S"))
    assert [ours[k] for k in ("enable_support", "support_on_build_plate_only", "wall_generator", "sparse_infill_pattern", "prime_volume_mode", "flush_into_infill")] == [
        "1", "1", "arachne", "gyroid", "Saving", "0"]             # no purging into the infill: it printed badly


def test_no_files_left_over():
    assert {f.stem.removesuffix(" layout") for f in PRINTER_TEMPLATES.iterdir()} == {p.name for p in PRINTERS} - {"H2D"}


def test_target_printer_decides(tmp_path):
    def load(printer):
        path, _ = make_project(tmp_path, overrides={"plate_fitting": {"TARGET_PRINTER": printer, "BAMBU_TEMPLATE_3MF": ""},
                                                    "mounting_templates": {"TEMPLATES_BAMBU_TEMPLATE_3MF": ""}})
        return tiler_config(path)
    cfg = load("X1 Carbon")
    assert [template_printer(p) for p in (cfg.BAMBU_TEMPLATE_3MF, cfg.TEMPLATES_BAMBU_TEMPLATE_3MF)] == ["X1 Carbon"] * 2
    assert load("").BAMBU_TEMPLATE_3MF == str(TEMPLATES[TILES])                                    # the H2D, like before there were others
    with pytest.raises(SystemExit, match="no slicer template for TARGET_PRINTER 'Mk4'.*P1S"):
        load("Mk4")


def test_room_for_a_ribbed_tower():
    """Studio makes these as big as the filaments need, whatever width is set: 35 mm was too little on every printer but the H2D."""
    one_nozzle = settings(built_in_template(TILES, "P1S"))
    cfg = SimpleNamespace(PRIME_TOWER_AUTOPLACE=True, PRIME_TOWER_DEPTH_MM=45.0)
    assert tower_box(cfg, settings(TEMPLATES[TILES])) == (60.0, 60.0, 3.0)
    assert tower_box(cfg, one_nozzle) == (60.0, 60.0, 3.0)
    assert tower_box(cfg, one_nozzle | {"prime_volume_mode": "Default"}) == (73.5, 73.5, 3.0)
    assert tower_box(cfg, {"prime_tower_width": "35"}) == (35.0, 45.0, 3.0)                        # plain walls: as set


def _square(w, d):
    return np.array([(0.0, 0.0), (w, 0.0), (w, d), (0.0, d)])


def test_corner_the_printer_keeps():
    """X1 and P1 keep 18 x 28 mm at the front left for themselves: nothing goes there, not even the prime tower."""
    no_go = template_exclude(settings(built_in_template(TILES, "P1S")))
    assert no_go.bounds == (0.0, 0.0, 18.0, 28.0) and template_exclude(settings(TEMPLATES[TILES])).is_empty      # the H2D keeps none
    assert exclude_tag(settings(TEMPLATES[TILES])) == ()                                                         # its signatures stay as they were
    cfg = SimpleNamespace(DUAL_W_MM=256.0, DUAL_D_MM=256.0, DUAL_X_MM=None, ROTATE_FOR_BALANCE=False, ROTATE_MIN_GAIN_MM=1.0, TILE_SHIFT_STEP_MM=2.0,
                          TILE_SHIFT_FOR_TOWER=True, PLATE_MARGIN_MM=5.0, PRIME_TOWER_GAP_MM=5.0, PRIME_TOWER_CORNER="front_left")
    assert tile_problem(cfg, _square(230, 200), 256, 256, None) == ""
    assert tile_problem(cfg, _square(230, 200), 256, 256, None, no_go) == ""                                   # slid a little
    assert "keeps for itself" in tile_problem(cfg, _square(250, 250), 256, 256, None, no_go)
    tile = shapely.box(78, 78, 178, 178)
    x, y, dx, dy, clear = find_prime_tower_spot(cfg, [tile], 256, 256, 60, 60, 8, movable={0}, no_go=no_go)
    assert clear and (dx, dy) == (0, 0) and not shapely.box(x, y, x + 60, y + 60).intersects(no_go)
    assert (x, y) != (5.0, 5.0)                                                                                 # where it would go without
    assert clear_shift([shapely.box(10, 10, 100, 100)], no_go, (0, 0, 256, 256), 2.0) == (10.0, 0.0)          # the least that clears it, 1 mm away
    assert clear_shift([shapely.box(0, 0, 256, 256)], no_go, (0, 0, 256, 256), 2.0) is None


def test_tile_written_off_the_corner(tmp_path):
    """The 3MF itself: a tile that, centred on a P1S plate, would lie on the corner the printer keeps is slid off it."""
    from tiler.core.build_tiles import write_tile_project
    path, _ = make_project(tmp_path, overrides={"plate_fitting": {"TARGET_PRINTER": "P1S", "BAMBU_TEMPLATE_3MF": "", "DUAL_W_MM": 256.0, "DUAL_D_MM": 256.0,
                                                                  "ROTATE_FOR_BALANCE": False}})
    cfg = tiler_config(path)
    V = np.array([(x, y, z) for z in (0.0, 2.0) for x, y in _square(230, 210)])
    F = np.array([(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)])
    out = tmp_path / "t.3mf"
    write_tile_project(cfg, str(out), "t", V, F)
    with zipfile.ZipFile(out) as z:
        model, done = z.read("3D/3dmodel.model").decode(), json.loads(z.read("Metadata/project_settings.config"))
    import re
    x, y = (float(v) for v in re.search(r'<item objectid="\d+" printable="1" transform="(?:\S+ ){9}(\S+) (\S+)', model).groups())
    no_go = template_exclude(done)
    tile = shapely.box(x, y, x + 230, y + 210)
    assert (x, y) != (13.0, 23.0)                                          # where it would be, centred: on the corner
    assert tile.distance(no_go) >= 1.0 and shapely.box(0, 0, 256, 256).contains(tile)