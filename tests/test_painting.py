"""Painting is done in batches, so that a tile with a lot of colour borders doesn't run out of memory: they must not show in the result."""
from types import SimpleNamespace

import numpy as np
from shapely.geometry import Point, box

from tiler.core import build_tiles


def paint(monkeypatch, faces, nodes):
    """A 10 x 10 mm square: two big triangles and many small ones, with a round layer, and one over it that only the big ones may take."""
    monkeypatch.setattr(build_tiles, "PAINT_FACES", faces)
    monkeypatch.setattr(build_tiles, "PAINT_NODES", nodes)
    seen = []
    plain = np.einsum

    def einsum(how, weights, corners):
        seen.append(len(weights))
        return plain(how, weights, corners)
    monkeypatch.setattr(build_tiles.np, "einsum", einsum)
    x, y = (v.ravel() for v in np.meshgrid(np.linspace(10, 20, 21), np.linspace(0, 10, 21)))
    P = np.vstack([[[0, 0, 0], [10, 0, 0], [10, 10, 1], [0, 10, 0]], np.column_stack([x, y, x / 10])]).astype(float)
    a = (np.arange(20)[:, None] * 21 + np.arange(20)).ravel() + 4
    F = np.vstack([[[0, 1, 2], [0, 2, 3]], np.column_stack([a, a + 1, a + 22]), np.column_stack([a, a + 22, a + 21])])
    big = np.arange(len(F)) < 2
    cfg = SimpleNamespace(PAINT_LEAF_MM=0.1, PAINT_MAX_DEPTH=8)
    out = build_tiles.paint_trees(cfg, P, F, [(Point(10, 5).buffer(4), 2, np.ones(len(F), dtype=bool)), (box(2, 2, 12, 4), 5, big)],
                                  base=np.where(big, 4, 0))
    monkeypatch.undo()
    return out, max(seen)


def test_batches_do_not_change_the_painting(monkeypatch):
    (codes, trees, leaves), most = paint(monkeypatch, 10 ** 6, 10 ** 6)
    assert most > 1000 and trees > 10 and leaves > 5000                # enough for batches to matter
    assert "" in codes and len(set(codes)) > 10
    for faces, nodes in ((10 ** 6, 100), (7, 10 ** 6), (7, 13)):
        (codes2, trees2, leaves2), most2 = paint(monkeypatch, faces, nodes)
        assert list(codes2) == list(codes) and (trees2, leaves2) == (trees, leaves)
        assert most2 <= nodes
