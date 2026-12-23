"""Where land cover can be downloaded, in which years, and which classes of each source play which part on the map (see plan()).

A provider says where it has data, which years it has, how to list its pieces for an area, and its classes for each role: forest, all vegetation
(what is green and not forest or cropland: forest is painted over it, cropland under it) and cropland. Class numbers differ from source to source,
so a stage asks the plan for them instead of a fixed list. One provider and one year per map: their classes can't be mixed in one raster.

Automatic: the first national source whose data really covers the map (Annual NLCD for the lower 48 and for Hawaii, NLCD for Alaska, NRCan for
Canada; read from a coarse copy, so a point across a border counts as abroad), else ESA WorldCover, which covers the world. Esri's annual map is used only when asked for.
Before those, when the map's cell is under 60 m (twice the national 30 m), a regional fine source that covers the whole map (FINE: Iowa's 1 m,
the Chesapeake Bay watershed's 1 m, EPA's 1 m for the rest of PA, WV and VA, NOAA C-CAP's refined 1 m for Maine, Rhode Island and some coasts, C-CAP 2016 1 m for MA and CT, C-CAP 2.4 m for Hawaii, Texas 10 m): of those, the coarsest with cells at most half the map's, else the finest.
A map that reaches across two of them gets neither (their classes differ): the national source then.
The year: COVER_YEAR, "latest" (the default) = the provider's most recent.

The area is given as points in longitude and latitude, as for the heights (dem_catalog.area_points)."""
import json
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

import numpy as np
from pyproj import Transformer

from tiler.core.dem_catalog import Tile, at, sizes

VERSION = 5                      # of the rule, the providers and their roles: a new one puts plans out of date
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


# ---------------------------------------------------------------- regional 1 m, files per county (configs/fine_cover.json)
@cache
def _fine_files(key):
    """[(outline, file record)] of a source in configs/fine_cover.json (tools/make_fine_cover.py)."""
    import shapely
    import shapely.geometry
    d = json.loads((ROOT / "configs" / "fine_cover.json").read_text(encoding="utf-8"))[key]
    shape = lambda g: shapely.make_valid(shapely.geometry.shape(g))           # noqa: E731  simplified outlines may cross themselves
    return [(shape(f["outline"]) if "outline" in f else shapely.union_all([shape(o) for o in f["outlines"]]), f) for f in d]


class CountyFiles(Provider):
    """A regional source of files that each cover a county (or a set of them), listed with their outlines in configs/fine_cover.json, so nothing
    is asked of the server to plan. A year picks, per county, the file of that edition: its own year or the next (surveys take two summers)."""
    KEY = ""

    def files(self):
        return [(o, f) for o, f in _fine_files(self.KEY) if f["year"] in (self.year, self.year + 1)]

    def _which(self, lon, lat):
        import shapely
        lon, lat = np.asarray(lon, float), np.asarray(lat, float)
        return [(f, shapely.contains_xy(o, lon, lat)) for o, f in self.files()]

    def covers(self, lon, lat):
        hits = [hit for _, hit in self._which(lon, lat)]
        return np.any(hits, axis=0) if hits and len(lon) else np.zeros(len(lon), bool)

    def tiles(self, lon, lat, say=print):
        files = [f for f, hit in self._which(lon, lat) if hit.any()]
        say(f"  {self.label}: {len(files)} file{'s' * (len(files) != 1)}")
        return [Tile(f"{self.folder}{f['name']}", at(f["url"]), f["bytes"]) for f in files]


CHESAPEAKE_CLASSES = ("10 tidal waters, 11 lakes and reservoirs, 12-13 ponds, 14 streams and rivers, 15 bare shore, 20 roads, 21 structures, "
                      "22 other impervious, 23-26 tree canopy over roads / structures / other impervious / turf, 27 turf grass, 28 bare developed, "
                      "30-31 extractive, 32-35 solar fields, 36-38 suspended succession, 40 forest, 41 forested other, 42-44 natural succession, "
                      "45-46 harvested forest, 50-55 riverine wetlands, 60-65 terrene wetlands, 70-75 tidal wetlands, 80-81 cropland, "
                      "82-84 orchards and vineyards, 85-86 pasture and hay; 0 outside the county")


class Chesapeake(CountyFiles):
    """Chesapeake Bay Program land use / land cover, 2024 edition: 1 m, one GeoTIFF per county of the Chesapeake Bay watershed and edition
    (2013/14, 2017/18, 2021/22), on ScienceBase's public storage."""
    KEY = "chesapeake"

    def __init__(self, year):
        super().__init__(f"chesapeake_lulc_{year}", "chesapeake", f"Chesapeake Bay land use / land cover {year}", 1.0,
                         {"forest": [23, 24, 25, 26, 40, 41, 53, 54, 63, 64, 73, 74],
                          "all_veg": [27, 36, 37, 38, 42, 43, 44, 45, 46, 51, 52, 61, 62, 71, 72], "crops": [80, 81, 82, 83, 84, 85, 86]},
                         {"what": f"Chesapeake Bay Program land use / land cover, 2024 edition, {year}/{year + 1 - 2000:02d}, 1 m, "
                                  f"one file per county ({CHESAPEAKE_CLASSES})",
                          "page": "https://www.sciencebase.gov/catalog/item/66d099c9d34e98e8a924e574", "licence": "public domain (US government)",
                          "cite": "Claggett, P. R., McDonald, S. M., O'Neil-Dunne, J., et al. (2025). Chesapeake Bay Land Use/Land Cover (LULC) "
                                  "Database 2024 Edition. U.S. Geological Survey data release. https://doi.org/10.5066/P14BEBRC"}, year)


class EpaRegion3(CountyFiles):
    """EPA's 1 m land cover of the 98 counties of Pennsylvania, West Virginia and Virginia outside the Chesapeake Bay watershed (WV 2020,
    VA 2021, PA 2022), one zip for all of them: with the Chesapeake files, all of EPA Region 3. Its classes are not Chesapeake's, and low
    vegetation includes fields, so it has no cropland."""
    KEY = "epa_region3"

    def __init__(self, year=2021):
        super().__init__("epa_region3_2021", "epa_region3", "EPA Region 3 1 m land cover", 1.0, {"forest": [3, 10, 11, 12], "all_veg": [4, 5], "crops": []},
                         {"what": "EPA 1 m land cover, 98 counties of PA (2022), WV (2020) and VA (2021) outside the Chesapeake Bay watershed, "
                                  "one zip (1 water, 3 tree canopy, 4 scrub / shrub, 5 low vegetation, 6 barren, 7 structures, 8 other impervious, "
                                  "9 roads, 10-12 tree canopy over structures / other impervious / roads; 15 no data)",
                          "page": "https://catalog.data.gov/dataset/high-resolution-1-meter-land-cover-for-portions-of-u-s-environmental-protection-agency-epa",
                          "licence": "public domain (US government)",
                          "cite": "U.S. EPA (2025). High-Resolution (1 Meter) Land Cover for Portions of EPA Region 3 Outside of the Chesapeake Bay "
                                  "Watershed. https://doi.org/10.23719/1532161"}, year)

    def files(self):
        return _fine_files(self.KEY)


class Ccap2016(CountyFiles):
    """NOAA C-CAP 1 m land cover of 2016: Massachusetts county by county (with MassGIS), Connecticut in one file (with UConn CLEAR)."""
    KEY = "ccap_2016"
    CLASSES = ("2 impervious, 5 developed open space, 6 cultivated, 7 pasture / hay, 8 grassland, 9-11 deciduous / evergreen / mixed forest, "
               "12 scrub / shrub, 13-15 palustrine forested / scrub / emergent wetland, 16-18 estuarine ditto, 19 unconsolidated shore, 20 bare land, "
               "21 open water, 22-23 aquatic bed; 0 background, 1 unclassified")

    def __init__(self, year=2016):
        super().__init__("ccap_hires_2016", "ccap_2016", "C-CAP 1 m land cover 2016 (MA, CT)", 1.0,
                         {"forest": [9, 10, 11, 13, 16], "all_veg": [8, 12, 14, 15, 17, 18], "crops": [6, 7]},
                         {**CCAP_INFO, "what": f"NOAA C-CAP high resolution land cover 2016, 1 m, Massachusetts per county, Connecticut whole ({self.CLASSES})",
                          "page": "https://coast.noaa.gov/digitalcoast/data/ccaphighres.html",
                          "cite": "NOAA Office for Coastal Management (2016). C-CAP High-Resolution Land Cover, Massachusetts and Connecticut 2016. "
                                  "https://coast.noaa.gov/digitalcoast/data/ccaphighres.html"}, year)


class Texas10m(CountyFiles):
    """Texas statewide 10 m land cover of 2021 (University of Missouri for the Texas A&M Forest Service): one zip on Zenodo, an ERDAS .img."""
    KEY = "texas_10m"
    CLASSES = ("110 open water, 120 coastal algal flat, 130-131 playa, 210-220 developed low / high, 310 barren, 410 cold deciduous forest, 411 swamp, "
               "420 coniferous evergreen forest, 423 pine, 425 pine plantation, 430 broadleaf evergreen forest, 440 eastern redcedar, 441 mixed pine and "
               "deciduous, 510 evergreen shrub, 520 cold deciduous shrub, 522 shrub swamp, 523 shinnery oak, 524 sand sagebrush, 610 herbaceous, "
               "611 wet herbaceous, 710 crop, 720 citrus, 730 pecan orchard, 810 developed herbaceous, 811 developed wooded")

    def __init__(self, year=2021):
        super().__init__("texas_landcover_2021", "texas_10m", "Texas 10 m land cover 2021", 10.0,
                         {"forest": [410, 411, 420, 423, 425, 430, 440, 441, 811], "all_veg": [510, 520, 522, 523, 524, 610, 611, 810],
                          "crops": [710, 720, 730]},
                         {"what": f"Texas statewide 10 m land cover 2021, EPSG:3083, one zip ({self.CLASSES}; 65535 no data)",
                          "page": "https://zenodo.org/records/8200761", "licence": "CC BY 4.0",
                          "cite": "Texas Statewide Landcover, Ecological Systems, and Percentage Canopy Classifications (10-meter Resolution) (2021). "
                                  "Zenodo. https://doi.org/10.5281/zenodo.8200761"}, year)


CCAP_BLOB = "https://ocmgeodatastor1.blob.core.windows.net/ccap/bulk_download/C-CAP_High-Resolution_Data/"
CCAP_INFO = {"page": "https://coast.noaa.gov/digitalcoast/data/ccapregional.html", "licence": "public domain (US government); not to be used to train "
             "models that make similar land cover", "cite": "NOAA Office for Coastal Management (2024). C-CAP High-Resolution Land Cover, version 2. "
             "https://coast.noaa.gov/digitalcoast/data/"}


class CcapRefined(Provider):
    """NOAA C-CAP's refined 1 m land cover, version 2: one COG per region (all of Maine and Rhode Island, Puget Sound, Houston, Tampa Bay,
    north-east Ohio, Green Bay, the Alabama / Mississippi coast, Waquoit Bay), fetched in blocks (dem_catalog.cog). 0 and 127: outside."""
    REGIONS = {"me_statewide_2021": (-71.9, 42.3, -65.9, 47.8), "ri_2021": (-72.3, 40.9, -70.7, 42.3), "wa_puget_2021": (-124.3, 46.4, -120.0, 49.5),
               "tx_houston_2020": (-97.0, 28.0, -93.7, 30.7), "fl_tampa_2021": (-83.2, 26.7, -81.0, 28.6), "oh_northeast_2021": (-83.2, 40.3, -80.2, 42.6),
               "wi_greenbay_2020": (-88.5, 44.2, -87.6, 44.9), "al_ms_coastal": (-89.9, 29.9, -87.1, 31.6), "ma_waquoit_2021": (-70.7, 41.5, -70.3, 41.8)}
    URL = CCAP_BLOB + "Refined_C-CAP_High-Resolution_Land_Cover_Classification/CONUS/{}_ccap_v2_hires_landcover.tif"
    CLASSES = ("2 impervious, 4 impervious under canopy, 5 open space developed, 6 cultivated, 7 pasture / hay, 8 grassland, 11 forest, 12 scrub / shrub, "
               "13-15 palustrine forested / scrub / emergent wetland, 16-18 estuarine forested / scrub / emergent wetland, 19 unconsolidated shore, "
               "20 bare land, 21 open water, 22-23 aquatic bed, 25 snow / ice")

    def __init__(self, year=2021):
        from tiler.core.dem_catalog import cog
        super().__init__("ccap_hires_2021", "ccap_refined", "C-CAP 1 m land cover", 1.0,
                         {"forest": [4, 11, 13, 16], "all_veg": [8, 12, 14, 15, 17, 18], "crops": [6, 7]},
                         {**CCAP_INFO, "what": f"NOAA C-CAP high resolution land cover v2 (2020/2021), 1 m, EPSG:5070, regional files cut in blocks "
                                               f"({self.CLASSES}; 0 outside)"}, year)
        self.blocks = [cog.CogBlocks(f"{self.name}_{r}", self.label, self.URL.format(r), 1.0, "", "", self.info, [box], block=8192,
                                     folder=self.folder, bytes_per_cell=0.1, empty=(0, 127)) for r, box in self.REGIONS.items()]

    def covers(self, lon, lat):
        return np.any([b.covers(lon, lat) for b in self.blocks], axis=0) if len(lon) else np.zeros(0, bool)

    def tiles(self, lon, lat, say=print):
        lon, lat = np.asarray(lon, float), np.asarray(lat, float)
        out, left = [], np.ones(len(lon), bool)
        for b in self.blocks:
            if not _in_boxes(lon[left], lat[left], b.boxes).any():
                continue
            mine = np.zeros(len(lon), bool)
            mine[left] = b.covers(lon[left], lat[left])
            if mine.any():
                out += b.tiles(lon[mine], lat[mine], say)
                left &= ~mine
        return out


class CcapHawaii(Provider):
    """NOAA C-CAP 2.4 m land cover of the main Hawaiian Islands, all classes, about 2005 and 2010/11: two zips a year, the Big Island (UTM 5N) and
    all the others (UTM 4N), a GeoTIFF in each. 0: the sea and outside."""
    URL = CCAP_BLOB + "Refined_C-CAP_High-Resolution_Land_Cover_Classification/Pacific/{}_ccap_hires_landcover_{}.zip"
    FILES = {2005: (("hi_hawaii_2005", "20150122"), ("hi_islands_north_2005", "20081119")),
             2010: (("hi_hawaii_2010", "20150120"), ("hi_islands_north_2011", "20240905"))}
    BOXES = ((-156.2, 18.8, -154.7, 20.4), (-160.4, 20.4, -155.8, 22.35))        # as in FILES; the channel between them is at 20.4 N

    def __init__(self, year=2010):
        super().__init__(f"ccap_hires_hi_{year}", "ccap_hawaii", f"C-CAP 2.4 m land cover Hawaii {year}", 2.4, Ccap2016(2016).roles,
                         {**CCAP_INFO, "what": f"NOAA C-CAP high resolution land cover, Hawaii {'2010/2011' if year == 2010 else year}, 2.4 m, one zip for "
                                               f"the Big Island and one for the other islands ({Ccap2016.CLASSES})",
                          "page": "https://coast.noaa.gov/digitalcoast/data/ccaphighres.html",
                          "cite": f"NOAA Office for Coastal Management. C-CAP High-Resolution Land Cover, Hawaii {'2010/2011' if year == 2010 else year}. "
                                  "https://coast.noaa.gov/digitalcoast/data/ccaphighres.html"}, year)

    def covers(self, lon, lat):
        return _in_boxes(lon, lat, self.BOXES)

    def tiles(self, lon, lat, say=print):
        urls = [at(self.URL.format(*f)) for f, box in zip(self.FILES[self.year], self.BOXES) if _in_boxes(lon, lat, [box]).any()]
        say(f"  {self.label}: {len(urls)} file{'s' * (len(urls) != 1)}")
        found = sizes(urls, say)
        return [Tile(f"{self.folder}{u.rsplit('/', 1)[1]}", u, found.get(u)) for u in urls]


class CcapLayer(Provider):
    """One of NOAA C-CAP's first 1 m layers, canopy (1 trees, 2 scrub / shrub) or open water (1): one COG per state (25 states, often only
    part of the state; Hawaii per county), fetched in blocks. 0 means both "none here" and "outside", so a point counts as covered where the
    layer has something within REACH_M (dem_catalog.cog). Not a provider of its own: canopy gives the forest role of a map whose provider is
    too coarse (plan()), water is an extra for the polygons (water_catalog)."""
    REACH_M = 3000.0

    def __init__(self, kind):
        from tiler.core.dem_catalog import cog
        super().__init__(f"ccap_{kind}", f"ccap_{kind}", f"C-CAP 1 m {kind}", 1.0, {"forest": [1]} if kind == "canopy" else {},
                         {**CCAP_INFO, "what": f"NOAA C-CAP high resolution {kind} layer v2 (2020-2022), 1 m, EPSG:5070, cut in blocks from one file per "
                                               f"state ({'1 trees, 2 scrub / shrub' if kind == 'canopy' else '1 open water'}; 0 none or outside)"}, 2021)
        self.kind = kind
        self.blocks = [(o, cog.CogBlocks(f"ccap_{kind}_{f['name']}", self.label, f[kind], 1.0, "", "", self.info, [tuple(o.bounds)], block=8192,
                                         folder=self.folder, bytes_per_cell=0.05, empty=(0,), reach_m=self.REACH_M))
                       for o, f in _fine_files("ccap_layers")]

    def _mine(self, lon, lat):
        import shapely
        lon, lat = np.asarray(lon, float), np.asarray(lat, float)
        for outline, b in self.blocks:
            inside = shapely.contains_xy(outline, lon, lat) if len(lon) else np.zeros(0, bool)
            if inside.any():
                hit = np.zeros(len(lon), bool)
                hit[inside] = b.covers(lon[inside], lat[inside])
                yield b, hit

    def covers(self, lon, lat):
        out = np.zeros(len(lon), bool)
        for _, hit in self._mine(lon, lat):
            out |= hit
        return out

    def tiles(self, lon, lat, say=print):
        out = []
        for b, hit in self._mine(lon, lat):
            if hit.any():
                out += b.tiles(np.asarray(lon)[hit], np.asarray(lat)[hit], say)
        return out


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
         "worldcover": (2020, 2021), "esri": (2017, 2018, 2019, 2020, 2021, 2022, 2023), "iowa_hrlc": (2009,),
         "chesapeake": (2013, 2017, 2021), "epa_region3": (2021,), "ccap_refined": (2021,), "ccap_2016": (2016,),
         "ccap_hawaii": (2005, 2010), "texas_10m": (2021,)}
MAKE = {"nlcd": AnnualNLCD, "nlcd_hawaii": AnnualNLCDHawaii, "nlcd_alaska": lambda y: NLCD(y, "AK"), "nrcan": NRCan, "worldcover": WorldCover,
        "esri": Esri, "iowa_hrlc": IowaHRLC, "chesapeake": Chesapeake, "epa_region3": EpaRegion3, "ccap_refined": CcapRefined, "ccap_2016": Ccap2016,
        "ccap_hawaii": CcapHawaii, "texas_10m": Texas10m}
AUTOMATIC = ("nlcd", "nlcd_hawaii", "nlcd_alaska", "nrcan", "worldcover")             # in this order; the last covers the world
FINE = ("iowa_hrlc", "chesapeake", "epa_region3", "ccap_refined", "ccap_2016", "ccap_hawaii", "texas_10m")    # automatic, before those, when the map's cell is finer than twice theirs (30 m): regional sources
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
            raise SystemExit(f"land cover year {year}: {which} has {', '.join(map(str, years[which]))}")
        return p
    keys = [k for k in AUTOMATIC if k in make]
    if fine_wanted(cell_m) and len(lon):
        fit = [p for k in FINE if k in make and (p := pick(k)) is not None and p.covers(lon, lat).mean() >= COVERED]
        if fit:                                     # the coarsest fine enough (cells at most half the map's), else the finest
            enough = [p for p in fit if p.cell_m <= cell_m / 2]
            return max(enough, key=lambda p: p.cell_m) if enough else min(fit, key=lambda p: p.cell_m)
    for key in keys[:-1]:
        p = pick(key)
        if p is not None and len(lon) and p.covers(lon, lat).mean() >= COVERED:
            return p
    if (p := pick(keys[-1])) is None:
        raise SystemExit(f"land cover year {year}: none of the land cover sources that cover this whole map has that year ({_years_text(keys)}); "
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
    tiles = [(p, t) for t in p.tiles(np.asarray(lon)[mine], np.asarray(lat)[mine], say)] if mine.any() else []
    warnings = [] if mine.all() else [f"{p.label} has no data at {100 * (1 - mine.mean()):.1f}% of the map's area points: no land cover there"]
    out = {"version": VERSION, "provider": p.name, "year": p.year, "roles": roles(p, crops_used), "sources": [p.about()], "warnings": warnings}
    if (forest := forest_layer(which, p, lon, lat, cell_m, catalogue)) is not None:
        say(f"  forest from {forest.label}: {p.label} is too coarse for this map")
        out["forest"] = {"source": forest.about(), "classes": forest.roles["forest"]}
        out["sources"].append(forest.about())                          # so its files count as listed, and it is cited
        tiles += [(forest, t) for t in forest.tiles(lon, lat, say)]
    out["tiles"] = [{"path": t.path, "url": t.url, "size": t.size, "source": s.name, **({"window": list(t.window)} if t.window else {})}
                    for s, t in tiles]
    return out


def forest_layer(which, p, lon, lat, cell_m, catalogue=None):
    """A finer layer for the forest role alone (C-CAP's 1 m canopy), when the provider is automatic, the map wants finer than the provider
    (cells at most half the map's) and the layer covers the map (COVERED of the points); else None. catalogue: tests give "ccap_canopy" there."""
    if which != "automatic" or not fine_wanted(cell_m) or p.cell_m <= cell_m / 2 or not len(lon):
        return None
    if catalogue is not None and "ccap_canopy" not in catalogue:
        return None
    layer = catalogue["ccap_canopy"](None) if catalogue is not None else CcapLayer("canopy")
    return layer if layer.cell_m < p.cell_m and layer.covers(lon, lat).mean() >= COVERED else None
