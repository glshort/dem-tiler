"""Where land cover can be downloaded, and which classes of each source play which part on the map (see plan()).

A provider says where it has data, how to list its pieces for an area, and its classes for each role: forest, all vegetation (what is green and
not forest or cropland: forest is painted over it, cropland under it) and cropland. Class numbers differ from source to source, so a stage asks
the plan for them instead of a fixed list. One provider per map: their classes can't be mixed in one raster. NLCD where the whole map lies in the
lower 48 (it ends there), ESA WorldCover elsewhere.

The area is given as points in longitude and latitude, as for the heights (dem_catalog.area_points)."""
import json
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

import numpy as np
from pyproj import Transformer

from tiler.core.dem_catalog import Tile, at, sizes

VERSION = 1                        # of the rule, the providers and their roles: a new one puts plans out of date
PROVIDERS = ("automatic", "nlcd", "worldcover")
ROLES = ("forest", "all_veg", "crops")
ROOT = Path(__file__).resolve().parents[2]


@dataclass
class Provider:
    name: str                      # its folder below land_cover/ in the shared folder
    key: str                       # as in COVER_PROVIDER
    label: str
    cell_m: float
    roles: dict                    # role -> class numbers
    info: dict = field(default_factory=dict)

    @property
    def folder(self):
        return f"land_cover/{self.name}/"

    def covers(self, lon, lat):
        return np.ones(len(lon), bool)

    def tiles(self, lon, lat, say=print):
        raise NotImplementedError

    def about(self):
        return {"name": self.name, "label": self.label, "folder": self.folder, "cell_m": self.cell_m, "info": self.info}


@cache
def _states():
    return json.loads((ROOT / "configs" / "us_states.json").read_text(encoding="utf-8"))


class NLCD(Provider):
    """NLCD 2021, lower 48: squares of 150 km asked for from the MRLC's map service (a GeoTIFF made on request, so its bytes may differ next time)."""
    URL = ("https://www.mrlc.gov/geoserver/mrlc_download/wcs?service=WCS&version=2.0.1&request=GetCoverage&coverageId=mrlc_download__NLCD_2021_Land_Cover_L48"
           "&format=image/geotiff&subset=X({},{})&subset=Y({},{})")

    def __init__(self):
        super().__init__("nlcd_2021", "nlcd", "NLCD 2021", 30.0,
                         {"forest": [41, 42, 43, 90], "all_veg": [51, 52, 71, 72, 74, 95], "crops": [81, 82]},
                         {"what": "NLCD 2021 land cover, 30 m, EPSG:5070, in squares of 150 km", "page": "https://www.mrlc.gov/data",
                          "licence": "public domain (US government)", "varies": "made by the service on request: the same request may not give the same bytes"})

    def covers(self, lon, lat):
        """Inside a state of the lower 48 (by their bounding boxes: close to a border, a point abroad may count as covered)."""
        boxes = [s["bounds"] for s in _states()["states"].values()]
        return np.any([(lon >= w) & (lon <= e) & (lat >= s) & (lat <= n) for w, s, e, n in boxes], axis=0)

    def tiles(self, lon, lat, say=print):
        cell, offset = _states()["nlcd_cell"], _states()["nlcd_offset"]
        x, y = Transformer.from_crs(4326, 5070, always_xy=True).transform(lon, lat)
        squares = sorted({(int(i), int(j)) for i, j in zip((np.asarray(x) - offset) // cell, (np.asarray(y) - offset) // cell)})
        say(f"  {self.label}: {len(squares)} squares of {cell / 1000:g} km")
        out = []
        for i, j in squares:
            x0, y0 = i * cell + offset, j * cell + offset
            out.append(Tile(f"{self.folder}nlcd_2021_{i}_{j}.tif", at(self.URL.format(x0, x0 + cell, y0, y0 + cell)), (cell // 30) ** 2))
        return out


class WorldCover(Provider):
    """ESA WorldCover 2021 (v200), 10 m, the whole world, 3 x 3 degree tiles on AWS; tiles of nothing but sea don't exist."""
    URL = "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/ESA_WorldCover_10m_2021_v200_{}_Map.tif"

    def __init__(self):
        super().__init__("esa_worldcover_2021", "worldcover", "ESA WorldCover 2021", 10.0,
                         {"forest": [10, 95], "all_veg": [20, 30, 90, 100], "crops": [40]},
                         {"what": "ESA WorldCover 2021 v200, 10 m, EPSG:4326, 3 x 3 degree tiles (10 trees, 20 shrubs, 30 grass, 40 crops, 50 built up, "
                                  "60 bare, 70 snow and ice, 80 water, 90 wetland, 95 mangroves, 100 moss and lichen)",
                          "page": "https://esa-worldcover.org/en/data-access", "licence": "CC BY 4.0",
                          "cite": "Zanaga, D. et al. (2022). ESA WorldCover 10 m 2021 v200. https://doi.org/10.5281/zenodo.7254221"})

    @staticmethod
    def tile_name(south, west):
        return f"{'N' if south >= 0 else 'S'}{abs(south):02d}{'E' if west >= 0 else 'W'}{abs(west):03d}"

    def tiles(self, lon, lat, say=print):
        cells = sorted({(int(s), int(w)) for s, w in zip(np.floor(np.asarray(lat) / 3) * 3, np.floor(((np.asarray(lon) + 180) % 360 - 180) / 3) * 3)})
        say(f"  {self.label}: asking about {len(cells)} tiles of 3 x 3 degrees")
        names = [self.tile_name(s, w) for s, w in cells]
        urls = [self.URL.format(n) for n in names]
        found = sizes([at(u) for u in urls], say)
        return [Tile(f"{self.folder}{u.rsplit('/', 1)[1]}", at(u), found[at(u)], cell) for u, cell in zip(urls, cells) if at(u) in found]


def providers():
    return [NLCD(), WorldCover()]


def choose(which, lon, lat, catalogue=None):
    """The provider for a map: the one named, or (automatic) the first that covers every point; the last covers the world."""
    catalogue = catalogue if catalogue is not None else providers()
    if which != "automatic":
        return next(p for p in catalogue if p.key == which)
    return next((p for p in catalogue[:-1] if p.covers(lon, lat).all()), catalogue[-1])


def roles(provider, crops_used):
    """Classes per role; without a cropland layer, cropland counts as vegetation."""
    out = {k: list(v) for k, v in provider.roles.items()}
    if not crops_used:
        out["all_veg"] = sorted(out["all_veg"] + out["crops"])
    return out


def plan(points, which, crops_used, say=print, catalogue=None):
    """What to download for an area: a dict for the plan file, shaped like the DEM plan (sources, tiles), plus the provider's roles."""
    lon, lat = points
    p = choose(which, lon, lat, catalogue)
    tiles = p.tiles(lon, lat, say)
    return {"version": VERSION, "provider": p.name, "roles": roles(p, crops_used), "sources": [p.about()],
            "tiles": [{"path": t.path, "url": t.url, "size": t.size, "source": p.name} for t in tiles], "warnings": []}
