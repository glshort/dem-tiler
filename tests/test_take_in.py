"""Files got by hand: taken into the shared sources folder when they are what the project's list asks for, as copies."""
import hashlib
import os
import time

import geopandas as gpd
from shapely.geometry import box

from tiler.core import fetch
from tiler.core.take_in import check_content, match, plain_name, take_in, unfinished


def listed(project, *entries):
    project.mkdir(parents=True, exist_ok=True)
    (project / "SOURCES.md").write_text("".join(entries), encoding="utf-8")


def entry(path, data=None, **more):
    lines = [f"## {path}", "- page: https://example.org/get-it"]
    if data is not None:
        lines += [f"- size: {len(data)}", f"- sha256: {hashlib.sha256(data).hexdigest()}"]
    return "\n".join(lines + [f"- {k}: {v}" for k, v in more.items()]) + "\n\n"


def test_names_browsers_give():
    assert plain_name("a (1).zip") == "a.zip" and plain_name("a (12).tar.gz") == "a.tar.gz" and plain_name("b (2)") == "b"
    assert plain_name("lpr_000b21a_e (3).zip") == "lpr_000b21a_e.zip" and plain_name("x.zip") == "x.zip"
    assert unfinished("a.zip.crdownload") and unfinished("Unconfirmed 123.crdownload") and unfinished("a.zip.part") and not unfinished("a.zip")


def test_taken_by_name_size_and_sha256(tmp_path, shared_sources):
    p, dl = tmp_path / "p", tmp_path / "Downloads"
    data = b"PK" + bytes(1000)
    listed(p, entry("outlines/canada/", manual="browsers only"), entry("outlines/canada/provinces.zip", data), entry("ice/glaciers.zip", manual="map export"))
    dl.mkdir()
    (dl / "provinces (1).zip").write_bytes(data[:-1] + b"x")          # same size, another file
    files = fetch.read(p)
    wanted = [f for ds in files for f in ds.files]
    assert match(dl / "provinces (1).zip", wanted) is None
    (dl / "provinces (1).zip").write_bytes(data)
    assert match(dl / "provinces (1).zip", wanted).path == "outlines/canada/provinces.zip"
    (dl / "renamed.bin").write_bytes(data)                            # another name, but the list's sha256: that is it
    assert match(dl / "renamed.bin", wanted).path == "outlines/canada/provinces.zip"

    taken, problems = take_in(p, [dl / "provinces (1).zip"], check=lambda path: "")
    assert taken == ["outlines/canada/provinces.zip"] and not problems
    assert (shared_sources / "outlines/canada/provinces.zip").read_bytes() == data and (dl / "provinces (1).zip").exists()     # copied, not moved
    taken, problems = take_in(p, [dl / "renamed.bin"], check=lambda path: "")
    assert not taken and problems == ["renamed.bin: not one of the files this project still needs"]


def test_without_sha256_only_what_came_after(tmp_path, shared_sources):
    p, dl = tmp_path / "p", tmp_path / "Downloads"
    listed(p, entry("ice/glaciers.zip", manual="map export"))
    dl.mkdir()
    old = dl / "glaciers.zip"
    old.write_bytes(b"old")
    os.utime(old, (time.time() - 3600,) * 2)
    taken, _ = take_in(p, [old], since=time.time() - 60, check=lambda path: "")      # watching: an old file of that name isn't it
    assert not taken
    taken, _ = take_in(p, [old], check=lambda path: "")                             # picked by the user: it is
    assert taken == ["ice/glaciers.zip"]
    assert "- sha256: " + hashlib.sha256(b"old").hexdigest() in (p / "SOURCES.md").read_text(encoding="utf-8")         # as a download would


def test_shapefile_brings_its_parts_and_is_checked(tmp_path, shared_sources):
    p, dl = tmp_path / "p", tmp_path / "Downloads"
    listed(p, entry("coast/", manual="map export"), *(entry(f"coast/c.{x}") for x in ("shp", "shx", "dbf", "prj")))
    dl.mkdir()
    gpd.GeoDataFrame(geometry=[box(0, 0, 1, 1)], crs="EPSG:4326").to_file(dl / "c.shp")
    taken, problems = take_in(p, [dl / "c.shp"])
    assert sorted(taken) == ["coast/c.dbf", "coast/c.prj", "coast/c.shp", "coast/c.shx"] and not problems
    assert check_content(shared_sources / "coast" / "c.shp") == ""

    listed(p, entry("broken.gpkg", manual="by hand"))
    (dl / "broken.gpkg").write_bytes(b"not a geopackage")
    taken, problems = take_in(p, [dl / "broken.gpkg"])
    assert not taken and problems[0].startswith("broken.gpkg: it can't be read") and not (shared_sources / "broken.gpkg").exists()
