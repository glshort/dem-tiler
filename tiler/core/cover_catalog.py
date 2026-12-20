"""Where land cover can be downloaded, in which years, and which classes of each source play which part on the map (see plan()).

A provider says where it has data, which years it has, how to list its pieces for an area, and its classes for each role: forest, all vegetation
(what is green and not forest or cropland: forest is painted over it, cropland under it) and cropland. Class numbers differ from source to source,
so a stage asks the plan for them instead of a fixed list. One provider and one year per map: their classes can't be mixed in one raster.

Automatic: the first national source whose data really covers the map (Annual NLCD for the lower 48 and for Hawaii, NLCD for Alaska, NRCan for
Canada; read from a coarse copy, so a point across a border counts as abroad), else ESA WorldCover, which covers the world. Esri's annual map is used only when asked for.
Before those, when the map's cell is under 60 m (twice the national 30 m), a regional fine source that covers the whole map (FINE: Iowa's 1 m).
The year: COVER_YEAR, "latest" (the default) = the provider's most recent.

The area is given as points in longitude and latitude, as for the heights (dem_catalog.area_points)."""
import json
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

import numpy as np
from pyproj import Transformer

from tiler.core.dem_catalog import Tile, at, sizes

VERSION = 4                        # of the rule, the providers and their roles: a new one puts plans out of date
LATEST = "latest"
ROLES = ("forest", "all_veg", "crops")
COVERED = 0.98                     # automatic: a national source is taken when it has data at this share of the points (the margin may reach abroad)
COARSE = 2048                      # at most this many cells a side in a coarse copy that says where a source has data
COARSE_M = 1000.0                  # and cells at least this big (the points are 3 km apart)
ROOT = Path(__file__).resolve().parents[2]

NLCD_ROLES = {"forest": [41, 42, 43, 90], "all_veg": [51, 52, 71, 72, 74, 95], "crops": [81, 82]}
NLCD_INFO = {"page": "https://www.mrlc.gov/data", "licence": "public domain (US government)",
             "varies": "made by the service on request: the same request may not give the same bytes"}


@dataclass
class Provider:
    name: str                      # its folder below land_cover/ in the shared folder
    key: str                       # as in COVER_PROVIDER
    label: str
    cell_m: float
    roles: dict                    # role -> class numbers
    info: dict = field(default_factory=dict)
    year: int = None

    @property
    def folder(self):
        return f"land_cover/{self.name}/"

    def covers(self, lon, lat):
        """The points it has data at."""
        return np.ones(len(lon), bool)

    def tiles(self, lon, lat, say=print):
        raise NotImplementedError

    def about(self):
        return {"name": self.name, "label": self.label, "folder": self.folder, "cell_m": self.cell_m, "info": self.info, "year": self.year}


def _in_boxes(lon, lat, boxes):
    lon, lat = np.asarray(lon, float), np.asarray(lat, float)
    return np.any([(lon >= w) & (lon <= e) & (lat >= s) & (lat <= n) for w, s, e, n in boxes], axis=0) if len(lon) else np.zeros(0, bool)


@cache
def _states():
    return json.loads((ROOT / "configs" / "us_states.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------- NLCD
class NLCD(Provider):
    """NLCD from the MRLC's map service: squares of 150 km on its own 30 m grid (a GeoTIFF made on request, so its bytes may differ next time).
    Where it has data is asked of the same service, as one coarse copy of the map's area."""
    SERVICE = "https://www.mrlc.gov/geoserver/mrlc_download/wcs?service=WCS&version=2.0.1&request=GetCoverage&coverageId=mrlc_download__{}&format=image/geotiff"
    CELL, OFFSET = 150_000, 15     # squares, and where the 30 m grid's lines lie (the same in both regions)

    def __init__(self, year, region="L48"):
        alaska = region == "AK"
        super().__init__(f"nlcd_ak_{year}" if alaska else f"nlcd_{year}", "nlcd_alaska" if alaska else "nlcd",
                         f"NLCD {'Alaska ' if alaska else ''}{year}", 30.0, NLCD_ROLES,
                         {**NLCD_INFO, "what": f"NLCD {year} land cover{', Alaska' if alaska else ''}, 30 m, "
                                               f"{'Alaska Albers' if alaska else 'EPSG:5070'}, in squares of 150 km"}, year)
        self.coverage, self.crs = f"NLCD_{year}_Land_Cover_{region}", 3338 if alaska else 5070
        self.axes = ("x", "y") if alaska else ("X", "Y")              # as the service names them
        self.boxes = ([(-180, 51, -129, 72), (171, 51, 180, 54)] if alaska else [s["bounds"] for s in _states()["states"].values() if s["lower_48"]])

    def url(self, x0, x1, y0, y1, extra=""):
        ax, ay = self.axes
        return at(self.SERVICE.format(self.coverage) + f"&subset={ax}({x0:.0f},{x1:.0f})&subset={ay}({y0:.0f},{y1:.0f}){extra}")

    def coarse_url(self, x0, x1, y0, y1, factor):
        """A copy of the box with cells 1 / factor as fine as the source's."""
        return self.url(x0, x1, y0, y1, f"&SCALEFACTOR={factor:.6f}")

    def covers(self, lon, lat):
        out = _in_boxes(lon, lat, self.boxes)
        if not out.any():
            return out
        x, y = Transformer.from_crs(4326, self.crs, always_xy=True).transform(np.asarray(lon)[out], np.asarray(lat)[out])
        x, y = np.asarray(x), np.asarray(y)
        x0, x1, y0, y1 = x.min() - 1000, x.max() + 1000, y.min() - 1000, y.max() + 1000
        factor = min(30.0 / COARSE_M, COARSE * 30.0 / max(x1 - x0, y1 - y0))
        a, transform = self.coarse(self.coarse_url(x0, x1, y0, y1, factor))
        rows, cols = (~transform @ (x, y))[::-1]
        rows = np.clip(np.floor(rows).astype(int), 0, a.shape[0] - 1)
        cols = np.clip(np.floor(cols).astype(int), 0, a.shape[1] - 1)
        out[out] = ~np.isin(a[rows, cols], (0, 250, 255))                   # 0 and 250: no data
        return out

    @staticmethod
    def coarse(url):
        """(cells, transform) of a coarse copy, read from the service."""
        import rasterio
        from rasterio.io import MemoryFile
        from tiler.core.dem_catalog import ask
        status, _, body = ask(url)
        if status != 200:
            raise SystemExit(f"{url}: error {status}")
        with MemoryFile(body) as mem, mem.open() as d:
            return d.read(1), d.transform

    def tiles(self, lon, lat, say=print):
        x, y = Transformer.from_crs(4326, self.crs, always_xy=True).transform(lon, lat)
        cell, offset = self.CELL, self.OFFSET
        squares = sorted({(int(i), int(j)) for i, j in zip((np.asarray(x) - offset) // cell, (np.asarray(y) - offset) // cell)})
        say(f"  {self.label}: {len(squares)} squares of {cell / 1000:g} km")
        return [Tile(f"{self.folder}{self.name}_{i}_{j}.tif", self.url(i * cell + offset, (i + 1) * cell + offset, j * cell + offset, (j + 1) * cell + offset),
                     (cell // 30) ** 2) for i, j in squares]


ANNUAL_CITE = "U.S. Geological Survey (2024). Annual NLCD Collection 1 Science Products. U.S. Geological Survey data release. https://doi.org/10.5066/P94UXNTS"


class AnnualNLCD(NLCD):
    """Annual NLCD, Collection 1, lower 48: one map a year from 1985, 30 m, the same grid, classes and squares as NLCD. From the MRLC's map
    service, which serves every year as one coverage with a time axis; only its WCS 1.0.0 reads that axis (2.0.1 fails on it)."""
    SERVICE = ("https://www.mrlc.gov/geoserver/mrlc_Land-Cover-Native_conus_year_data/wcs?service=WCS&version=1.0.0&request=GetCoverage"
               "&coverage=Land-Cover-Native_conus_year_data&format=GeoTIFF&crs=EPSG:5070")

    def __init__(self, year):
        Provider.__init__(self, f"annual_nlcd_{year}", "nlcd", f"Annual NLCD {year}", 30.0, NLCD_ROLES,
                          {"what": f"Annual NLCD land cover {year} (Collection 1), 30 m, EPSG:5070, in squares of 150 km",
                           "page": "https://www.usgs.gov/centers/eros/science/annual-national-land-cover-database",
                           "licence": "public domain (US government)", "cite": ANNUAL_CITE,
                           "varies": "made by the service on request: the same request may not give the same bytes"}, year)
        self.crs = 5070
        self.boxes = [s["bounds"] for s in _states()["states"].values() if s["lower_48"]]

    def url(self, x0, x1, y0, y1, extra="", cells=None):
        w, h = cells or (round((x1 - x0) / 30), round((y1 - y0) / 30))
        return at(self.SERVICE + f"&bbox={x0:.0f},{y0:.0f},{x1:.0f},{y1:.0f}&width={w}&height={h}&TIME={self.year}-01-01T00:00:00.000Z")

    def coarse_url(self, x0, x1, y0, y1, factor):
        return self.url(x0, x1, y0, y1, cells=(max(1, round((x1 - x0) / 30 * factor)), max(1, round((y1 - y0) / 30 * factor))))


class AnnualNLCDHawaii(Provider):
    """Annual NLCD, Collection 1, Hawaii, from 2000: one zip a year for all the islands (3 MB; the map service's Hawaii coverage answers no
    request), so a map anywhere in Hawaii takes the whole file."""
    URL = "https://www.mrlc.gov/downloads/sciweb1/shared/mrlc/data-bundles/Annual_NLCD_LndCov_{}_HI_C1V0.zip"
    BOXES = [(-160.8, 18.8, -154.7, 22.4)]          # the main islands (the NW islands are not in it)

    def __init__(self, year):
        super().__init__(f"annual_nlcd_hi_{year}", "nlcd_hawaii", f"Annual NLCD Hawaii {year}", 30.0, NLCD_ROLES,
                         {"what": f"Annual NLCD land cover {year}, Hawaii (Collection 1), 30 m, Hawaii Albers, one zip for all the islands",
                          "page": "https://www.usgs.gov/centers/eros/science/annual-national-land-cover-database",
                          "licence": "public domain (US government)", "cite": ANNUAL_CITE}, year)

    def covers(self, lon, lat):
        return _in_boxes(lon, lat, self.BOXES)

    def tiles(self, lon, lat, say=print):
        url = at(self.URL.format(self.year))
        say(f"  {self.label}: one file for all the islands")
        return [Tile(f"{self.folder}{url.rsplit('/', 1)[1]}", url, sizes([url], say).get(url))]


# ---------------------------------------------------------------- NRCan, Canada
class NRCan(Provider):
    """NRCan Land Cover of Canada, 30 m: one cloud-optimized GeoTIFF of about 2 GB per year, fetched in blocks (dem_catalog/cog.py), never whole."""
    URL = "https://datacube-prod-data-public.s3.ca-central-1.amazonaws.com/store/land/landcover/landcover-{}-classification.tif"
    CLASSES = ("1 temperate or sub-polar needleleaf forest, 2 sub-polar taiga needleleaf forest, 5 temperate or sub-polar broadleaf deciduous forest, "
               "6 mixed forest, 8 temperate or sub-polar shrubland, 10 temperate or sub-polar grassland, 11 sub-polar or polar shrubland-lichen-moss, "
               "12 sub-polar or polar grassland-lichen-moss, 13 sub-polar or polar barren-lichen-moss, 14 wetland, 15 cropland, 16 barren lands, 17 urban, "
               "18 water, 19 snow and ice")

    def __init__(self, year):
        from tiler.core.dem_catalog import cog
        super().__init__(f"nrcan_landcover_{year}", "nrcan", f"NRCan Land Cover of Canada {year}", 30.0,
                         {"forest": [1, 2, 5, 6], "all_veg": [8, 10, 11, 12, 14], "crops": [15]},
                         {"what": f"NRCan Land Cover of Canada {year}, 30 m, EPSG:3979; blocks of 4,096 x 4,096 cells cut out of the one file for all of "
                                  f"Canada, values as they are there ({self.CLASSES})",
                          "page": "https://open.canada.ca (search for: Land Cover of Canada)", "licence": "Open Government Licence - Canada",
                          "cite": f"Contains information licensed under the Open Government Licence - Canada. Natural Resources Canada, Land Cover of Canada {year}"},
                         year)
        self.blocks = cog.CogBlocks(self.name, self.label, self.URL.format(year), 30.0, "", "", self.info, [(-141.1, 41.6, -52.5, 83.2)],
                                    folder=self.folder, bytes_per_cell=0.3)

    def covers(self, lon, lat):
        return self.blocks.covers(lon, lat)

    def tiles(self, lon, lat, say=print):
        return self.blocks.tiles(lon, lat, say)


# ---------------------------------------------------------------- Iowa, 1 m
class IowaHRLC(Provider):
    """Iowa DNR's 2009 high resolution land cover, 1 m, one zip per county (an ERDAS .img inside, UTM 15N). The counties and their outlines
    are in configs/iowa_hrlc.json (tools/make_iowa_hrlc.py), so nothing is asked of the server to plan."""
    CLASSES = ("1 water, 2 wetland, 3 coniferous forest, 4 deciduous short (< 3.5 m), 5 deciduous medium, 6 deciduous tall (> 12 m), 7 grass 1, "
               "8 grass 2, 9 cut hay, 10 corn, 11 soybeans, 12 barren / fallow, 13 structures, 14 roads / impervious, 15 shadow / no data")

    def __init__(self, year=2009):
        super().__init__("iowa_hrlc_2009", "iowa_hrlc", "Iowa high resolution land cover 2009", 1.0,
                         {"forest": [3, 4, 5, 6], "all_veg": [2, 7, 8], "crops": [9, 10, 11]},
                         {"what": f"Iowa DNR high resolution land cover 2009, 1 m, UTM 15N, one zip per county ({self.CLASSES})",
                          "page": "https://geodata.iowa.gov/pages/high-resolution-land-cover-in-2009-county-downloads",
                          "licence": "public (State of Iowa)",
                          "cite": "Iowa Department of Natural Resources (2014). High Resolution Land Cover of Iowa in 2009. Iowa Geospatial Data Clearinghouse"},
                         year)

    @staticmethod
    @cache
    def counties():
        """{number: (outline, bytes)} and the download address pattern."""
        import shapely.geometry
        d = json.loads((ROOT / "configs" / "iowa_hrlc.json").read_text(encoding="utf-8"))
        return {n: (shapely.geometry.shape(c["outline"]), c["bytes"]) for n, c in d["counties"].items()}, d["url"]

    def _which(self, lon, lat):
        import shapely
        counties, _ = self.counties()
        lon, lat = np.asarray(lon, float), np.asarray(lat, float)
        return {n: shapely.contains_xy(outline, lon, lat) for n, (outline, _) in counties.items()}

    def covers(self, lon, lat):
        inside = self._which(lon, lat).values()
        return np.any(list(inside), axis=0) if len(lon) else np.zeros(0, bool)

    def tiles(self, lon, lat, say=print):
        counties, url = self.counties()
        numbers = sorted(n for n, hit in self._which(lon, lat).items() if hit.any())
        say(f"  {self.label}: {len(numbers)} counties")
        return [Tile(f"{self.folder}HRLC_2009_{n}.zip", at(url.format(int(n))), counties[n][1]) for n in numbers]


# ---------------------------------------------------------------- the world
class WorldCover(Provider):
    """ESA WorldCover, 10 m, the whole world, 3 x 3 degree tiles on AWS; tiles of nothing but sea don't exist. 2020 is v100, 2021 v200."""
    VERSIONS = {2020: "v100", 2021: "v200"}
    URL = "https://esa-worldcover.s3.eu-central-1.amazonaws.com/{v}/{y}/map/ESA_WorldCover_10m_{y}_{v}_{t}_Map.tif"

    def __init__(self, year):
        v = self.VERSIONS[year]
        super().__init__(f"esa_worldcover_{year}", "worldcover", f"ESA WorldCover {year}", 10.0,
                         {"forest": [10, 95], "all_veg": [20, 30, 90], "crops": [40]},      # 100 moss and lichen counts as bare (user, 2026-12-18)
                         {"what": f"ESA WorldCover {year} {v}, 10 m, EPSG:4326, 3 x 3 degree tiles (10 trees, 20 shrubs, 30 grass, 40 crops, 50 built up, "
                                  "60 bare, 70 snow and ice, 80 water, 90 wetland, 95 mangroves, 100 moss and lichen)",
                          "page": "https://esa-worldcover.org/en/data-access", "licence": "CC BY 4.0",
                          "cite": {2020: "Zanaga, D. et al. (2021). ESA WorldCover 10 m 2020 v100. https://doi.org/10.5281/zenodo.5571936",
                                   2021: "Zanaga, D. et al. (2022). ESA WorldCover 10 m 2021 v200. https://doi.org/10.5281/zenodo.7254221"}[year]}, year)
        self.version = v

    @staticmethod
    def tile_name(south, west):
        return f"{'N' if south >= 0 else 'S'}{abs(south):02d}{'E' if west >= 0 else 'W'}{abs(west):03d}"

    def tiles(self, lon, lat, say=print):
        cells = sorted({(int(s), int(w)) for s, w in zip(np.floor(np.asarray(lat) / 3) * 3, np.floor(((np.asarray(lon) + 180) % 360 - 180) / 3) * 3)})
        say(f"  {self.label}: asking about {len(cells)} tiles of 3 x 3 degrees")
        urls = [self.URL.format(v=self.version, y=self.year, t=self.tile_name(s, w)) for s, w in cells]
        found = sizes([at(u) for u in urls], say)
        return [Tile(f"{self.folder}{u.rsplit('/', 1)[1]}", at(u), found[at(u)], cell) for u, cell in zip(urls, cells) if at(u) in found]


class Esri(Provider):
    """Esri / Impact Observatory 10 m annual land use and land cover (Sentinel-2), the whole world, one file per UTM zone and 8 degree band of
    latitude (about 100 MB), on Microsoft's open storage, no login. Used only when asked for (COVER_PROVIDER = "esri")."""
    URL = "https://lulctimeseries.blob.core.windows.net/lulctimeseriesv003/lc{y}/{t}_{y}0101-{z}0101.tif"
    BANDS = "CDEFGHJKLMNPQRSTUVWX"                                    # 8 degrees each from 80 S; X reaches 84 N

    def __init__(self, year):
        super().__init__(f"esri_lulc_{year}", "esri", f"Esri 10 m land cover {year}", 10.0,
                         {"forest": [2], "all_veg": [4, 11], "crops": [5]},
                         {"what": f"Esri / Impact Observatory 10 m annual land use and land cover {year}, in UTM zones (1 water, 2 trees, 4 flooded "
                                  "vegetation, 5 crops, 7 built area, 8 bare ground, 9 snow and ice, 10 clouds, 11 rangeland)",
                          "page": "https://livingatlas.arcgis.com/landcoverexplorer", "licence": "CC BY 4.0",
                          "cite": "Karra, Kontgis, et al. Global land use/land cover with Sentinel-2 and deep learning. IGARSS 2021. Impact Observatory, "
                                  "Microsoft and Esri"}, year)

    def tile_name(self, lon, lat):
        zone = int((lon + 180) // 6) % 60 + 1
        return f"{zone:02d}{self.BANDS[min(len(self.BANDS) - 1, max(0, int((lat + 80) // 8)))]}"

    def tiles(self, lon, lat, say=print):
        names = sorted({self.tile_name(x, y) for x, y in zip(np.asarray(lon, float).tolist(), np.asarray(lat, float).tolist())})
        say(f"  {self.label}: asking about {len(names)} tiles")
        urls = [self.URL.format(y=self.year, z=self.year + 1, t=n) for n in names]
        found = sizes([at(u) for u in urls], say)
        return [Tile(f"{self.folder}{u.rsplit('/', 1)[1]}", at(u), found[at(u)]) for u in urls if at(u) in found]


# ---------------------------------------------------------------- the rule
YEARS = {"nlcd": tuple(range(1985, 2026)), "nlcd_hawaii": tuple(range(2000, 2026)), "nlcd_alaska": (2001, 2011, 2016), "nrcan": (2010, 2015, 2020),
         "worldcover": (2020, 2021), "esri": (2017, 2018, 2019, 2020, 2021, 2022, 2023), "iowa_hrlc": (2009,)}
MAKE = {"nlcd": AnnualNLCD, "nlcd_hawaii": AnnualNLCDHawaii, "nlcd_alaska": lambda y: NLCD(y, "AK"), "nrcan": NRCan, "worldcover": WorldCover,
        "esri": Esri, "iowa_hrlc": IowaHRLC}
AUTOMATIC = ("nlcd", "nlcd_hawaii", "nlcd_alaska", "nrcan", "worldcover")             # in this order; the last covers the world
FINE = ("iowa_hrlc",)              # automatic, before those, when the map's cell is finer than twice theirs (30 m): regional sources, finer and older
NATIONAL_CELL_M = 30.0
PROVIDERS = ("automatic", *MAKE)
ALL_YEARS = tuple(sorted({y for ys in YEARS.values() for y in ys}, reverse=True))


def year_of(key, year):
    """The year to use of a provider: its most recent for "latest"; None if it hasn't the one asked for."""
    if year in (None, LATEST):
        return max(YEARS[key])
    return int(year) if int(year) in YEARS[key] else None


def _years_text(keys):
    return "; ".join(f"{k}: {', '.join(map(str, YEARS[k]))}" for k in keys)


def fine_wanted(cell_m):
    """Are the regional fine sources considered? When the map's cell is finer than twice the national sources' (as for heights: source cells at
    most half the map's)."""
    return cell_m is not None and cell_m < 2 * NATIONAL_CELL_M


def choose(which, lon, lat, year=LATEST, catalogue=None, cell_m=None):
    """The provider for a map: the one named, or (automatic) the first national one that covers the map (COVERED of the points) and has the
    year, else the world one; before those, a FINE one that covers the map when the map's cell is fine enough to need it (fine_wanted) and
    the year is "latest" or its own. catalogue: {key: make(year)} instead of the real ones (tests)."""
    make, years = (catalogue, {k: YEARS.get(k, (2021,)) for k in catalogue}) if catalogue is not None else (MAKE, YEARS)

    def pick(key):
        y = max(years[key]) if year in (None, LATEST) else int(year) if int(year) in years[key] else None
        return make[key](y) if y is not None else None
    if which != "automatic":
        if (p := pick(which)) is None:
            raise SystemExit(f"COVER_YEAR {year}: {which} has {', '.join(map(str, years[which]))}")
        return p
    keys = [k for k in AUTOMATIC if k in make]
    fine = [k for k in FINE if k in make] if fine_wanted(cell_m) else []
    for key in fine + keys[:-1]:
        p = pick(key)
        if p is not None and len(lon) and p.covers(lon, lat).mean() >= COVERED:
            return p
    if (p := pick(keys[-1])) is None:
        raise SystemExit(f"COVER_YEAR {year}: none of the land cover sources that cover this whole map has that year ({_years_text(keys)}); "
                         f"pick a provider that has it, or another year")
    return p


def roles(provider, crops_used):
    """Classes per role; without a cropland layer, cropland counts as vegetation."""
    out = {k: list(v) for k, v in provider.roles.items()}
    if not crops_used:
        out["all_veg"] = sorted(out["all_veg"] + out["crops"])
    return out


def plan(points, which, crops_used, say=print, catalogue=None, year=LATEST, cell_m=None):
    """What to download for an area: a dict for the plan file, shaped like the DEM plan (sources, tiles), plus the provider's roles.
    cell_m: the map's cell on the ground (for the FINE sources)."""
    lon, lat = points
    p = choose(which, lon, lat, year, catalogue, cell_m)
    mine = p.covers(lon, lat)
    tiles = p.tiles(np.asarray(lon)[mine], np.asarray(lat)[mine], say) if mine.any() else []
    warnings = [] if mine.all() else [f"{p.label} has no data at {100 * (1 - mine.mean()):.1f}% of the map's area points: no land cover there"]
    return {"version": VERSION, "provider": p.name, "year": p.year, "roles": roles(p, crops_used), "sources": [p.about()], "warnings": warnings,
            "tiles": [{"path": t.path, "url": t.url, "size": t.size, "source": p.name, **({"window": list(t.window)} if t.window else {})}
                      for t in tiles]}
