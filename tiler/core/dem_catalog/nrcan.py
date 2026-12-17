"""Natural Resources Canada's Medium Resolution DEM (MRDEM), 30 m, bare ground (DTM), heights above CGVD2013, all of Canada in ONE cloud-optimized
GeoTIFF of about 84 GB (EPSG:3979) on Amazon, no login. Fetched in blocks (see cog.py), never whole.

Its surface model (mrdem-30-dsm.tif, the same size) is left out: Copernicus GLO-30 covers the world at the same 30 m, and comes first."""
from tiler.core.dem_catalog import BARE
from tiler.core.dem_catalog.cog import CogBlocks

BUCKET = "https://canelevation-dem.s3.ca-central-1.amazonaws.com/mrdem-30"
CANADA = [(-141.1, 41.6, -52.5, 83.2)]               # west, south, east, north: roughly, the file itself says where it has data
INFO = {"page": "https://open.canada.ca (search for: Medium Resolution Digital Elevation Model, MRDEM)",
        "licence": "Open Government Licence - Canada",
        "cite": "Contains information licensed under the Open Government Licence - Canada. Natural Resources Canada, Medium Resolution Digital "
                "Elevation Model (MRDEM)"}

SOURCES = [CogBlocks("nrcan_mrdem_30_dtm", "NRCan MRDEM 30 m", f"{BUCKET}/mrdem-30-dtm.tif", 30.0, BARE, "CGVD2013",
                     {**INFO, "what": "NRCan MRDEM, 30 m, bare ground (DTM), heights above CGVD2013; blocks of 4,096 x 4,096 cells cut out of the one "
                                      "file for all of Canada, values as they are there"}, CANADA)]
