"""USGS 3DEP seamless DEMs, 1 arc-second (about 30 m) and 1/3 arc-second (about 10 m): bare ground, heights above NAVD88 (in Alaska and the
islands other datums), 1 x 1 degree tiles on Amazon (no login), named by their north-west corner. The United States and a strip past its borders;
tiles that don't exist: 404."""
import re
import urllib.parse

import numpy as np

from tiler.core.dem_catalog import BARE, Source, Tile, ask_json, at, degree_cells, sizes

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


    def has_data(self, tile, lon, lat, reach):
        from tiler.core.dem_catalog import cog
        found = cog.tile_has_data(tile.url, lon, lat, reach)
        return super().has_data(tile, lon, lat, reach) if found is None else found          # can't be read: as if empty, so the next source is asked


class Products(Source):
    """A dataset the National Map lists tile by tile, from survey projects that overlap (Alaska's IfSAR, the 1 m lidar): asked for per 1 x 1 degree,
    the newest tile first; an older one only where the newer ones leave points uncovered. Tiles are told apart by their bounding boxes."""

    def __init__(self, dataset, label, metres, folder, boxes, skip=r"\bDSM\b|\bORI\b", spacing=3000.0):
        super().__init__(folder, f"USGS 3DEP {label}", float(metres), BARE, "NAVD88",
                         {**INFO, "what": f"USGS 3DEP {label} (bare ground), tiles of the survey projects"}, spacing_m=spacing)
        self.dataset, self.boxes, self.skip = dataset, boxes, re.compile(skip)      # skip: titles of what is no bare ground

    def covers(self, lon, lat):
        return np.any([(lon >= w) & (lon <= e) & (lat >= s) & (lat <= n) for w, s, e, n in self.boxes], axis=0)

    def listed(self, south, west):
        """The products in one 1 x 1 degree cell."""
        out, offset = [], 0
        while True:
            query = urllib.parse.urlencode({"datasets": self.dataset, "bbox": f"{west},{south},{west + 1},{south + 1}", "outputFormat": "JSON",
                                            "max": 500, "offset": offset})
            found = ask_json(at(f"https://tnmaccess.nationalmap.gov/api/v1/products?{query}"))
            items = found.get("items") or []
            out += items
            offset += len(items)
            if not items or offset >= (found.get("total") or 0):
                return out

    def tiles(self, lon, lat, say=print):
        cells = sorted(degree_cells(lon, lat))
        say(f"  {self.label}: asking the National Map about {len(cells):,} squares of 1 x 1 degree")
        items = {}
        for cell in cells:
            for it in self.listed(*cell):
                if it.get("downloadURL") and not self.skip.search(it.get("title", "")):
                    items[it["downloadURL"]] = it
        newest = sorted(items.values(), key=lambda it: (it.get("publicationDate") or "", it["downloadURL"]), reverse=True)
        left, out = np.ones(len(lon), bool), []
        for it in newest:
            b = it["boundingBox"]
            mine = left & (lon >= b["minX"]) & (lon <= b["maxX"]) & (lat >= b["minY"]) & (lat <= b["maxY"])
            if mine.any():
                left &= ~mine
                name = it["downloadURL"].rsplit("/", 1)[-1]
                out.append(Tile(f"{self.folder}{name}", it["downloadURL"], it.get("sizeInBytes"),
                                around=(b["minX"], b["minY"], b["maxX"], b["maxY"])))
        return out


LOWER_48 = [(-125.5, 23.5, -65.5, 50.5)]
ALASKA = [(-180, 50.5, -129, 72), (171, 50.5, 180, 54)]
SOURCES = [ThreeDEP("1", "1 arc-second", 30, "usgs_3dep_1arcsec"), ThreeDEP("13", "1/3 arc-second", 10, "usgs_3dep_13arcsec"),
           Products("Alaska IFSAR 5 meter DEM", "Alaska IfSAR 5 m", 5, "usgs_ifsar_5m", ALASKA, spacing=1500.0),
           Products("Digital Elevation Model (DEM) 1 meter", "1 m lidar", 1, "usgs_lidar_1m", LOWER_48 + ALASKA + BOXES[3:], spacing=500.0)]
