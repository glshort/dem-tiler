"""A projection for an area of any size anywhere, from its extent in degrees: north up in the middle, little stretched.

- Small (within about one UTM zone): that UTM zone, a standard EPSG code.
- Reaching near a pole, or across the equator: Lambert azimuthal equal-area, centred on the area.
- Else: Albers equal-area conic, standard parallels a sixth in from the top and bottom (as the US state template does)."""
import geopandas as gpd

UTM_SPAN_DEG = 6.0          # at most this wide (longitude) and twice this high: one UTM zone, give or take
UTM_LAT_LIMIT = 80.0        # UTM's own limits (polar areas use stereographic or azimuthal projections)
CONIC_LAT_LIMIT = 80.0      # a cone gets awkward close to a pole


def lonlat_bounds(gdf):
    """(west, south, east, north) of the features, in degrees; west < -180 where the area crosses 180 (as Alaska's in us_states.json)."""
    if gdf.crs is None:
        raise ValueError("it has no coordinate system: set one in QGIS (Layer Properties > Source) and save again")
    g = gdf.to_crs(4326).geometry
    g = g[g.notna() & ~g.is_empty]
    if g.empty:
        raise ValueError("it holds no shapes")
    x0, y0, x1, y1 = g.total_bounds
    if x1 - x0 > 180:                                       # maybe across 180: measured with the western longitudes moved east
        east = [(b[0] + 360 if b[2] < 0 else b[0], b[2] + 360 if b[2] < 0 else b[2]) for b in g.bounds.values]
        w, e = min(a for a, _ in east), max(b for _, b in east)
        if e - w < x1 - x0:
            x0, x1 = w - 360, e - 360
    return float(x0), float(y0), float(x1), float(y1)


def suggest(bounds):
    """A CRS setting (an EPSG number or a PROJ string) for an area of (west, south, east, north) degrees."""
    x0, y0, x1, y1 = bounds
    lon, lat = (x0 + x1) / 2, (y0 + y1) / 2
    lon = (lon + 180) % 360 - 180
    if x1 - x0 <= UTM_SPAN_DEG and y1 - y0 <= 2 * UTM_SPAN_DEG and -UTM_LAT_LIMIT < y0 and y1 < UTM_LAT_LIMIT:
        zone = min(60, int((lon + 180) // 6) + 1)
        return (32600 if lat >= 0 else 32700) + zone
    if y1 > CONIC_LAT_LIMIT or y0 < -CONIC_LAT_LIMIT or (y0 < 0 < y1):
        return f"+proj=laea +lat_0={lat:.2f} +lon_0={lon:.2f} +datum=WGS84 +units=m +no_defs"
    sixth = (y1 - y0) / 6
    return (f"+proj=aea +lat_1={y0 + sixth:.2f} +lat_2={y1 - sixth:.2f} +lat_0={lat:.2f} +lon_0={lon:.2f} "
            f"+datum=WGS84 +units=m +no_defs")


def centred(lat, lon):
    """One centred on a point, as a CRS setting: north is straight up there and to its north and south, and little is stretched around it. Lambert
    azimuthal equal-area: the same recipe anywhere (poles, equator) and for a map of any size."""
    return f"+proj=laea +lat_0={lat:.4f} +lon_0={lon:.4f} +datum=WGS84 +units=m +no_defs"


def for_file(path, layer=None):
    """suggest() for the features of a vector file."""
    return suggest(lonlat_bounds(gpd.read_file(path, layer=layer)))
