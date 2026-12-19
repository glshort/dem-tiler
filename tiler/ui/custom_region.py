"""A new project for an area of the user's own: a GeoPackage of land polygons (a circle somewhere in Iowa, an island, a county). No Qt in here.

The file is copied into the project folder (hand-made files live there) and is the land source; its own outline is the map's edge (BORDER_MARGIN_MM 0,
every piece kept). The projection comes from its extent (core/projection.py). Heights, land cover and lake and river polygons from the collect
stages; vegetation from the land cover. No glaciers, rivers drawn as lines or neighbouring land, which have no source to come from (to add by hand)."""
import shutil
import sqlite3
from pathlib import Path

import geopandas as gpd

from tiler.core import projection
from tiler.ui.project import ProjectError

NAME = "Custom region"
FILTER = "GeoPackage (*.gpkg)"
POLYGONS = ("Polygon", "MultiPolygon", "Polygon Z", "MultiPolygon Z", "3D Polygon", "3D MultiPolygon")
STAGES = ("all_veg", "forest", "water")              # from the land cover and the water the collect stages find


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


def fill(project, path, print_mm):
    """Set up a new, empty project for the land in `path`, and save it."""
    layers, crs = look(path)
    copy = project.folder / Path(path).name
    try:
        copy_gpkg(path, copy)
    except (OSError, sqlite3.Error) as e:
        raise ProjectError(f"{Path(path).name} can't be copied into the project: {e}")
    for stage in STAGES:
        project.add_stage(stage)
    project.set("CRS", crs)
    project.set("PRINT_SIZE_MM", float(print_mm))

    def prep(section, **values):
        for key, value in values.items():
            project.set(key, value, "prep", section)
    prep("info", REGION_TEMPLATE=NAME)                         # REGION empty = the project's name
    prep("outer_border", BORDER_MARGIN_MM=0.0, BORDER_MIN_PART_PERCENT=0.0)     # the file's outline is the edge, every piece of it kept
    prep("land_mask", LAND_SOURCE=project.to_setting(copy))
    prep("land_mask", LAND_SOURCE_LAYER=layers if len(layers) > 1 else layers[0])     # not just the file's first layer, which may be another kind
    project.save()
