"""Base thickness (Print Settings), and the depths of connectors and holes, set in the nodes that make them."""
import numpy as np
import pytest

from synthetic import run
from test_graph_layers import add
from test_graph_tiles import tiles_graph
from tiler.core import build_tiles, tile_preview
from tiler.core.graph import Graph
from tiler.core.nodes.grid import connector_depth
from tiler.core.nodes.tiles import graph_config
from tiler.core.runner import status


def states(g):
    return {s["node"]: s["state"] for s in status(g)}


def mesh(cfg, tag="tile_03"):
    V, F, _, paint = build_tiles.load_mesh(build_tiles.output_path(cfg, tag))
    return V, F, paint


def closed(F):
    """Every edge has a face on both sides."""
    e = np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    return (np.unique(e, axis=0, return_counts=True)[1] % 2 == 0).all()


@pytest.mark.parametrize("base, deep", [(10, 7.4), (4, 3.0), (2, 1.4), (1, 0.8), (6, 4.4)])
def test_automatic_depth(base, deep):
    assert connector_depth(0, base) == deep and connector_depth(1.5, base) == 1.5


def test_depths_of_an_older_graph_move_to_their_nodes(tmp_path):
    g = tiles_graph(tmp_path, output=None)
    text = g.text.replace('vert_exag = 2.0', 'vert_exag = 2.0\nconnector_depth_mm = 6.0\nconnector_gap_mm = 0.4\nhole_depth_mm = 5.0')
    assert "connector_depth_mm" in text
    old = Graph(tmp_path, text)
    assert old.problems("build") == [] and "connector_depth_mm" not in old.text
    assert (old.settings("keys")["depth_mm"], old.settings("keys")["height_clearance_mm"], old.settings("holes")["hole_depth_mm"]) == (6.0, 0.4, 5.0)
    assert Graph(tmp_path, old.text).text == old.text
    alone = Graph(tmp_path, text.replace(', connectors = "keys", holes', ', holes').replace("hole_depth_mm = 5.0", ""))         # holes as deep as connectors that aren't there
    assert "connectors" not in alone.links("build") and alone.settings("holes")["hole_depth_mm"] == 6.0 and "depth_mm" not in alone.raw("keys")
    add(g, "file", "mine", {}, kind="connectors", path="x.gpkg")
    g.connect("mine", "build", "connectors")
    mine = Graph(tmp_path, g.text.replace('vert_exag = 2.0', 'vert_exag = 2.0\nconnector_depth_mm = 6.0'))
    assert mine.settings("mine")["depth_mm"] == 6.0 and mine.settings("keys")["depth_mm"] == 0


def test_a_depth_leaves_the_placement_alone(tmp_path):
    g = tiles_graph(tmp_path, output=None)
    run("tiler.core.graph", tmp_path, "--to", "build", "--tiles", "3")
    before = graph_config(tmp_path, "build")
    assert (before.DOVETAIL_HEIGHT_MM, before.MOUNT_HOLE_DEPTH_MM, before.BASE_MM) == (7.4, 7.4, 10)
    g.set("keys", "depth_mm", 6.0)
    g.set("holes", "hole_depth_mm", 5.0)
    g.save()
    look = states(g)
    assert look["keys"] == look["holes"] == "current" and look["build"] == "outdated"
    after = graph_config(tmp_path, "build")
    assert (after.DOVETAIL_HEIGHT_MM, after.MOUNT_HOLE_DEPTH_MM) == (6.0, 5.0)
    assert build_tiles.tile_signature(before) != build_tiles.tile_signature(after)

    g.set("print", "base_mm", 4.0)
    assert "below the base's 4 mm" in g.problems("keys")[0] and "below the base's 4 mm" in g.problems("holes")[0]
    g.set("keys", "depth_mm", 0.0)
    g.set("holes", "hole_depth_mm", 0.0)
    g.set("print", "rounded_edge", True)
    g.save()
    assert "problem" not in states(g).values() and g.problems("keys") == []
    out = run("tiler.core.graph", tmp_path, "--to", "build", "--tiles", "3")
    assert "1 built" in out and "NOT WATERTIGHT" not in out, out
    cfg = graph_config(tmp_path, "build")
    assert (cfg.BASE_MM, cfg.SEA_Z, cfg.DOVETAIL_HEIGHT_MM, cfg.MOUNT_HOLE_DEPTH_MM) == (4, 4, 3.0, 3.0)
    V, F, paint = mesh(cfg)
    assert closed(F) and V[:, 2].min() == 0
    top = V[F][np.cross(V[F][:, 1] - V[F][:, 0], V[F][:, 2] - V[F][:, 0])[:, 2] > 0.02]
    assert np.isclose(top[:, :, 2], 4.0, atol=1e-3).all(axis=1).any() and np.isclose(V[:, 2], 3.0, atol=1e-3).any()           # the sea; ends of pockets and holes
    layers = build_tiles.layer_profile_pairs(cfg, float(V[:, 2].max()))
    assert (4.0, 0.2) in {(round(z, 6), round(h, 6)) for z, h in layers} and (4.0, 0.08) in {(round(z, 6), round(h, 6)) for z, h in layers}
    tile = tile_preview.read_tile(cfg, "3")
    assert tile.base_mm == 4 and V[:, 2].max() - cfg.SEA_Z == pytest.approx(tile.highest_mm(cfg.VERT_EXAG), abs=0.05)


def test_mesh_files(tmp_path):
    """Written and read back; also as they were before the paint's strings were stored end to end."""
    V, F = np.eye(3, dtype=np.float32), np.array([[0, 1, 2]] * 5)
    paint, inlay = ["", "8", "4" * 5000, "8", "1C"], (V + 1, F[:1])
    build_tiles.save_mesh(tmp_path / "new.npz", V, F, inlay, paint)
    table = sorted(set(paint))
    np.savez_compressed(tmp_path / "old.npz", V=V, F=F, inlay_V=inlay[0], inlay_F=inlay[1], paint=[table.index(t) for t in paint], paint_table=np.array(table))
    for name in ("new", "old"):
        v, f, (iv, if_), found = build_tiles.load_mesh(tmp_path / f"{name}.npz")
        assert found == paint and all(np.array_equal(a, b) for a, b in ((v, V), (f, F), (iv, inlay[0]), (if_, inlay[1])))
    build_tiles.save_mesh(tmp_path / "plain.npz", V, F)
    assert build_tiles.load_mesh(tmp_path / "plain.npz")[2:] == (None, None)
