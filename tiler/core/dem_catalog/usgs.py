"""USGS 3DEP seamless DEMs, 1 arc-second (about 30 m) and 1/3 arc-second (about 10 m): bare ground, heights above NAVD88 (in Alaska and the
islands other datums), 1 x 1 degree tiles on Amazon (no login), named by their north-west corner. The United States and a strip past its borders;
tiles that don't exist: 404."""
import numpy as np

from tiler.core.dem_catalog import BARE, Source, Tile, at, degree_cells, sizes

INFO = {"page": "https://apps.nationalmap.gov/downloader/ (Elevation Products (3DEP), current)",
        "licence": "public domain (US government)",
        "cite": "U.S. Geological Survey, 3D Elevation Program"}
# where there can be tiles, roughly (west, south, east, north): lower 48 and the strip past its borders, Alaska on both sides of 180, Hawaii,
# Puerto Rico and the Virgin Islands, Guam and the Northern Marianas, American Samoa
BOXES = [(-125.5, 23.5, -65.5, 50.5), (-180, 50.5, -129, 72), (171, 50.5, 180, 54), (-161, 18.5, -154, 23), (-68, 17.5, -64, 19), (144, 13, 147, 21),
         (-171.5, -15, -168, -11)]


class ThreeDEP(Source):
    def __init__(self, code, label, metres, folder):
        super().__init__(folder, f"USGS 3DEP {label}", float(metres), BARE, "NAVD88",
                         {**INFO, "what": f"USGS 3DEP {label} DEM (about {metres} m, bare ground), 1 x 1 degree tiles"}, spacing_m=3000.0)
        self.code = code

    def covers(self, lon, lat):
        return np.any([(lon >= w) & (lon <= e) & (lat >= s) & (lat <= n) for w, s, e, n in BOXES], axis=0)

    def tile_name(self, south, west):
        north = south + 1
        return f"{'n' if north >= 0 else 's'}{abs(north):02d}{'w' if west < 0 else 'e'}{abs(west):03d}"

    def tiles(self, lon, lat, say=print):
        cells = {self.tile_name(s, w): (s, w) for s, w in degree_cells(lon, lat)}
        urls = {at(f"https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/{self.code}/TIFF/current/{n}/USGS_{self.code}_{n}.tif"): n
                for n in sorted(cells)}
        say(f"  {self.label}: asking about {len(urls):,} tiles")
        there = sizes(list(urls), say)
        return [Tile(f"{self.folder}USGS_{self.code}_{urls[u]}.tif", u, size, cells[urls[u]]) for u, size in sorted(there.items())]


SOURCES = [ThreeDEP("1", "1 arc-second", 30, "usgs_3dep_1arcsec"), ThreeDEP("13", "1/3 arc-second", 10, "usgs_3dep_13arcsec")]
