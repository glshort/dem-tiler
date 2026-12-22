"""The suggested vertical exaggeration."""
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from tiler.core.relief import suggest


def dem(path, z):
    with rasterio.open(path, "w", driver="GTiff", width=z.shape[1], height=z.shape[0], count=1, dtype="float32", nodata=-9999, crs=3338,
                       transform=from_origin(0, 0, 100, 100)) as dst:
        dst.write(z.astype("float32"), 1)
    return path


@pytest.mark.parametrize("low, high, scale, factor", [
    (8, 2285, 1_860_000, 4), (181, 454, 1_782_000, 30),       # as Alaska, which the rule is made from, and Iowa
    (0, 60, 2_500_000, 50), (100, 900, 25_000, 1)])           # flat land is not blown up without end; nothing is made lower than it is
def test_suggestion(tmp_path, low, high, scale, factor):
    z = np.full((120, 150), -9999.0)
    z[10:, :] = 0                                             # sea
    z[20:, 20:] = np.linspace(low, high, 100 * 130).reshape(100, 130) + 0.01
    found = suggest(dem(tmp_path / "dem.tif", z), scale)
    assert found.factor == factor and found.highest_mm == pytest.approx(high * factor * 1000 / scale, rel=0.01)
    assert f"{factor} (" in found.text


def test_high_ground_limits_it(tmp_path):
    plateau = suggest(dem(tmp_path / "a.tif", np.linspace(3000, 3100, 10_000).reshape(100, 100)), 1_000_000)
    assert plateau.factor == 4 and plateau.highest_mm <= 15


def test_empty_setting_takes_the_suggestion(tmp_path):
    """VERT_EXAG "" in a project: the suggestion, or 2 while there is no DEM. New projects start with it."""
    from tiler.core.config import FALLBACK_EXAG, suggested_exag
    from tiler.core import templates
    z = np.full((120, 150), -9999.0)
    z[10:, :] = 0
    z[20:, 20:] = np.linspace(8, 2285, 100 * 130).reshape(100, 130) + 0.01
    assert suggested_exag(dem(tmp_path / "dem.tif", z), 1_860_000) == 4
    assert suggested_exag(tmp_path / "none.tif", 1_860_000) == FALLBACK_EXAG == 2
    assert templates.empty(tmp_path / "new").settings("tiles")["vert_exag"] == 0          # 0 = the suggestion


def test_nothing_to_go_by(tmp_path):
    assert suggest(tmp_path / "none.tif", 1e6) is None
    assert suggest(dem(tmp_path / "sea.tif", np.zeros((50, 50))), 1e6) is None
    assert suggest(dem(tmp_path / "flat.tif", np.full((50, 50), 12.0)), 1e6) is None
