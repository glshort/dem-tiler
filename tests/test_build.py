"""The tiler itself (build_tiles.py) on the synthetic map: painting, optional features, layout, keys, what is up to date, stopped builds.
Its Config comes from the map's project.toml (synthetic.tiler_config), its inputs from a graph (synthetic.prepare); graphs build through
the Build Tiles node (test_graph_tiles.py)."""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile

import geopandas as gpd
import numpy as np
import pytest
import shapely
from shapely.geometry import Point, box

from synthetic import CENTRE, CRS, ROOT, make_project, project, tiler_config
from tiler.core import build_tiles
from tiler.core.build_tiles import build
from tiler.core.common import KEYS, LAYOUT


def contents(folder):
    """{file name: {zip entry: bytes}} of every 3mf in a folder (zip timestamps left out)."""
    out = {}
    for p in sorted(folder.glob("*.3mf")):
        with zipfile.ZipFile(p) as z:
            assert z.testzip() is None
            out[p.name] = {n: z.read(n) for n in z.namelist()}
    return out


def built(cfg, capsys, **kw):
    """build(), and what it said."""
    build(tiler_config(cfg), **kw)
    return capsys.readouterr().out


TILES = [f"tile_{i:02d}.3mf" for i in (1, 2, 3, 4)]


# ---------------------------------------------------------------- painting
def test_cropland_under_vegetation(tmp_path):
    """A third land cover layer, painted under all vegetation and forest; a project without it keeps its signature."""
    cfg = project(tmp_path)
    before = build_tiles.tile_signature(tiler_config(cfg))
    gpd.GeoDataFrame(geometry=[Point(*CENTRE).buffer(9_000)], crs=CRS).to_file(tmp_path / "crops.gpkg")
    c = tiler_config(cfg, CROPS_PATH=str(tmp_path / "crops.gpkg"), CROPS_FILAMENT=5)
    assert 5 in c.PAINT_SLOTS and build_tiles.tile_signature(c) != before

    # order on one flat piece of land: cropland everywhere, all vegetation on the left half, forest on the left quarter
    z = c.SEA_Z + 1.0
    n = 40                                                                # cells of 0.25 mm, like terrain
    xy = np.stack(np.meshgrid(np.linspace(0, 10, n + 1), np.linspace(0, 10, n + 1)), axis=-1).reshape(-1, 2)
    v = np.arange((n + 1) ** 2).reshape(n + 1, n + 1)[:-1, :-1].ravel()
    faces = np.concatenate([np.stack([v, v + 1, v + n + 2], 1), np.stack([v, v + n + 2, v + n + 1], 1)])
    mesh = build_tiles.trimesh.Trimesh(np.column_stack([xy, np.full(len(xy), z)]), faces, process=False)
    cut, codes, _ = build_tiles.paint_tile(c, mesh, {"ALL_VEG": box(-1, -1, 5, 11), "FOREST": box(-1, -1, 2.5, 11), "CROPS": box(-1, -1, 11, 11)})
    seen, whole = {}, {build_tiles.paint_code(s) for s in range(1, 19)}
    for x, code in zip(np.asarray(cut.vertices)[np.asarray(cut.faces)].mean(axis=1)[:, 0], codes):
        if code in whole:                                                 # faces an outline crosses are painted as trees
            seen.setdefault("forest" if x < 2.5 else "veg" if x < 5 else "crops", set()).add(code)
    assert seen == {"forest": {build_tiles.paint_code(c.FOREST_FILAMENT)}, "crops": {build_tiles.paint_code(5)},
                    "veg": {build_tiles.paint_code(c.ALL_VEG_FILAMENT)}}


def test_coast_walls_coloured_down_to_the_sea(tmp_path):
    """A wall that faces the sea takes the colour on top all the way down; a seam wall only WALL_COLOR_DEPTH_MM down, stone below."""
    cfg, _ = make_project(tmp_path)
    c = tiler_config(cfg)
    lo, hi = c.SEA_Z, c.SEA_Z + 5.0                                       # a block of land 10 x 10 mm, 5 mm above the sea
    mesh = build_tiles.trimesh.creation.box(bounds=[[0, 0, lo], [10, 10, hi]])
    cut, codes, _ = build_tiles.paint_tile(c, mesh, {"FOREST": box(-50, -50, 60, 60)}, sea=box(10, -1, 12, 11))   # sea to the east
    tri = np.asarray(cut.vertices)[np.asarray(cut.faces)]
    centres, forest, stone = tri.mean(axis=1), build_tiles.paint_code(c.FOREST_FILAMENT), build_tiles.paint_code(c.LAND_BASE_FILAMENT)
    east, west = [[i for i, (x, _, _) in enumerate(centres) if side(x)] for side in (lambda x: x > 9.999, lambda x: x < 1e-3)]
    assert east and {codes[i] for i in east} == {forest}                  # coast: one colour, top to bottom
    # seam: cut along the line WALL_COLOR_DEPTH_MM under the top, forest above it and stone below, each piece one colour
    line = hi - c.WALL_COLOR_DEPTH_MM
    assert west and {codes[i] for i in west} == {forest, stone}
    area = lambda i: np.linalg.norm(np.cross(tri[i, 1] - tri[i, 0], tri[i, 2] - tri[i, 0])) / 2
    for i in west:
        assert (tri[i, :, 2].min() >= line - 1e-6) if codes[i] == forest else (tri[i, :, 2].max() <= line + 1e-6)
    assert sum(area(i) for i in west if codes[i] == forest) == pytest.approx(10 * c.WALL_COLOR_DEPTH_MM)


def test_tall_walls_are_cut_not_painted_as_deep_trees(tmp_path):
    """A tall, narrow seam wall (Greenland's ice sheet: 0.27 mm wide, several mm high) gets no paint trees: it is cut along the colour line."""
    cfg, _ = make_project(tmp_path)
    c = tiler_config(cfg)
    lo, hi = c.SEA_Z, c.SEA_Z + 8.0
    mesh = build_tiles.trimesh.creation.box(bounds=[[0, 0, lo], [0.27, 10, hi]])
    cut, codes, note = build_tiles.paint_tile(c, mesh, {"FOREST": box(-50, -50, 60, 60)}, sea=box(5, -1, 6, 11))   # no sea at the walls
    whole = {build_tiles.paint_code(s) for s in range(1, 19)} | {""}
    assert set(codes) <= whole, note                                      # no trees anywhere


def test_with_workers(tmp_path, capsys):
    """With colour borders as fine as in a real project; most other tests have coarser ones, to save time."""
    cfg = project(tmp_path, n_workers=2, fine_paint=True)
    out = built(cfg, capsys)
    assert "4 built" in out and "FAILED" not in out and "NOT WATERTIGHT" not in out, out
    tiles = contents(tmp_path / "tiles")
    assert list(tiles) == TILES
    assert all(b"paint_color" in t["3D/3dmodel.model"] for t in tiles.values())


def test_every_optional_feature(tmp_path, capsys):
    """Dovetails, back marks, bullnose, mounting holes, unmapped land, layout templates, prime tower; then resume."""
    cfg = project(tmp_path, variant="full")
    out = built(cfg, capsys)
    assert "4 built" in out and "WARNING" not in out, out
    first = contents(tmp_path / "tiles")
    assert list(first) == ["dovetail_keys.3mf"] + TILES
    assert b'name" value="marks"' in first["tile_01.3mf"]["Metadata/model_settings.config"]
    assert "4 already built" in built(cfg, capsys)                    # with the keys: the layers are loaded
    assert contents(tmp_path / "tiles") == first


def test_fine_colour_borders(tmp_path, capsys):
    """A tile with every feature, as fine as in a real project: more paint than with coarse borders, on the same mesh."""
    models = []
    for fine in (False, True):
        cfg = project(tmp_path / str(fine), variant="full", fine_paint=fine)
        out = built(cfg, capsys, tiles=["4"])
        assert "1 built" in out and "FAILED" not in out and "WARNING" not in out, out
        models.append(contents(tmp_path / str(fine) / "tiles")["tile_04.3mf"]["3D/3dmodel.model"])
    coarse, fine = ([sum(map(len, re.findall(rb'paint_color="(\w+)"', m))), re.findall(rb"<vertex [^>]*>", m)] for m in models)
    assert fine[0] > 2 * coarse[0] > 0 and fine[1] == coarse[1]


# ---------------------------------------------------------------- layout and keys
def test_layout(tmp_path, capsys):
    """Built on its own, without what only the tiles need; out of date by itself; in the way of nothing."""
    cfg = project(tmp_path, variant="full")
    (tmp_path / "forest.gpkg").unlink()
    path = tmp_path / "tiles" / "layout.3mf"

    def state(**instead):
        layout = build_tiles.tile_status(tiler_config(cfg, **instead))[0][-1]
        return layout.tag, layout.label, layout.state
    assert state() == (LAYOUT, "Layout", "new")
    out = built(cfg, capsys, tiles=[LAYOUT])
    assert "WARNING" not in out and "FAILED" not in out and os.listdir(tmp_path / "tiles") == ["layout.3mf"], out
    model = contents(tmp_path / "tiles")["layout.3mf"]["Metadata/model_settings.config"].decode()
    assert all(f"tile_0{i}_template" in model for i in (1, 2, 3, 4)) and "template_key" in model
    assert state()[2] == "current"
    stamp = path.stat().st_mtime_ns
    assert "Layout: up to date" in built(cfg, capsys, tiles=[LAYOUT]) and path.stat().st_mtime_ns == stamp

    assert state(TEMPLATES_HEIGHT_MM=3.0)[2] == "outdated"
    old = path.read_bytes()
    build(tiler_config(cfg, TEMPLATES_HEIGHT_MM=3.0), tiles=[LAYOUT])
    assert state(TEMPLATES_HEIGHT_MM=3.0)[2] == "current" and path.read_bytes() != old
    assert state(OVERHANG_PATH=None)[2] == "off"
    with pytest.raises(SystemExit, match="Layout Border"):
        build(tiler_config(cfg, OVERHANG_PATH=None), tiles=[LAYOUT])


def test_numbers_of_the_layout_are_stencils():
    """Nothing in them comes loose when they are cut through, at any size; the letters keep their shape otherwise."""
    for text, height in (("0123456789", 12), ("ABDOPQR", 12), ("468", 4)):
        plain = build_tiles.id_text_mm(text, height, mirror=False)
        assert any(p.interiors for p in shapely.get_parts(plain))
        cut = build_tiles.stencil(plain, max(0.1 * height, 1.0))
        assert not any(p.interiors for p in shapely.get_parts(cut)) and cut.bounds == pytest.approx(plain.bounds, abs=0.3)
        assert 0.7 * plain.area < cut.area < plain.area and cut.difference(plain).area < 1e-3
        sheet = plain.envelope.buffer(5).difference(cut)
        assert sheet.geom_type == "Polygon" and sheet.buffer(-0.3).geom_type == "Polygon"          # in one piece, and not by a thread
    assert build_tiles.stencil(one := build_tiles.id_text_mm("17", 12, mirror=False), 1.0).equals(one)


def test_keys_of_the_connectors(tmp_path, capsys):
    """Built on their own or with all tiles, with a state of their own; not with some tiles unless asked for."""
    cfg = project(tmp_path, variant="full")

    def state(**instead):
        return {t.tag: (t.label, t.state) for t in build_tiles.tile_status(tiler_config(cfg, **instead))[0]}.get(KEYS)
    assert state() == ("Bowties", "new")
    path = tmp_path / "tiles" / "dovetail_keys.3mf"
    assert "6 keys on 1 plate" in built(cfg, capsys, tiles=[KEYS]) and os.listdir(tmp_path / "tiles") == [path.name] and state()[1] == "current"
    stamp = path.stat().st_mtime_ns
    assert "Bow-tie keys: up to date" in built(cfg, capsys, tiles=[KEYS, LAYOUT]) and path.stat().st_mtime_ns == stamp
    assert sorted(os.listdir(tmp_path / "tiles")) == [path.name, "layout.3mf"]
    assert state(DOVETAIL_HEIGHT_MM=6.0)[1] == "outdated"
    build(tiler_config(cfg, DOVETAIL_HEIGHT_MM=6.0), tiles=["1"])
    assert state(DOVETAIL_HEIGHT_MM=6.0)[1] == "outdated" and path.stat().st_mtime_ns == stamp
    (tmp_path / "interim" / "bowties.gpkg").unlink()
    assert state()[1] == "unavailable"
    assert state(BOWTIES_PATH=None) is None
    with pytest.raises(SystemExit, match="no connectors"):
        build(tiler_config(cfg, BOWTIES_PATH=None), tiles=[KEYS])


def test_holes_at_the_edge_of_the_layout(tmp_path, capsys):
    """A warning for those too close to it and for those outside, only if there are holes."""
    cfg = project(tmp_path, overrides={"paths": {"OVERHANG_PATH": "inner.gpkg"}})
    border = gpd.read_file(tmp_path / "outer_border.gpkg")
    mm = 500                                                          # metres per mm at 1 : 500,000
    inner = border.buffer(-5 * mm)
    inner.to_file(tmp_path / "inner.gpkg")
    c = tiler_config(cfg)
    assert c.MM_TO_M == mm
    assert "mounting hole" not in built(cfg, capsys, tiles=[LAYOUT])
    x, _, _, _ = inner.total_bounds
    y = inner.union_all().centroid.y + 8 * mm
    places = gpd.GeoSeries([Point(x + d * mm, y + k * 2 * mm) for k, d in enumerate((20, 6, 4, -1))], crs=border.crs)
    r = c.TEMPLATES_MOUNT_HOLE_DIAMETER_MM / 2
    places.to_file(tmp_path / "holes.gpkg")
    edge = [inner.union_all().boundary.distance(p) / mm - r if inner.union_all().contains(p) else -9 for p in places]
    build(tiler_config(cfg, MOUNT_POINTS_PATH=str(tmp_path / "holes.gpkg")), tiles=[LAYOUT])
    out = capsys.readouterr().out
    for n, what in ((sum(0 < e < 3 for e in edge), "less than 3 mm from the edge of the layout"), (sum(e <= 0 for e in edge), "cut off by the edge")):
        assert n == 1 and f"1 mounting hole {what}" in out, (edge, out)


def test_tiles_and_layout_in_one_run(tmp_path, capsys):
    """Each out of date on its own; an old layout doesn't stop a run for the tiles."""
    cfg = project(tmp_path)
    out = built(cfg, capsys, tiles=["1", LAYOUT])
    assert "1 built" in out and "Building the layout" in out and "FAILED" not in out, out
    assert sorted(os.listdir(tmp_path / "tiles")) == ["layout.3mf", "tile_01.3mf"]
    assert tile_states(cfg, TEMPLATES_HEIGHT_MM=3.0) == ["current", "new", "new", "new"]
    build(tiler_config(cfg, TEMPLATES_HEIGHT_MM=3.0))
    assert tile_states(cfg, TEMPLATES_HEIGHT_MM=3.0) == ["current"] * 4


# ---------------------------------------------------------------- what is up to date
def test_moved_project_and_rebuild(tmp_path, capsys):
    """A copied project (folder names outside the system's usual alphabet, new file times) keeps its tiles; changed settings or inputs
    never delete tiles unless asked to."""
    build(tiler_config(project(tmp_path / "here")))
    first = contents(tmp_path / "here" / "tiles")
    moved = tmp_path / "déjà 地図"
    shutil.copytree(tmp_path / "here", moved)
    for f in moved.rglob("*"):
        if f.suffix in (".gpkg", ".tif"):
            os.utime(f, (1, 1))
    cfg = moved / "project.toml"
    assert "All 4 tiles up to date" in built(cfg, capsys)
    assert contents(moved / "tiles") == first

    forest = gpd.read_file(moved / "forest.gpkg")
    for change in ("input", "setting"):
        if change == "input":
            forest.assign(geometry=forest.buffer(-500)).to_file(moved / "forest.gpkg", driver="GPKG")
            c = tiler_config(cfg)
        else:
            forest.to_file(moved / "forest.gpkg", driver="GPKG")          # back to the old shape: the same input again
            build(tiler_config(cfg))
            c = tiler_config(cfg, PRINT_SIZE_MM=60.0)
        with pytest.raises(SystemExit, match="--rebuild"):
            build(c)
        assert contents(moved / "tiles") == first
    build(c, rebuild=True)
    assert "4 built" in capsys.readouterr().out and contents(moved / "tiles") != first


def test_projects_do_not_affect_each_other(tmp_path):
    """Build A, then B (other scale and settings), then A again from scratch, in ONE process: both A builds must be identical."""
    a = project(tmp_path / "a")
    b = project(tmp_path / "b", overrides={"print": {"PRINT_SIZE_MM": 60.0}, "terrain": {"BASE_MM": 6.0}, "marks": {"MARK_ID_ENABLED": True, "MARK_ARROW_ENABLED": True}})
    cfg_a, cfg_b = tiler_config(a), tiler_config(b)
    assert (cfg_a.SCALE, cfg_b.SCALE) == pytest.approx((500_000, 666_667), rel=1e-5)
    build(cfg_a)
    first = contents(tmp_path / "a" / "tiles")
    build(cfg_b)
    for t in (tmp_path / "a" / "tiles").glob("*.3mf"):
        t.unlink()
    build(cfg_a)
    assert contents(tmp_path / "a" / "tiles") == first
    assert contents(tmp_path / "b" / "tiles") != first


PRUSA_BED = {"SLICER": "prusa", "BED_W_MM": 250.0, "BED_D_MM": 210.0, "DUAL_W_MM": 250.0, "DUAL_D_MM": 210.0, "DUAL_X_MM": ""}


def test_tiles_for_prusaslicer(tmp_path):
    """PrusaSlicer's way: one mesh per object with its parts as triangle ranges, its paint attribute, its layer-height file, settings on the object,
    no printer settings. Switching to Bambu Studio only re-fits the tiles, with the same shape and paint."""
    cfg = project(tmp_path, overrides={"plate_fitting": PRUSA_BED, "marks": {"MARK_ID_ENABLED": True, "MARK_ARROW_ENABLED": True}})
    assert tiler_config(cfg).BAMBU_TEMPLATE_3MF is None
    build(tiler_config(cfg))
    tile = tmp_path / "tiles" / "tile_02.3mf"
    with zipfile.ZipFile(tile) as z:
        names, model = z.namelist(), z.read("3D/3dmodel.model").decode()
        settings = z.read("Metadata/Slic3r_PE_model.config").decode()
        assert z.read("Metadata/Slic3r_PE_layer_heights_profile.txt").startswith(b"object_id=1|")
        assert b'bed_idx="0"' in z.read("Metadata/Prusa_Slicer_wipe_tower_information.xml")
    assert not {"Metadata/project_settings.config", "Metadata/model_settings.config"} & set(names)
    assert "slic3rpe:mmu_segmentation=" in model and "paint_color" not in model and model.count("<object ") == 1
    assert 'key="perimeter_generator" value="arachne"' in settings and 'value="ParameterModifier"' in settings
    assert 'key="top_fill_pattern" value="concentric"' in settings and 'key="external_perimeters_first" value="1"' in settings
    V, F, inlay, paint = build_tiles.read_tile_3mf(tile)
    assert isinstance(inlay, tuple) and paint is not None and len(paint) == len(F) and F.max() == len(V) - 1
    assert inlay[1].min() == 0 and inlay[1].max() == len(inlay[0]) - 1
    build(tiler_config(cfg), tiles=[LAYOUT])                          # several plates: a folder with a project per plate, each on the first bed
    sheets = sorted(p.name for p in (tmp_path / "tiles" / "layout").iterdir())
    assert sheets == [f"tile_0{i}_template.3mf" for i in range(1, 5)] and not (tmp_path / "tiles" / "layout.3mf").exists()
    assert all(zipfile.ZipFile(tmp_path / "tiles" / "layout" / s).read("3D/3dmodel.model").count(b"<item ") == 1 for s in sheets)
    states, _ = build_tiles.tile_status(tiler_config(cfg))
    assert states[-1].tag == LAYOUT and states[-1].state == "current"
    build(tiler_config(cfg), tiles=[LAYOUT], rebuild=True)            # replaced as a whole
    assert sorted(p.name for p in (tmp_path / "tiles" / "layout").iterdir()) == sheets
    with pytest.raises(SystemExit, match="SLICER must be one of"):
        tiler_config(cfg, SLICER="cura")

    text = cfg.read_text(encoding="utf-8")
    cfg.write_text(text.replace('SLICER = "prusa"', 'SLICER = "bambu"'), encoding="utf-8")
    assert tile_states(cfg) == ["refit"] * 4
    build(tiler_config(cfg))
    V2, F2, inlay2, paint2 = build_tiles.read_tile_3mf(tile)
    assert np.allclose(V, V2, atol=1e-5) and (F == F2).all() and list(paint) == list(paint2)
    assert np.allclose(inlay[0], inlay2[0], atol=1e-5) and (inlay[1] == inlay2[1]).all()
    assert "paint_color=" in zipfile.ZipFile(tile).read("3D/3dmodel.model").decode()


def tile_states(cfg, **instead):
    tiles, problem = build_tiles.tile_status(tiler_config(cfg, **instead))
    assert not problem
    assert tiles.pop().tag == LAYOUT
    return [t.state for t in tiles]


def test_only_some_tiles(tmp_path, capsys):
    """Tiles built one by one are those of a whole run; after a change the others stay, and every tile knows whether it is up to date."""
    cfg = project(tmp_path / "a")
    whole = project(tmp_path / "b")
    build(tiler_config(whole))
    want = contents(tmp_path / "b" / "tiles")
    tiles = tmp_path / "a" / "tiles"
    assert tile_states(cfg) == ["new"] * 4 and not tiles.exists() and not list((tmp_path / "a").glob("*.json"))
    with pytest.raises(SystemExit, match="no tile '7'.*1, 2, 3, 4"):
        build(tiler_config(cfg), tiles=["7"])
    capsys.readouterr()
    assert "Building 2 tiles" in built(cfg, capsys, tiles=["1", "tile_03"])
    assert tile_states(cfg) == ["current", "new", "current", "new"]

    assert tile_states(cfg, VERT_EXAG=3.0) == ["outdated", "new", "outdated", "new"]
    with pytest.raises(SystemExit, match="2 of the 2 tiles"):
        build(tiler_config(cfg, VERT_EXAG=3.0))
    build(tiler_config(cfg, VERT_EXAG=3.0), tiles=["1", "2"])
    assert tile_states(cfg, VERT_EXAG=3.0) == ["current", "current", "outdated", "new"]
    now = contents(tiles)
    assert now["tile_03.3mf"] == want["tile_03.3mf"] and now["tile_01.3mf"] != want["tile_01.3mf"]

    assert tile_states(cfg) == ["outdated", "outdated", "current", "new"]          # back again: only what is out of date now
    stamp = (tiles / "tile_03.3mf").stat().st_mtime_ns
    assert "Building 2 tiles (1 already built)" in built(cfg, capsys, tiles=["1", "2", "3"])
    assert (tiles / "tile_03.3mf").stat().st_mtime_ns == stamp
    build(tiler_config(cfg))
    assert contents(tiles) == want and tile_states(cfg) == ["current"] * 4
    build(tiler_config(cfg), tiles=["3"], rebuild=True)               # up to date, but asked for
    assert (tiles / "tile_03.3mf").stat().st_mtime_ns != stamp and contents(tiles) == want

    assert tile_states(cfg, PLATE_MARGIN_MM=6.0) == ["refit"] * 4       # nothing is built again, only these are put on their plates
    capsys.readouterr()
    build(tiler_config(cfg, PLATE_MARGIN_MM=6.0), tiles=["4"])
    assert "Re-fitting 1 existing" in capsys.readouterr().out and tile_states(cfg, PLATE_MARGIN_MM=6.0) == ["refit"] * 3 + ["current"]
    (tmp_path / "a" / "forest.gpkg").unlink()
    states, problem = build_tiles.tile_status(tiler_config(cfg))
    assert "FOREST_PATH not found" in problem and {t.state for t in states if t.tag != LAYOUT} == {"unknown"}


def test_build_stopped_at_a_bad_moment(tmp_path):
    """Between putting a tile in place and writing that down: the file counts as what it is."""
    cfg = tiler_config(make_project(tmp_path)[0])
    (tmp_path / "tiles").mkdir()
    for tag in ("tile_01", "tile_02"):
        (tmp_path / "tiles" / f"{tag}.3mf").write_bytes(b"old")
    record = build_tiles.TileRecord(cfg)
    assert record.there(["tile_01"]) == ["tile_01.3mf"]
    record.done("tile_01", "a", "a")
    record.done("tile_02", "a", "a")
    record.starts(["tile_01", "tile_02", "tile_03"], "b", "b")
    (tmp_path / "tiles" / "tile_01.3mf").write_bytes(b"new one")
    again = build_tiles.TileRecord(cfg)
    assert [again.of(f"tile_0{i}").get("sig") for i in (1, 2, 3)] == ["b", "a", None]


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows keeps open files from being replaced")
def test_tile_open_in_another_program(tmp_path):
    cfg = project(tmp_path)
    build(tiler_config(cfg), tiles=["1"])
    with open(tmp_path / "tiles" / "tile_01.3mf", "rb"), pytest.raises(SystemExit, match="tile_01.3mf can't be replaced"):
        build(tiler_config(cfg), tiles=["1"], rebuild=True)
    assert tile_states(cfg)[0] == "current"


def alive(pid):
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True
    import ctypes
    handle = ctypes.windll.kernel32.OpenProcess(0x100000, False, pid)          # may wait for it
    running = bool(handle) and ctypes.windll.kernel32.WaitForSingleObject(handle, 0) == 0x102
    if handle:
        ctypes.windll.kernel32.CloseHandle(handle)
    return running


def test_workers_end_with_the_main_process(tmp_path):
    """Stopped in any way, even killed: the workers don't go on by themselves."""
    cfg = project(tmp_path, n_workers=2, variant="full")                # its tile 2 takes a while
    code = ("import sys; sys.path.insert(0, 'tests')\nfrom synthetic import tiler_config\nfrom tiler.core import build_tiles\n"
            f"build_tiles.speak(events=True)\nbuild_tiles.build(tiler_config({str(cfg)!r}), tiles=['2', '4'])")
    p = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True, encoding="utf-8")
    pids, at_work = [], set()
    for line in p.stdout:
        if line.startswith("\x1e"):
            event = json.loads(line[1:])
            if event["event"] == "worker":
                pids.append(event["pid"])
            elif event["event"] == "tile":
                at_work.add(event["tag"])
            if len(pids) == 2 and len(at_work) == 2:
                break
    assert len(pids) == 2 and all(map(alive, pids))
    p.kill()
    p.wait()
    p.stdout.close()
    end = time.time() + 60
    while any(map(alive, pids)):
        assert time.time() < end
        time.sleep(0.2)
    assert not list((tmp_path / "tiles").glob("tile_02.3mf"))
