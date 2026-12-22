"""GIMP's 2020 masks of Greenland (NSIDC-0714 v1.2): the files, their sizes and how to cite them. For the Greenland template and glacier_catalog."""

CELLS = [90, 30, 15]               # m: GIMP's sizes; 90 m is one file per mask, the others 36 tiles of 249.3 x 450 km
TILES = [f"tile{r}_{c}" for r in range(6) for c in range(6)]
NSIDC = "https://data.nsidc.earthdatacloud.nasa.gov/nsidc-cumulus-prod-protected/MEASURES/NSIDC-0714/1/2020/07/01"
OCEAN = "outlines/gimp_2020_ocean"
ICE = "ice/gimp_2020_ice"
# bytes as they came on 2026-12-18 (90 m) or as NASA's catalogue gives them for both masks together (30 m, 15 m)
BYTES = {90: {"Ocean": 4_233_888, "Ice": 5_026_072}, 30: 69_000_000, 15: 253_000_000}

GIMP_ABOUT = """- page: https://nsidc.org/data/nsidc-0714/versions/1 (2020 masks)
- what: MEaSUREs Greenland Ice Mapping Project (GIMP) {what} Mask, version 1.2, 2020 (Landsat 8, July to October 2020, digitized by hand), {cells} m
- used by: {used}; the node's Cell sizes pick the size
- licence: NASA data, free to use with citation
- login: NASA Earthdata
- cite: Howat, I. 2017. MEaSUREs Greenland Ice Mapping Project (GIMP) Land Ice and Ocean Classification Mask, Version 1. Boulder, Colorado USA. NASA National Snow and Ice Data Center Distributed Active Archive Center. https://doi.org/10.5067/B8X58MQBFUPA. And: Howat, I. M., A. Negrete, and B. E. Smith. 2014. The Greenland Ice Mapping Project (GIMP) land classification and surface elevation data sets, The Cryosphere. 8. 1509-1518. https://doi.org/10.5194/tc-8-1509-2014
- note: one folder per cell size (90m, 30m, 15m); a map downloads only the one its scale needs
"""


def folder(kind):
    """kind: Ocean or Ice."""
    return OCEAN if kind == "Ocean" else ICE


def file_name(kind, cell, tile=None):
    return f"Gimp{kind}Mask_{cell}m_2020_{tile + '_' if tile else ''}v1.2.tif"


def files(kind, cell):
    """Paths below the shared folder of one mask at one cell size."""
    return [f"{folder(kind)}/{cell}m/{file_name(kind, cell, t)}" for t in ([None] if cell == 90 else TILES)]


def url(path):
    return f"{NSIDC}/{path.rsplit('/', 1)[1]}"
