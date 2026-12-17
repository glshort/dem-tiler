"""Copernicus DEM GLO-90 and GLO-30: the whole world's land in 1 x 1 degree tiles, free, on Amazon's open data (no login). A surface model (tops of
trees and buildings), heights above sea level (EGM2008). Tiles that are all sea don't exist: the server says 404."""
from tiler.core.dem_catalog import SURFACE, Source, Tile, at, degree_cells, sizes

INFO = {"page": "https://registry.opendata.aws/copernicus-dem/ (Copernicus DEM, buckets copernicus-dem-90m and copernicus-dem-30m)",
        "licence": "free, Copernicus DEM licence",
        "cite": "produced using Copernicus WorldDEM-30 / WorldDEM-90 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under "
                "COPERNICUS by the European Union and ESA; all rights reserved"}


class Copernicus(Source):
    def __init__(self, metres, arcsec):
        super().__init__(f"copernicus_glo{metres}", f"Copernicus DEM GLO-{metres}", float(metres), SURFACE, "EGM2008",
                         {**INFO, "what": f"Copernicus DEM GLO-{metres} (about {metres} m, a surface model: tops of trees and buildings, heights above sea "
                                          f"level, EGM2008), 1 x 1 degree tiles"}, world=True)
        self.code, self.bucket = arcsec * 10, f"copernicus-dem-{metres}m"

    def tile_name(self, south, west):
        ns, ew = ("N" if south >= 0 else "S"), ("E" if west >= 0 else "W")
        return f"Copernicus_DSM_COG_{self.code}_{ns}{abs(south):02d}_00_{ew}{abs(west):03d}_00_DEM"

    def tiles(self, lon, lat, say=print):
        cells = {self.tile_name(s, w): (s, w) for s, w in degree_cells(lon, lat)}
        urls = {at(f"https://{self.bucket}.s3.amazonaws.com/{n}/{n}.tif"): n for n in sorted(cells)}
        say(f"  {self.label}: asking about {len(urls):,} tiles")
        there = sizes(list(urls), say)
        return [Tile(f"{self.folder}{urls[u]}.tif", u, size, cells[urls[u]]) for u, size in sorted(there.items())]


SOURCES = [Copernicus(90, 3), Copernicus(30, 1)]
