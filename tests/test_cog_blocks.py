"""Sources that are one huge cloud-optimized GeoTIFF (dem_catalog/cog.py): only the blocks a map needs are fetched, exact pieces of the file, on a
grid every project shares, so a block that is there already is never fetched again. A server on this computer stands in for the real one."""
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from tiler.core import dem_catalog, fetch
from tiler.core.dem_catalog import BARE, SURFACE, Source, Tile, cog, nrcan

NODATA = -32767.0
URL = "https://example.org/dem/big.tif"


def big_cog(path):
    """1,000 x 800 cells of 30 m in Canada's Lambert projection (EPSG:3979), in tiles of 128 with coarser copies; data only in the west half."""
    a = (np.arange(800)[:, None] * 0.5 + np.arange(1000)[None, :] * 0.25).astype("float32")
    a[:, 500:] = NODATA
    profile = {"driver": "GTiff", "dtype": "float32", "count": 1, "width": 1000, "height": 800, "crs": "EPSG:3979", "nodata": NODATA,
               "transform": from_origin(-2_000_000, 2_000_000, 30, 30), "tiled": True, "blockxsize": 128, "blockysize": 128, "compress": "lzw"}
    with rasterio.open(path, "w", **profile) as d:
        d.write(a, 1)
        d.build_overviews([2, 4, 8, 16, 32])
    return a


def lonlat(x, y):
    from pyproj import Transformer
    return Transformer.from_crs("EPSG:3979", "EPSG:4326", always_xy=True).transform(np.asarray(x, float), np.asarray(y, float))


class Served:
    """The stand-in server, in a process of its own (see range_server.py)."""
    def __init__(self, folder):
        self.folder = folder
        self.process = subprocess.Popen([sys.executable, str(Path(__file__).with_name("range_server.py")), str(folder)], stdout=subprocess.PIPE, text=True)
        self.url = f"http://127.0.0.1:{self.process.stdout.readline().strip()}"

    @property
    def asked(self):
        """[(method, path, Range)] so far."""
        log = self.folder / "asked.log"
        return [tuple((line.split(" ", 2) + [""])[:3]) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    def clear(self):
        (self.folder / "asked.log").unlink(missing_ok=True)


@pytest.fixture
def big(tmp_path, monkeypatch):
    folder = tmp_path / "served"
    (folder / "example.org" / "dem").mkdir(parents=True)
    a = big_cog(folder / "example.org" / "dem" / "big.tif")
    served = Served(folder)
    monkeypatch.setenv(dem_catalog.STAND_IN, served.url)
    src = cog.CogBlocks("big", "Big", URL, 30.0, BARE, "", {}, [(-180, -90, 180, 90)], block=256)
    yield src, a, served
    served.process.kill()
    served.process.wait()


def test_blocks_where_there_is_data(big):
    src, a, served = big
    # points over the whole raster, 100 cells apart, and one far outside it
    cols, rows = np.meshgrid(np.arange(50, 1000, 100), np.arange(50, 800, 100))
    cols, rows = np.append(cols.ravel(), 10), np.append(rows.ravel(), 790)   # and one in the last, short row of blocks
    lon, lat = lonlat(-2_000_000 + cols * 30 + 15, 2_000_000 - rows * 30 - 15)
    lon, lat = np.append(lon, 0.0), np.append(lat, 0.0)
    has = src.covers(lon, lat)
    assert list(has) == list(cols < 500) + [False]                          # read from the coarse copy: the west half only
    tiles = src.tiles(lon[has], lat[has], say=lambda *a: None)
    assert [t.path for t in tiles] == [f"elevation/big/big_r{r:03d}_c{c:03d}.tif" for r in range(3) for c in range(2)] + ["elevation/big/big_r003_c000.tif"]
    assert tiles[-1].window == (0, 768, 256, 32)                            # cut short at the raster's edge
    assert dem_catalog.Source.covers(src, lon, lat).all()                   # (the plain rule would have said: everywhere)

    world = FakeWorld()
    plan = dem_catalog.plan((lon, lat), 40, BARE, catalogue=[src, world], say=lambda *a: None)
    assert [s["name"] for s in plan["sources"]] == ["big", "world"] and world.asked == int((~has).sum())      # the rest: the world source
    assert plan["tiles"][0]["window"] == [0, 0, 256, 256]
    assert all(t["url"] == URL for t in plan["tiles"][:7])


class FakeWorld(Source):
    def __init__(self):
        super().__init__("world", "world", 30.0, SURFACE, "", world=True)
        self.asked = 0

    def tiles(self, lon, lat, say=print):
        self.asked = len(lon)
        return [Tile("elevation/world/1.tif", "https://example.org/w", 1, (0, 0))]


def test_cut_exactly_and_never_twice(big, tmp_path):
    src, a, served = big
    root = tmp_path / "shared"
    window = (256, 512, 256, 256)
    f = fetch.File("elevation/big/big_r002_c001.tif", {"url": URL, "about": "1000", "window": ",".join(map(str, window))}, {})
    ds = fetch.Dataset("elevation/big/", {}, [f])
    assert fetch.Fetch(tmp_path, root, [ds], say=lambda *a: None).run() == {}
    with rasterio.open(root / f.path) as d:
        assert np.array_equal(d.read(1), a[512:768, 256:512]) and d.crs.to_epsg() == 3979 and d.nodata == NODATA
        assert d.transform == from_origin(-2_000_000 + 256 * 30, 2_000_000 - 512 * 30, 30, 30)
        tags = d.tags()
    assert tags["DEM_TILER_SOURCE"] == URL and tags["DEM_TILER_WINDOW"] == "256,512,256,256" and tags["DEM_TILER_VERSION"].startswith('"')
    assert not list(root.rglob("*.part"))
    gets = [r for method, _, r in served.asked if method == "GET"]
    assert gets and all(r.startswith("bytes=") and r.split("-")[1] for r in gets)     # pieces only, never the whole file

    served.clear()                                                          # another project needs the same block: it is there
    assert fetch.Fetch(tmp_path, root, [ds], say=lambda *a: None).run() == {} and not served.asked
    assert fetch.status(root, ds)["state"] == "current"


def test_stopped_leaves_nothing(big, tmp_path):
    import threading
    stop = threading.Event()
    stop.set()
    with pytest.raises(InterruptedError):
        cog.cut(URL, (0, 0, 256, 256), tmp_path / "x.tif.part", stopping=stop)


def test_mrdem_in_the_catalogue():
    mrdem, = nrcan.SOURCES
    names = [s.name for s in dem_catalog.sources()]
    assert names.index("nrcan_mrdem_30_dtm") < names.index("usgs_3dep_1arcsec")   # same cells: the one that knows where its data is first
    assert mrdem.kind == BARE and mrdem.cell_m == 30 and mrdem.folder == "elevation/nrcan_mrdem_30_dtm/"
    assert not mrdem.covers(np.array([10.0, -100.0]), np.array([50.0, 30.0])).any()   # outside Canada: no question to the server at all
