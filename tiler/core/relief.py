"""A vertical exaggeration that suits the map: hills that can be seen and felt, without mountains like needles.

It goes by how high the land would be on the print at the true scale, and by two maps set by hand: Alaska at 1 : 1.86 million gets x 4, Iowa at
1 : 1.78 million x 20. That makes 4.9 and 3.1 mm between their low and their high ground: flat land is raised more, but stays the flatter one."""
import math
from typing import NamedTuple

import numpy as np
import rasterio

ALASKA, IOWA = (1.224, 4.0), (0.153, 20.0)          # (mm between low and high ground at the true scale, exaggeration); low, high: 1st, 99th percentile
POWER = math.log(IOWA[1] / ALASKA[1]) / math.log(ALASKA[0] / IOWA[0])          # 0.77; 1 would give every map the same height
HIGHEST_MM = 15.0                  # the highest point stays below this, above the sea: a lone peak, or a high plateau on a thick slab
STEPS = (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10, 12, 15, 20, 25, 30, 40, 50)          # beyond 50, flat land is mostly noise and road banks
CELLS = 2_000_000                  # enough to judge by


class Suggestion(NamedTuple):
    factor: float
    relief_mm: float               # what it gives on the print
    highest_mm: float

    @property
    def text(self):
        return f"{self.factor:g} (low to high ground {self.relief_mm:.1f} mm, highest point {self.highest_mm:.1f} mm above the sea)"


def suggest(dem_path, scale):
    """Suggestion for a DEM of the prep stage (0 m = sea), or None if there is no such file, no land in it, or nothing but flat land."""
    try:
        with rasterio.open(dem_path) as src:
            k = max(1.0, math.sqrt(src.width * src.height / CELLS))
            z = src.read(1, out_shape=(max(1, round(src.height / k)), max(1, round(src.width / k))), masked=True).compressed()
    except (rasterio.errors.RasterioError, TypeError):
        return None
    z = z[np.isfinite(z) & (z > 0)]
    if not z.size:
        return None
    low, high = np.percentile(z, (1, 99))
    relief, highest = float(high - low) * 1000 / scale, float(z.max()) * 1000 / scale          # mm at the true scale
    if relief <= 0:
        return None
    wanted = [s for s in STEPS if s * highest <= HIGHEST_MM] or STEPS[:1]
    ideal = ALASKA[1] * (ALASKA[0] / relief) ** POWER
    factor = min(wanted, key=lambda s: abs(math.log(s / ideal)))
    return Suggestion(factor, factor * relief, factor * highest)
