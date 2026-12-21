"""Land cover far finer than the cell (WorldCover's 10 m cells in degrees, near the pole) is sampled, not read whole: the shares stay the same."""
import numpy as np
import rasterio
from rasterio.transform import from_origin

from tiler.core import prep_inputs, prep_tools
from tiler.core.dem_sources import Layer

UTM = "EPSG:32631"


def test_fine_cover_is_sampled_with_the_same_shares(tmp_path, monkeypatch):
    rng = np.random.default_rng(1)
    res_deg, n = 0.0001, 2000                     # 11 m north-south, 5.6 m east-west at 60 N
    blocks = rng.random((n // 50, n // 50)) < 0.4                                  # patches of 50 cells: some forest, some not
    a = np.where(np.kron(blocks, np.ones((50, 50), bool)), 10, 30).astype("uint8")
    a[rng.random(a.shape) < 0.1] = 20                                              # and specks of another class
    src = tmp_path / "cover.tif"
    with rasterio.open(src, "w", driver="GTiff", dtype="uint8", count=1, width=n, height=n, crs="EPSG:4326",
                       transform=from_origin(3.0, 60.2, res_deg, res_deg), nodata=0) as dst:
        dst.write(a, 1)
    res = 400.0                                   # 11 m x 2 x SAMPLES < 400: sampled
    transform = from_origin(500_000 + 1_000, 6_670_000 - 1_000, res, res)          # inside the raster, in UTM 31
    W = H = 20
    C = {"RIO_CRS": rasterio.crs.CRS.from_user_input(UTM)}

    def shares():
        out = np.zeros((H, W), np.float32)
        found = set()
        prep_inputs._read_cover(C, None, Layer("cover", str(src)), res, [10, 20], transform, list(prep_inputs._windows(W, H, 8)), out, found, False)
        return out, found

    sampled, found = shares()
    assert found == {10, 20}
    monkeypatch.setattr(prep_tools, "SAMPLES", 10_000)                            # never sampled: every cell read, as before
    whole, _ = shares()
    assert 0.1 < whole.mean() < 0.9
    assert abs(sampled.mean() - whole.mean()) < 0.01
    assert np.abs(sampled - whole).max() < 0.25
    assert np.corrcoef(sampled.ravel(), whole.ravel())[0, 1] > 0.95
