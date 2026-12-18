# Sources: Alaska

The files are the original downloads, kept as they came (packed ones too), in the repository's `sources` folder, which all projects share:
each file is there once, and only those listed here are used for this map. Everything made from them is in `interim` and can be made again;
your own files (hand edits, the tile grid `alaska_tiles.gpkg`) are in the project folder. Only this list is in git: the downloads are not.

Format, for people and for the tiler: each `## ` heading is a path in the `sources` folder (a folder ends in `/`, and gives what its files have in
common), followed by `- key: value` lines:
- `url`: direct download. `page`: where to find it by hand, what to look for there in brackets.
- `login`: an account is needed, or `manual`: another reason why a program can't download it. The tiler then says how to get it by hand.
- `size` (bytes) and `sha256`: to check a download; without them, the next download fills them in (`about`: bytes to expect until then). `varies`: why they may differ the next time; then they aren't checked.
- `downloaded`: date.
- `what`, `used by`, `licence`, `cite`, `note`: for people.

## elevation/arcticdem/arcticdem_mosaic_100m_v4.1.tar.gz
- url: https://data.pgc.umn.edu/elev/dem/setsm/ArcticDEM/mosaic/v4.1/100m/arcticdem_mosaic_100m_v4.1.tar.gz
- page: https://www.pgc.umn.edu/data/arcticdem/
- downloaded: 2026-12-14
- what: ArcticDEM mosaic v4.1, 100 m (heights above the ellipsoid)
- used by: DEM_SOURCES
- licence: free; acknowledge the Polar Geospatial Center as asked at https://www.pgc.umn.edu/guides/user-services/acknowledgement-policy/
- size: 13386270341
- sha256: 5421350eea94ae8fcfc2c98bf967f1be67ae2bfec85c531d6bab16953ec8464c

## outlines/alaska_coast/
- page: https://arcgis.dnr.alaska.gov/arcgis/rest/services/OpenData/Physical_AlaskaCoast/MapServer/0
- downloaded: 2026-12-01
- what: Alaska DNR coastline, "Alaska excluding small islands 1:63,360" (polygons)
- used by: LAND_SOURCE, and through it the outermost border
- manual: the map service has no file to download
- note: export layer 0 of the service as a shapefile of this name (in QGIS: Layer > Add ArcGIS REST Server Layer, then Export); the .xml and .cpg files that were saved with ours aren't needed

## outlines/alaska_coast/Alaska_excluding_small_islands.shp

## outlines/alaska_coast/Alaska_excluding_small_islands.shx

## outlines/alaska_coast/Alaska_excluding_small_islands.dbf

## outlines/alaska_coast/Alaska_excluding_small_islands.prj

## outlines/canada_provinces/lpr_000b21a_e.zip
- url: https://www12.statcan.gc.ca/census-recensement/2021/geo/sip-pis/boundary-limites/files-fichiers/lpr_000b21a_e.zip
- page: https://www12.statcan.gc.ca/census-recensement/2021/geo/sip-pis/boundary-limites/index2021-eng.cfm?year=21 (provinces/territories, digital boundary file, shapefile)
- what: Statistics Canada 2021 census, provinces and territories (digital boundary file)
- used by: UNMAPPED_SOURCE, with UNMAPPED_WHERE = "PRUID IN ('59', '60')" (British Columbia, Yukon)
- licence: Statistics Canada Open Licence
- downloaded: 2026-12-03
- manual: the site refuses scripted downloads
- size: 133730024
- sha256: d28bbb15d7b49e3d1828755a5f1b4ebcee699ad70efe8b0f1b902d29ebffd20b

## land_cover/nlcd_2016_alaska/NLCD_2016_Land_Cover_AK_20200724.zip
- url: https://www.mrlc.gov/downloads/sciweb1/shared/mrlc/data-bundles/NLCD_2016_Land_Cover_AK_20200724.zip
- page: https://www.mrlc.gov/data (NLCD 2016 Land Cover, Alaska)
- downloaded: 2026-12-14
- what: NLCD 2016 land cover, Alaska, 30 m
- used by: ALL_VEG_SOURCE, FOREST_SOURCE, CROPS_SOURCE
- licence: public domain (US government)
- size: 408811745
- sha256: af8bf2e25d795a587625dd8f1630a0d5ba50692ca5d0226b8c765e41f67e9f85

## ice/alaska_glaciers_2020/
- page: https://nsidc.org/data/g10040 (Glacier Covered Area for the State of Alaska, 1985-2020, v1)
- login: NASA Earthdata
- what: 2020 overall glacier covered area (AK_2020_overall_glacier_covered_area)
- used by: ICE_SOURCE
- cite: doi:10.7265/8esq-w553
- downloaded: 2026-12-14
- note: one shapefile, offered as separate files: all four are needed

## ice/alaska_glaciers_2020/AK_2020_overall_glacier_covered_area.shp
- size: 52101844
- sha256: 1cdc33738f34a3d31cfbb0a50dc31465f4dd1168366ee1c713fb3b2482348a8f

## ice/alaska_glaciers_2020/AK_2020_overall_glacier_covered_area.shx
- size: 114284
- sha256: 9a9e71d11603eeb0630565b552b837984eef6cf5abcae33e82700c34a8ab7992

## ice/alaska_glaciers_2020/AK_2020_overall_glacier_covered_area.dbf
- size: 13688609
- sha256: 828649e95cdc713558e5d61a224827f5d3cf90d58c7a98ca811e90776ad7c69f

## ice/alaska_glaciers_2020/AK_2020_overall_glacier_covered_area.prj
- size: 433
- sha256: 0f5829bc66b6e00ab5312f33557e28fb8d122265c315a738a2e70ada6aa2228b

## water/3dhp/3dhp_all_Alaska_20260112_GPKG.zip
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Hydrography/3DHP/Annual/GPKG/3dhp_all_GPKG_FY26_Alaska_20260112/3dhp_all_Alaska_20260112_GPKG.zip
- page: https://www.usgs.gov/3d-hydrography-program
- downloaded: 2026-12-14
- what: USGS 3D Hydrography Program (3DHP), Alaska, release 2026-01-12
- used by: WATER_SOURCE, layer hydro_3dhp_all_waterbody, WATER_WHERE = "featuretypelabel IN ('Lake', 'River')"
- licence: public domain (US government)
- size: 3399862311
- sha256: 876b2ede18ecf3aa7dc936d8c34c6f781efc7c6f928d2abe808f2fb46845247d
