"""The filaments of an output node's files: only those the map uses, in slots 1, 2, 3, ...; paint, parts and settings all say the same."""
import json
import re
import zipfile

import numpy as np
import pytest

from synthetic import run
from test_graph_tiles import add, tiles_graph
from tiler.core import filaments
from tiler.core.build_tiles import load_mesh, paint_code, paint_tree_code
from tiler.core.config import TEMPLATES, built_in_template
from tiler.core.graph import Graph
from tiler.core.nodes.tiles import graph_config

TILES = next(iter(TEMPLATES))


def settings(path):
    with zipfile.ZipFile(path) as z:
        return json.loads(z.read("Metadata/project_settings.config"))


def leaves(code):
    """The slots of a paint string's leaves, in order: read digit by digit, apart from the code that is tested."""
    out, digits = [], iter(reversed(code))
    for d in digits:
        v = int(d, 16)
        if v & 3 == 0:
            out.append(v >> 2 if v < 12 else int(next(digits), 16) + 3)
    return out


def test_paint_gets_the_new_numbers():
    used = (1, 2, 4, 6, 15, 18)                                        # 15 is C after a C: read from the wrong end it would be a mark
    rng = np.random.default_rng(1)
    codes = ["", *map(paint_code, used)]
    for _ in range(300):
        state, child = [-1], [1]
        for k in range(rng.integers(1, 6)):                              # splits in splits
            state += rng.choice((0, *used), 4).tolist()
            child += [0] * 4
            if k < 4:
                state[-1], child[-1] = -1, len(state)
        if state[-1] == -1:
            state += [1] * 4
            child += [0] * 4
        codes.append(paint_tree_code(state, child, 0))
    new = filaments.recode(np.array(codes, dtype=object), used)
    to = {0: 0, **{s: i for i, s in enumerate(used, 1)}}
    assert len(new) == len(codes) and [leaves(c) for c in new] == [[to[s] for s in leaves(c)] for c in codes]
    assert filaments.recode(codes, (1, 2, 3)) is codes                    # nothing moves


@pytest.mark.parametrize("printer", ["H2D", "P1S"])
def test_settings_without_the_unused(printer):
    tpl = settings(built_in_template(TILES, printer))
    new = filaments.compact(tpl, (1, 2, 3, 4, 6))
    assert new["filament_colour"] == [c for i, c in enumerate(tpl["filament_colour"]) if i != 4] and len(tpl["filament_colour"]) == 6
    for k, v in tpl.items():                                             # as many values per filament as before, whatever the setting
        if k.startswith("filament_") and isinstance(v, list) and k != "filament_dev_value_count":
            assert len(new[k]) * 6 == len(v) * 5, k
    assert len(new["nozzle_temperature"]) * 6 == len(tpl["nozzle_temperature"]) * 5
    assert {k: v for k, v in new.items() if k.startswith(("machine_", "print_", "wall_", "nozzle_d"))} == {
        k: v for k, v in tpl.items() if k.startswith(("machine_", "print_", "wall_", "nozzle_d"))}
    n = len(tpl["nozzle_diameter"])
    old, m = (np.array(x["flush_volumes_matrix"], dtype=int).reshape(n, k, k) for x, k in ((tpl, 6), (new, 5)))
    assert (m == old[:, [0, 1, 2, 3, 5]][:, :, [0, 1, 2, 3, 5]]).all()
    assert new["filament_self_index"] == [str(i) for i in range(1, 6) for _ in range(len(tpl["filament_self_index"]) // 6)]
    assert len(new["different_settings_to_system"]) == 7 and all(x.endswith((":4,4,4,4,4", ":8,8,8,8,8", ":1,1,1,1,1")) for x in new["filament_dev_value_count"])
    assert filaments.compact(tpl, range(1, 7)) is tpl
    odd = tpl | {"support_filament": "6", "wall_filament": "5"}
    assert [filaments.compact(odd, (1, 6))[k] for k in ("support_filament", "wall_filament")] == ["2", "0"]


def test_files_have_only_the_filaments_used(tmp_path):
    """No forest, and nothing that is ice: slots 2 and 5 go, 3, 4 and 6 become 2, 3 and 4. The meshes keep the graph's numbers."""
    g = tiles_graph(tmp_path, layers=("fields", "veg", "water", "ice"), beyond=(), mark_id=True, mark_filament=3)
    g.set("paint", "unmapped_filament", 4)
    g.set("ice", "min_area_mm2", 10_000.0)
    g.save()
    out = run("tiler.core.graph", tmp_path, "--workers", "4")
    assert "only the 4 filaments the map uses: slot 3 -> 2, slot 4 -> 3, slot 6 -> 4" in out, out
    cfg = graph_config(tmp_path, "out")
    assert cfg.FILAMENTS == (1, 3, 4, 6) and not hasattr(graph_config(tmp_path, "build"), "FILAMENTS")
    whole = settings(cfg.BAMBU_TEMPLATE_3MF)["filament_colour"]
    seen = set()
    for i in range(1, 5):
        path = tmp_path / "tiles" / f"tile_0{i}.3mf"
        assert settings(path)["filament_colour"] == [whole[s - 1] for s in cfg.FILAMENTS]              # the same on every tile
        with zipfile.ZipFile(path) as z:
            model, parts = z.read("3D/3dmodel.model").decode(), z.read("Metadata/model_settings.config").decode()
        paint = [c for c in load_mesh(tmp_path / "interim" / "build" / "meshes" / f"tile_0{i}.npz")[3] if c]
        new = re.findall(r'paint_color="([^"]*)"', model)
        to = {0: 0, 1: 1, 3: 2, 4: 3, 6: 4}
        assert [leaves(c) for c in new] == [[to[s] for s in leaves(c)] for c in paint]
        seen |= {s for c in new for s in leaves(c)}
        assert re.search(r'value="marks"/>.*?key="extruder" value="(\d+)"', parts, re.S)[1] == "2"
        assert len(re.search(r'key="filament_maps" value="([^"]*)"', parts)[1].split()) == 4
    assert {1, 2, 3, 4} <= seen <= {0, 1, 2, 3, 4}
    run("tiler.core.graph", tmp_path, "--to", "out", "--tiles", "bowties", "layout")
    keys, sheets = settings(tmp_path / "tiles" / "dovetail_keys.3mf"), settings(tmp_path / "tiles" / "layout.3mf")
    assert keys["filament_colour"] == whole[:1] and len(sheets["filament_colour"]) == 1

    g.connect("ice", "paint", "layers", 0)                                # the order is another, the filaments are not
    g.set("fields", "filament", 5)
    g.save()
    run("tiler.core.graph", tmp_path, "--to", "paint")
    assert graph_config(tmp_path, "out").FILAMENTS == (1, 3, 4, 5)

    (tmp_path / "mine.ini").write_text("nozzle_diameter = 0.4,0.4,0.4\nfilament_colour = #111111;#222222;#333333\n", encoding="utf-8")
    g = Graph.load(tmp_path)
    add(g, "prusa_3mf", "other", {"tiles": "build"}, config="mine.ini", bed_w_mm=250.0, bed_d_mm=210.0)
    assert g.kind("other").colours(g.ctx("other")) == ["#111111", "#808080", "#222222", "#333333", "#808080"]          # tools by the graph's slots, for the preview
