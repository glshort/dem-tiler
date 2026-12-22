"""A new project for an area of the user's own: a GeoPackage of land polygons (a circle somewhere in Iowa, an island, a county). No Qt in here.

The file is copied into the project folder (hand-made files live there) and is the land source; its own outline is the map's edge (BORDER_MARGIN_MM 0,
every piece kept). The projection comes from its extent (core/projection.py). Heights, land cover and lake and river polygons from the collect
stages; vegetation from the land cover, glaciers from Glacier Data if there are any near. No rivers drawn as lines or neighbouring
land, which have no source to come from (to add by hand)."""
import shutil
import sqlite3
from pathlib import Path

import geopandas as gpd
import shapely

from tiler.core import glacier_catalog, projection, templates
from tiler.core.dem_catalog import area_points
from tiler.ui.project import ProjectError

NAME = "Custom region"
FILTER = "GeoPackage (*.gpkg)"
POLYGONS = ("Polygon", "MultiPolygon", "Polygon Z", "MultiPolygon Z", "3D Polygon", "3D MultiPolygon")


def polygon_layers(path):
    """Names of the file's polygon layers; ProjectError if it has none or can't be read."""
    try:
        layers = gpd.list_layers(path)
    except Exception as e:                           # not a GeoPackage, or damaged
        raise ProjectError(f"{Path(path).name} can't be read: {e}")
    names = [n for n, kind in zip(layers.name, layers.geometry_type) if kind in POLYGONS]
    if not names:
        raise ProjectError(f"{Path(path).name} has no polygon layer")
    return names


def look(path):
    """(polygon layers, CRS setting for the map) of the file; ProjectError if it won't do."""
    layers = polygon_layers(path)
    try:
        bounds = projection.lonlat_bounds(gpd.pd.concat([gpd.read_file(path, layer=n) for n in layers]))
    except ValueError as e:
        raise ProjectError(f"{Path(path).name}: {e}")
    return layers, projection.suggest(bounds)


def has_glaciers(path, layers):
    """Are there glaciers in or near the file's land?"""
    land = gpd.pd.concat([gpd.read_file(path, layer=n) for n in layers])
    crs = projection.suggest(projection.lonlat_bounds(land))
    parts = [g for g in land.to_crs(crs).geometry if g is not None and not g.is_empty]
    if not parts:
        return False
    lon, lat = area_points(parts, crs, 3000.0, 1000.0, shapely.box(*shapely.total_bounds(parts)).buffer(2000))
    return glacier_catalog.any_ice(lon, lat)


def copy_gpkg(path, copy):
    """Copies a GeoPackage with what QGIS still holds in its -wal file while the layer is open (a plain file copy leaves that out)."""
    source = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
    try:
        target = sqlite3.connect(copy)
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()
    shutil.copystat(path, copy)


def graph(folder, path, print_mm, layers=None, crs=None):
    """The graph of a new project for the land in `path` (not saved), as a copy in the project folder. layers, crs: as look() gives them."""
    if layers is None:
        layers, crs = look(path)
    region = {"crs": f"EPSG:{crs}" if isinstance(crs, int) else crs, "source": Path(path).name,
              "layer": layers if len(layers) > 1 else layers[0]}          # not just the file's first layer, which may be another kind
    return templates.chain(folder, print_mm, region, border={"margin_mm": 0.0, "min_part_percent": 0.0},    # its outline is the edge, every piece kept
                           cover=["all_vegetation", "forest"], glacier_data={} if has_glaciers(path, layers) else None, water_data={})


def fill(folder, path, print_mm):
    """A new project in `folder` for the land in `path`, written, with a copy of the file."""
    layers, crs = look(path)
    made = graph(folder, path, print_mm, layers, crs)
    templates.save_new(made)
    try:
        copy_gpkg(path, made.folder / Path(path).name)
    except (OSError, sqlite3.Error) as e:
        raise ProjectError(f"{Path(path).name} can't be copied into the project: {e}")
    return made.folder
