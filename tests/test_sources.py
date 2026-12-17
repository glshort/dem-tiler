"""Source data as it is handed out around the world: heights in folders of tiles, rivers as lines, rivers cut into pieces, packed downloads."""
import subprocess
import sys
import tarfile
import time
import zipfile

import geopandas as gpd
import numpy as np
import pytest
import rasterio
import shapely
from rasterio.transform import from_origin
from rasterio.warp import Resampling, calculate_default_transform, reproject
from shapely.geometry import LineString, Point, box

from synthetic import CENTRE, CRS, ROOT, make_project
from test_fetch import server  # noqa: F401  (a fixture)
from test_pipeline import run
from tiler.core import prep_inputs as prep_core
from tiler.core.dem_sources import files_in


def set_line(prep, key, value):
    lines = [f"{key} = {value}" if ln.startswith(f"{key} =") else ln for ln in prep.read_text(encoding="utf-8").splitlines()]
    prep.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write(path, a, like, transform, crs=None, **profile):
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(path, "w", **{"driver": "GTiff", "dtype": a.dtype.name, "count": 1, "width": a.shape[1], "height": a.shape[0], "crs": crs or like.crs,
                                     "transform": transform, "nodata": like.nodata, **profile}) as dst:
        dst.write(a, 1)


def cut_into_tiles(source, folder, size, overlap=0, rows=None):
    with rasterio.open(source) as src:
        a = src.read(1)
        for r in range(0, src.height, size):
            for c in range(0, src.width, size):
                if rows is None or rows(r):
                    part = a[r:r + size + overlap, c:c + size + overlap]
                    write(folder / f"row{r}" / f"t_{r}_{c}.tif", part, src, src.window_transform(((r, r + 1), (c, c + 1))))


def dem(folder):
    with rasterio.open(folder / "interim" / "dem.tif") as src:
        return src.read(1)


@pytest.mark.parametrize("overlap", [0, 6])
def test_a_folder_of_tiles_is_like_one_raster(tmp_path, overlap):
    """Not one cell differs from the DEM made of the uncut raster: no seams. Masks and error layers among the tiles are left out."""
    _, prep = make_project(tmp_path)
    run("tiler.core.prep_inputs", prep)
    whole = dem(tmp_path)
    tiles = tmp_path / "tiles_in"
    cut_into_tiles(tmp_path / "dem_source.tif", tiles, 137, overlap)                # cuts that don't match the cells of the print
    with rasterio.open(tmp_path / "dem_source.tif") as src:
        write(tiles / "zz_mask.tif", np.full((src.height, src.width), 200, dtype="uint8"), src, src.transform, nodata=None)
        write(tiles / "zz_HEM.tif", np.full((src.height, src.width), 5000, dtype="float32"), src, src.transform)
        write(tiles / "far.tif", np.full((50, 50), 5000, dtype="float32"), src, from_origin(900_000, 900_000, 100, 100))
    set_line(prep, "DEM_SOURCES", '["tiles_in"]')
    out = run("tiler.core.prep_inputs", prep)
    assert np.array_equal(dem(tmp_path), whole)
    assert "are not" in out and "left out 2 that hold no heights" in out
    assert "DEM: up to date" in run("tiler.core.prep_inputs", prep)
    (tiles / "far.tif").unlink()                                                    # another set of files: done again
    assert "DEM: up to date" not in run("tiler.core.prep_inputs", prep)


def test_tiles_in_several_projections(tmp_path):
    """Half of the map in degrees, half in metres, as at the edge of a UTM zone: together they cover everything."""
    _, prep = make_project(tmp_path)
    run("tiler.core.prep_inputs", prep)
    whole, tiles = dem(tmp_path), tmp_path / "tiles_in"
    cut_into_tiles(tmp_path / "dem_source.tif", tiles, 150, rows=lambda r: r < 300)
    with rasterio.open(tmp_path / "dem_source.tif") as src:
        tr, w, h = calculate_default_transform(src.crs, "EPSG:4326", src.width, src.height, *src.bounds)
        a = np.full((h, w), src.nodata, dtype="float32")
        reproject(src.read(1), a, src_transform=src.transform, src_crs=src.crs, src_nodata=src.nodata, dst_transform=tr, dst_crs="EPSG:4326",
                  dst_nodata=src.nodata, resampling=Resampling.bilinear)
        for c in range(0, w, 200):
            write(tiles / f"degrees_{c}.tif", a[:, c:c + 200], src, tr @ tr.translation(c, 0), crs="EPSG:4326")
    set_line(prep, "DEM_SOURCES", '["tiles_in"]')
    run("tiler.core.prep_inputs", prep)
    new = dem(tmp_path)
    assert np.array_equal(new == -9999, whole == -9999) and np.abs(new - whole).max() < 60


def test_folders_shared_with_other_projects(tmp_path):
    """A project's tiles lie among those of others: the result is the same as without them, and they don't put it out of date when they come."""
    _, prep = make_project(tmp_path, variant="veg")
    shared = tmp_path / "sources"
    for source, name in (("dem_source.tif", "heights"), ("land_cover.tif", "cover")):
        cut_into_tiles(tmp_path / source, shared / name, 150)
    files = sorted(f.relative_to(shared).as_posix() for f in shared.rglob("*.tif"))
    (tmp_path / "SOURCES.md").write_text("".join(f"## {f}\n\n" for f in ["heights/", "cover/", *files]), encoding="utf-8")
    set_line(prep, "DEM_SOURCES", '["sources/heights"]')
    for key in ("ALL_VEG_SOURCE", "FOREST_SOURCE"):
        set_line(prep, key, '"sources/cover"')
    run("tiler.core.prep_inputs", prep)
    before = dem(tmp_path)
    for name in ("heights", "cover"):
        (shared / name / "another.tif").write_bytes(next((shared / name).rglob("*.tif")).read_bytes())
    again = run("tiler.core.prep_inputs", prep, "--status")
    assert "out of date" not in again, again
    out = run("tiler.core.prep_inputs", prep, "--force")
    assert out.count("1 more in this folder aren't in this project's SOURCES.md") >= 2, out
    assert np.array_equal(dem(tmp_path), before)
    (shared / files[0]).unlink()
    assert "can't be downloaded by a program" in run("tiler.core.prep_inputs", prep, "--status")


def test_stages_download_what_they_need(tmp_path, server):
    """A tile on the list that isn't there: --status says it is to be downloaded and touches nothing; running the stage gets it, and the result is
    the same as with all tiles there from the start."""
    _, prep = make_project(tmp_path)
    shared = tmp_path / "sources"
    cut_into_tiles(tmp_path / "dem_source.tif", shared / "heights", 150)
    files = sorted(f.relative_to(shared).as_posix() for f in shared.rglob("*.tif"))
    set_line(prep, "DEM_SOURCES", '["sources/heights"]')
    run("tiler.core.prep_inputs", prep)
    before = dem(tmp_path)

    gone = shared / files[1]
    server.files["/" + files[1]] = gone.read_bytes()
    gone.unlink()
    (tmp_path / "SOURCES.md").write_text("## heights/\n\n" + "".join(f"## {f}\n" + (f"- url: {server.url}/{f}\n" if f == files[1] else "") + "\n"
                                                                      for f in files), encoding="utf-8")
    status = run("tiler.core.prep_inputs", prep, "--status")
    assert "DEM: out of date, 1 file to download" in status, status
    assert not gone.exists() and not server.asked
    out = run("tiler.core.prep_inputs", prep, "--only", "dem")
    assert "DEM_SOURCES: downloading 1 file" in out and gone.exists(), out
    assert np.array_equal(dem(tmp_path), before)
    assert f"- sha256: " in (tmp_path / "SOURCES.md").read_text(encoding="utf-8")          # written down for the next time

    other = shared / files[2]                              # one that can't come: the stage stops and says why
    server.files.pop("/" + files[2], None)
    other.unlink()
    (tmp_path / "SOURCES.md").write_text((tmp_path / "SOURCES.md").read_text(encoding="utf-8").replace(f"## {files[2]}\n", f"## {files[2]}\n- url: {server.url}/{files[2]}\n"),
                                         encoding="utf-8")
    r = subprocess.run([sys.executable, "-m", "tiler.core.prep_inputs", str(prep), "--only", "dem"], cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    assert r.returncode != 0 and "the download failed" in r.stdout + r.stderr and "404" in r.stdout + r.stderr, r.stdout + r.stderr


def test_folders_without_heights(tmp_path):
    (tmp_path / "a.7z").write_bytes(b"")
    with pytest.raises(SystemExit, match="unpack them first"):
        files_in(tmp_path)
    (tmp_path / "a.7z").unlink()
    (tmp_path / "grid").mkdir()
    for name in ("b.tif", "A.hgt", "b.tif.aux.xml", "index.vrt", "grid/w001001.adf", "grid/hdr.adf"):
        (tmp_path / name).write_bytes(b"")
    assert [f.replace("\\", "/").split("/")[-1] for f in files_in(tmp_path)] == ["A.hgt", "b.tif", "w001001.adf"]


def test_rivers_drawn_as_lines(tmp_path):
    """A river with a tributary, in pieces, runs into the sea; a short brook by itself is left out. No lake file at all."""
    _, prep = make_project(tmp_path, variant="veg")
    cx, cy = CENTRE
    rivers = [LineString([(cx - 5_000, cy), (cx, cy)]), LineString([(cx, cy), (cx + 15_000, cy)]), LineString([(cx, cy + 600), (cx, cy)]),
              LineString([(cx, cy - 6_000), (cx + 300, cy - 6_000)]), LineString([(cx - 4_000, cy + 5_000), (cx + 4_000, cy + 5_000)])]
    gpd.GeoDataFrame({"ORD": [5, 5, 3, 5, 1]}, geometry=rivers, crs=CRS).to_crs(4326).to_file(tmp_path / "rivers.gpkg")
    set_line(prep, "WATER_SOURCE", '""\nWATER_LINES_SOURCE = "rivers.gpkg"\nWATER_LINES_WHERE = "ORD >= 3"\nWATER_LINES_WIDTH_M = 200.0')
    C = prep_core.load_config(prep)
    assert 1_000 < C["WATER_LINES_MIN_LENGTH_M"] < 5_000
    out = run("tiler.core.prep_inputs", prep, "--only", "land_mask,water")
    water = gpd.read_file(tmp_path / "interim" / "water_mask.gpkg").union_all()
    assert "river lines" in out and water.geom_type == "Polygon"                                     # the brook and the small river are not there
    assert water.intersection(box(cx + 4_000, cy - 900, cx + 4_001, cy + 900)).area == pytest.approx(200, rel=0.01)
    assert water.contains(shapely.Point(cx, cy + 500)) and water.bounds[2] >= cx + 10_990             # the tributary; up to the shore
    assert "Surface water: up to date" in run("tiler.core.prep_inputs", prep, "--only", "water")


def test_polygons_that_belong_together(tmp_path, capsys):
    """The smallest size counts for a whole river, not for the pieces it is cut into; lines among polygons are reported."""
    path = tmp_path / "w.gpkg"
    squares = [box(i * 2_000, 0, i * 2_000 + 1_000, 1_000) for i in range(5)]
    gpd.GeoDataFrame({"name": ["Big", "Big", "Big", None, None]}, geometry=squares, crs=CRS).to_file(path)
    assert prep_core.read_union(path, CRS, min_km2=2.5)[1] == 0
    assert prep_core.read_union(path, CRS, min_km2=2.5, join_by="name")[1] == 3
    with pytest.raises(SystemExit, match="has no attribute 'river'.*name"):
        prep_core.read_union(path, CRS, min_km2=2.5, join_by="river")
    gpd.GeoDataFrame(geometry=[LineString([(0, 0), (9, 9)])], crs=CRS).to_file(path)
    prep_core.read_union(path, CRS)
    assert "1 lines in w.gpkg are not used" in capsys.readouterr().out


def packed(path, files, inner=""):
    """A zip, or a tar.gz, of these files, in a folder `inner` inside it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.name.endswith(".zip"):
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for f in files:
                z.write(f, f"{inner}{f.name}")
    else:
        with tarfile.open(path, "w:gz") as tar:
            for f in files:
                tar.add(f, f"{inner}{f.name}")


def test_packed_downloads_give_the_same_results(tmp_path):
    """Every source packed as it might come: the results are the same, unpacked once; a changed download is noticed."""
    _, prep = make_project(tmp_path, variant="veg")
    run("tiler.core.prep_inputs", prep)
    interim = tmp_path / "interim"
    before = {n: gpd.read_file(interim / f"{n}_mask.gpkg").union_all() for n in ("land", "all_veg", "forest", "ice", "water")}
    whole = dem(tmp_path)
    src = tmp_path / "sources"
    packed(src / "land.zip", [tmp_path / "land_source.gpkg"], "land/")
    packed(src / "lakes.zip", [tmp_path / "lakes.gpkg", tmp_path / "glaciers.gpkg"])
    packed(src / "heights.tar.gz", [tmp_path / "dem_source.tif"], "dem/")
    tiles = tmp_path / "cover_tiles"
    cut_into_tiles(tmp_path / "land_cover.tif", tiles, 70)                           # land cover in tiles, the tiles packed one by one
    for i, f in enumerate(sorted(tiles.rglob("*.tif"))):
        packed(src / "cover" / f"part{i}.zip", [f])
    set_line(prep, "LAND_SOURCE", '"sources/land.zip"')                               # the one vector file in it
    set_line(prep, "WATER_SOURCE", '"sources/lakes.zip/lakes.gpkg"')                  # two in it: named
    set_line(prep, "ICE_SOURCE", '"sources/lakes.zip/glaciers.gpkg"')
    set_line(prep, "DEM_SOURCES", '["sources/heights.tar.gz"]')
    for key in ("ALL_VEG_SOURCE", "FOREST_SOURCE"):
        set_line(prep, key, '"sources/cover"')
    for f in (tmp_path / "land_source.gpkg", tmp_path / "lakes.gpkg", tmp_path / "glaciers.gpkg", tmp_path / "dem_source.tif", tmp_path / "land_cover.tif"):
        f.unlink()
    out = run("tiler.core.prep_inputs", prep, "--force")
    assert out.count("unpacking") == 3 + len(list((src / "cover").iterdir())), out
    assert np.array_equal(dem(tmp_path), whole)
    for n, g in before.items():
        assert gpd.read_file(interim / f"{n}_mask.gpkg").union_all().symmetric_difference(g).area < 1, n
    again = run("tiler.core.prep_inputs", prep)
    assert "unpacking" not in again and "out of date" not in run("tiler.core.prep_inputs", prep, "--status")
    packed(src / "land.zip", [tmp_path / "interim" / "land_mask.gpkg"], "land/")    # a new download
    status = run("tiler.core.prep_inputs", prep, "--status")
    assert "Land mask: out of date" in status, status


UNPACK = "import sys; from tiler.core.sources import unpack; print(unpack(sys.argv[1], sys.argv[2]), flush=True)"


def unpacker(path, folder):
    return subprocess.Popen([sys.executable, "-c", UNPACK, str(path), str(folder)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def big_zip(path, n=400):
    data = np.random.default_rng(0).integers(0, 255, 300_000, dtype="uint8").tobytes()
    with zipfile.ZipFile(path, "w") as z:
        for i in range(n):
            z.writestr(f"f{i}.bin", data)
    return {f"f{i}.bin": len(data) for i in range(n)}


def test_stages_that_need_the_same_packed_file_at_once(tmp_path):
    """One unpacks, the others wait for it; nothing is missing afterwards."""
    files = big_zip(tmp_path / "x.zip")
    runs = [unpacker(tmp_path / "x.zip", tmp_path / "unpacked") for _ in range(4)]
    outs = [(*p.communicate(timeout=120), p.returncode) for p in runs]
    assert all(code == 0 for *_, code in outs), outs
    assert "".join(o for o, *_ in outs).count("  unpacking x.zip") == 1, outs
    assert {f.name: f.stat().st_size for f in (tmp_path / "unpacked" / "x.zip").iterdir()} == files


def test_stopped_while_unpacking(tmp_path):
    """Its lock goes with it, and what it left half done is done again."""
    files = big_zip(tmp_path / "x.zip", 2_000)
    part = tmp_path / "unpacked" / "x.zip.part"
    p = unpacker(tmp_path / "x.zip", tmp_path / "unpacked")
    end = time.monotonic() + 60
    while not (part / "f0.bin").exists() and time.monotonic() < end:
        time.sleep(0.005)
    p.kill()
    p.communicate()
    assert part.exists()
    p = unpacker(tmp_path / "x.zip", tmp_path / "unpacked")
    out, err = p.communicate(timeout=120)
    assert p.returncode == 0, err
    assert not part.exists() and {f.name: f.stat().st_size for f in (tmp_path / "unpacked" / "x.zip").iterdir()} == files


def test_packed_file_with_several_choices(tmp_path):
    a, b = tmp_path / "a.gpkg", tmp_path / "b.gpkg"
    for f in (a, b):
        gpd.GeoDataFrame(geometry=[box(0, 0, 1, 1)], crs=CRS).to_file(f)
    packed(tmp_path / "x.zip", [a, b])
    from tiler.core.sources import local
    with pytest.raises(SystemExit, match="holds 2 files.*x.zip/a.gpkg"):
        local(tmp_path / "x.zip", tmp_path / "unpacked")
    assert local(tmp_path / "x.zip" / "b.gpkg", tmp_path / "unpacked").endswith("b.gpkg")
    with pytest.raises(SystemExit, match="holds no c.gpkg"):
        local(tmp_path / "x.zip" / "c.gpkg", tmp_path / "unpacked")


def test_area_of_a_bigger_file_is_the_border(tmp_path):
    """A map without a coast: one area picked out of a file of several (LAND_WHERE) is the border itself (OCEAN_MARGIN_MM = 0)."""
    from test_pipeline import load_config
    cfg, prep = make_project(tmp_path, overrides={"paths": {"OCEAN_PATH": "interim/ocean_border.gpkg", "OVERHANG_PATH": "interim/ocean_border.gpkg"}})
    cx, cy = CENTRE
    area, other = Point(cx, cy).buffer(11_000), box(cx + 11_000, cy - 5_000, cx + 30_000, cy + 5_000)
    gpd.GeoDataFrame({"code": ["IA", "NE"]}, geometry=[area, other], crs=CRS).to_crs(4326).to_file(tmp_path / "land_source.gpkg")
    set_line(prep, "LAND_SOURCE", '"land_source.gpkg"\nLAND_WHERE = "code = \'IA\'"')
    prep.write_text(prep.read_text(encoding="utf-8") + "\n[ocean_border]\nOCEAN_MARGIN_MM = 0\nOCEAN_CLOSE_GAPS_MM = 55.0\nOCEAN_SMOOTH_MM = 5.0\n"
                    "OCEAN_SMOOTH_PASSES = 4\nOCEAN_STRAIGHT_MIN_MM = 60.0\nOCEAN_MIN_PART_PERCENT = 5.0\n", encoding="utf-8")
    out = run("tiler.core.prep_inputs", prep)
    border = gpd.read_file(tmp_path / "interim" / "ocean_border.gpkg").union_all()
    land = gpd.read_file(tmp_path / "interim" / "land_mask.gpkg").union_all()
    assert "the land's own outline" in out and border.symmetric_difference(area).area < 1e-3 * area.area
    assert land.symmetric_difference(border).area < 1
    x0, _, x1, _ = border.bounds
    assert (x1 - x0) / load_config(cfg).MM_TO_M == pytest.approx(80)               # all of the print size: no margin
    assert "Land mask: up to date" in run("tiler.core.prep_inputs", prep)


def test_several_layers(tmp_path):
    """Lakes in one layer, rivers in another (as in NHD): both are read, with one filter for the two."""
    path = tmp_path / "nhd.gpkg"
    gpd.GeoDataFrame({"FType": [390, 466]}, geometry=[box(0, 0, 1_000, 1_000), box(5_000, 0, 6_000, 1_000)], crs=CRS).to_file(path, layer="Waterbody")
    gpd.GeoDataFrame({"FType": [460]}, geometry=[box(2_000, 0, 3_000, 1_000)], crs=CRS).to_file(path, layer="Area")
    g, n = prep_core.read_union(path, CRS, ["Waterbody", "Area"], "FType IN (390, 460)")
    assert n == 2 and g.area == pytest.approx(2e6)
