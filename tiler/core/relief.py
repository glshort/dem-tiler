"""A vertical exaggeration that suits the map: hills that can be seen and felt, without mountains like needles.

The one map it is judged on is Alaska at 1 : 1.86 million, where x 4 was chosen by eye: 4.9 mm between its low and its high ground. Every other map
gets the same height on the print, whatever its scale and size. With more maps judged by eye, this can become a better rule."""
import functools
import math
import os
from typing import NamedTuple

import numpy as np
import rasterio

RELIEF_MM = 4.9                    # wanted between the low and the high ground (1st and 99th percentile of the land's heights): Alaska's at x 4
HIGHEST_MM = 15.0                  # the highest point stays below this, above the sea: a lone peak, or a high plateau on a thick slab
STEPS = (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10, 12, 15, 20, 25, 30, 40, 50)          # beyond 50, flat land is mostly noise and road banks
CELLS = 2_000_000                  # enough to judge by


class Suggestion(NamedTuple):
    factor: float
    relief_mm: float               # what it gives on the print
    highest_mm: float

    from_lowest: bool = False

    @property
    def text(self):
        return (f"{self.factor:g} (low to high ground {self.relief_mm:.1f} mm, highest point {self.highest_mm:.1f} mm above "
                f"{'the lowest land' if self.from_lowest else 'the sea'})")


def lowest_land(dem_path, threshold=0.0):
    """The lowest height of the land (cells above `threshold`) in a DEM of the prep stage; None if it has none. Read once per file version."""
    return _land_range(dem_path, threshold)[0]


def highest_land(dem_path, threshold=0.0):
    """The same for the highest."""
    return _land_range(dem_path, threshold)[1]


def _land_range(dem_path, threshold):
    st = os.stat(dem_path)
    return _range(str(dem_path), st.st_mtime_ns, st.st_size, float(threshold))


@functools.lru_cache(maxsize=8)
def _range(path, _mtime, _size, threshold):
    low, high = math.inf, -math.inf
    with rasterio.open(path) as src:
        for _, window in src.block_windows(1):
            z = src.read(1, window=window, masked=True).compressed()
            z = z[np.isfinite(z) & (z > threshold)]
            if z.size:
                low, high = min(low, float(z.min())), max(high, float(z.max()))
    return (None, None) if low == math.inf else (low, high)


def curve(z, power, top):
    """Heights above the reference (0 = sea, or the lowest land) bent by HEIGHT_CURVE: top * (z / top) ** power for land, the sea (0 and below) as it is.
    top: the map's highest land above the reference, so the highest point stays where it is, the same for every tile (seams meet). Below 1 the low
    ground rises and the mountains are tamed; 1 = straight, z itself."""
    if power == 1 or not top or top <= 0:
        return z
    z = np.asarray(z)
    up = np.maximum(z, 0) / np.float32(top)
    return np.where(z > 0, np.float32(top) * up ** np.float32(power), z).astype(z.dtype, copy=False)


def shift(dem_path, threshold, min_land):
    """How far every land height is lowered when heights count from the lowest land: so far that it sits at `min_land`, never up."""
    low = lowest_land(dem_path, threshold)
    return max(0.0, low - min_land) if low is not None else 0.0


def suggest(dem_path, scale, from_lowest=False, power=1.0):
    """The same as `suggest_now`, worked out once per file version."""
    try:
        st = os.stat(dem_path)
    except (OSError, TypeError):
        return None
    return _suggest(str(dem_path), st.st_mtime_ns, st.st_size, float(scale), bool(from_lowest), float(power))


@functools.lru_cache(maxsize=16)
def _suggest(path, _mtime, _size, scale, from_lowest, power):
    return suggest_now(path, scale, from_lowest, power)


def suggest_now(dem_path, scale, from_lowest=False, power=1.0):
    """Suggestion for a DEM of the prep stage (0 m = sea), or None if there is no such file, no land in it, or nothing but flat land.
    from_lowest: heights count from the lowest land, not from the sea (HEIGHTS_FROM_LOWEST_LAND): the highest point is measured from there.
    power: HEIGHT_CURVE, put on before measuring."""
    try:
        with rasterio.open(dem_path) as src:
            k = max(1.0, math.sqrt(src.width * src.height / CELLS))
            z = src.read(1, out_shape=(max(1, round(src.height / k)), max(1, round(src.width / k))), masked=True).compressed()
    except (rasterio.errors.RasterioError, TypeError):
        return None
    z = z[np.isfinite(z) & (z > 0)]
    if not z.size:
        return None
    floor = float(z.min()) if from_lowest else 0.0
    z = curve(z - floor, power, float(z.max()) - floor)                # heights above the reference
    low, high = np.percentile(z, (1, 99))
    relief, highest = float(high - low) * 1000 / scale, float(z.max()) * 1000 / scale          # mm at the true scale
    if relief <= 0:
        return None
    wanted = [s for s in STEPS if s * highest <= HIGHEST_MM] or STEPS[:1]
    factor = min(wanted, key=lambda s: abs(math.log(s * relief / RELIEF_MM)))
    return Suggestion(factor, factor * relief, factor * highest, from_lowest)
