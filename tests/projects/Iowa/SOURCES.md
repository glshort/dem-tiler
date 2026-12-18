# Sources: Iowa

The files are the original downloads, kept as they came (packed ones too), in the repository's `sources` folder, which all projects share:
each file is there once, and only those listed here are used for this map. Everything made from them is in `interim` and can be made again;
your own files (hand edits) are in the project folder. Only this list is in git: the downloads are not.

Format, for people and for the tiler: each `## ` heading is a path in the `sources` folder (a folder ends in `/`, and gives what its files have in
common), followed by `- key: value` lines:
- `url`: direct download. `page`: where to find it by hand, what to look for there in brackets.
- `login`: an account is needed, or `manual`: another reason why a program can't download it. The tiler then says how to get it by hand.
- `size` (bytes) and `sha256`: to check a download; without them, the next download fills them in (`about`: bytes to expect until then). `varies`: why they may differ the next time; then they aren't checked.
- `downloaded`: date.
- `what`, `used by`, `licence`, `cite`, `note`: for people.

## outlines/us_states/cb_2023_us_state_500k.zip
- url: https://www2.census.gov/geo/tiger/GENZ2023/shp/cb_2023_us_state_500k.zip
- page: https://www.census.gov/geographies/mapping-files/time-series/geo/cartographic-boundary.html
- downloaded: 2026-12-14
- what: US Census Bureau cartographic boundary file: states, 1:500,000, 2023
- used by: LAND_SOURCE, with LAND_WHERE = "STUSPS = 'IA'"; the outermost border is its outline (BORDER_MARGIN_MM = 0)
- licence: public domain (US government)
- size: 3249332
- sha256: 4a9b4f5cf993cd23738ac49b58fbb556f1f097fcf5e404a9dc10348dd41f7432

## elevation/usgs_3dep_1arcsec/
- page: https://apps.nationalmap.gov/downloader/ (Elevation Products (3DEP), 1 arc-second DEM, current)
- downloaded: 2026-12-14
- what: USGS 3DEP 1 arc-second DEM (about 30 m), 1 x 1 degree tiles n41-n44, w091-w097
- used by: DEM_SOURCES
- licence: public domain (US government)

## elevation/usgs_3dep_1arcsec/USGS_1_n41w091.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n41w091/USGS_1_n41w091.tif
- size: 54883333
- sha256: c4fcb6faf1190f7cafe209d343567294e66bac8bbb406bc2255f5555e3c7d7f5

## elevation/usgs_3dep_1arcsec/USGS_1_n41w092.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n41w092/USGS_1_n41w092.tif
- size: 55328981
- sha256: 7135c743bebd5dd820947246d7805c26df6f44c8573d02923b02744347677691

## elevation/usgs_3dep_1arcsec/USGS_1_n41w093.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n41w093/USGS_1_n41w093.tif
- size: 55953001
- sha256: 321811be652ce873c700a6e8e3b8c5948ab2b188d617cbca048588ca0428dabf

## elevation/usgs_3dep_1arcsec/USGS_1_n41w094.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n41w094/USGS_1_n41w094.tif
- size: 55119967
- sha256: ed0d6072d6a3684ba413b7ce6cfdf23b7f2e17d5497d6d511fcb2cd1acbde4c2

## elevation/usgs_3dep_1arcsec/USGS_1_n41w095.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n41w095/USGS_1_n41w095.tif
- size: 54888731
- sha256: 97ae13ef9fc90266b0753ec0a0be9e474563469a54268ff94c8a11e532976ac5

## elevation/usgs_3dep_1arcsec/USGS_1_n41w096.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n41w096/USGS_1_n41w096.tif
- size: 53625995
- sha256: 32fccd388e0a75509f6246068b29a5012cffa5dbbe0de9f62c15c7ecee65e2d4

## elevation/usgs_3dep_1arcsec/USGS_1_n41w097.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n41w097/USGS_1_n41w097.tif
- size: 53927582
- sha256: 7c8a96661971ca8c53f2738511d25f0d1e1eea0ad09eb26a7700866addf86dd3

## elevation/usgs_3dep_1arcsec/USGS_1_n42w091.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n42w091/USGS_1_n42w091.tif
- size: 54578663
- sha256: 5dc8c88b3b387ea618fc5943c7abbadc3636a13bd67229a115db19831bfe1f43

## elevation/usgs_3dep_1arcsec/USGS_1_n42w092.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n42w092/USGS_1_n42w092.tif
- size: 54994922
- sha256: b64fb6c2940e1ced43645b276eddb547d71cdfc8d671505bf00c00c20eac9260

## elevation/usgs_3dep_1arcsec/USGS_1_n42w093.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n42w093/USGS_1_n42w093.tif
- size: 55424589
- sha256: ba7a8995b670847d7c5be4e7922b53808c9b03b036cc7cb2035764866fd15245

## elevation/usgs_3dep_1arcsec/USGS_1_n42w094.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n42w094/USGS_1_n42w094.tif
- size: 54145747
- sha256: bbaf46277c7f7871e428d41e9fdaee097646a8f753ef43a1a851ab49da88c9ce

## elevation/usgs_3dep_1arcsec/USGS_1_n42w095.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n42w095/USGS_1_n42w095.tif
- size: 54474966
- sha256: 2f36089adafa9b628e9cc456b4a3448fc45dc98c24da0a44ac7fe287481e2769

## elevation/usgs_3dep_1arcsec/USGS_1_n42w096.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n42w096/USGS_1_n42w096.tif
- size: 54784489
- sha256: cb02c0e312bced3e89a98218a14c781be84eec1b5709332cf3c90acd1e24937d

## elevation/usgs_3dep_1arcsec/USGS_1_n42w097.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n42w097/USGS_1_n42w097.tif
- size: 52062920
- sha256: cdc53beab1078556218d926e6a97b963d39b8068a6ab927f21334b7d386bbb70

## elevation/usgs_3dep_1arcsec/USGS_1_n43w091.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n43w091/USGS_1_n43w091.tif
- size: 56155823
- sha256: 3085d80ce6ec8e630249ceaf6f40d7082461e6737510b43e30c73ee9ed07f199

## elevation/usgs_3dep_1arcsec/USGS_1_n43w092.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n43w092/USGS_1_n43w092.tif
- size: 54246080
- sha256: c351afb119dd6bee9af453641681688620c265a22bd24d7dc8ff2be333ed8e19

## elevation/usgs_3dep_1arcsec/USGS_1_n43w093.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n43w093/USGS_1_n43w093.tif
- size: 52115538
- sha256: fdeef60eeef105050ebfbbdf5dd9a1b37295dfba6e9bab32b02e0f9b28c571ea

## elevation/usgs_3dep_1arcsec/USGS_1_n43w094.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n43w094/USGS_1_n43w094.tif
- size: 51791944
- sha256: 4c4731127e338c748844ca11f63c3f07c583caece53ab154a962bdc1c2d53b6a

## elevation/usgs_3dep_1arcsec/USGS_1_n43w095.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n43w095/USGS_1_n43w095.tif
- size: 50925065
- sha256: 95bf5095abaa344936a6e5b9ea484a7ac43c9d74242a36ee9f50855053a87a23

## elevation/usgs_3dep_1arcsec/USGS_1_n43w096.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n43w096/USGS_1_n43w096.tif
- size: 53639737
- sha256: 7074ce3b4fc679de857ddb38788ee755709706c7f030d12b94fd96be9d7f314a

## elevation/usgs_3dep_1arcsec/USGS_1_n43w097.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n43w097/USGS_1_n43w097.tif
- size: 52415361
- sha256: aa820d244f19b19dee2125a23d2febaa6a580b3efbf998800caaba9125f31250

## elevation/usgs_3dep_1arcsec/USGS_1_n44w091.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n44w091/USGS_1_n44w091.tif
- size: 56734414
- sha256: 545f752b3d1765c0807d6bcde33effd9904947a37db58d651968b1e3053fd633

## elevation/usgs_3dep_1arcsec/USGS_1_n44w092.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n44w092/USGS_1_n44w092.tif
- size: 55758258
- sha256: 3be90b892420933c221e9370d73ce62206b119bfe60d4b91fddf02034312a8d8

## elevation/usgs_3dep_1arcsec/USGS_1_n44w093.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n44w093/USGS_1_n44w093.tif
- size: 52011858
- sha256: ccf2826b5e9b045262adb0b6312dfd69c7333da20198c9df33a7510a3078948d

## elevation/usgs_3dep_1arcsec/USGS_1_n44w094.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n44w094/USGS_1_n44w094.tif
- size: 50787811
- sha256: d4f9bde5b483a6d561373d7d3c42cb2914137e41e34e2e817772ac58866be70e

## elevation/usgs_3dep_1arcsec/USGS_1_n44w095.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n44w095/USGS_1_n44w095.tif
- size: 50766194
- sha256: 58ee7b172282a3ddf78972bd35e84ae9ec4e4e3c9a2fb09a2403e753075da48a

## elevation/usgs_3dep_1arcsec/USGS_1_n44w096.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n44w096/USGS_1_n44w096.tif
- size: 50231509
- sha256: 58f53935f0a28ff7cb125499b5e6104dec23c06cf32e836f4e6aca13d3bb18ff

## elevation/usgs_3dep_1arcsec/USGS_1_n44w097.tif
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1/TIFF/current/n44w097/USGS_1_n44w097.tif
- size: 51914482
- sha256: c6d7a07c4c933286888fe79c587c2798e001816d39d24f2a6d6010be3276fd37

## land_cover/nlcd_2021_iowa/
- page: https://www.mrlc.gov/data (NLCD 2021 Land Cover, CONUS); fetched from MRLC's download service (WCS) for Iowa plus 10 km, in 4 parts
- downloaded: 2026-12-14
- what: NLCD 2021 land cover, 30 m, EPSG:5070 (classes: 41-43 forest, 52 shrub, 71 grassland, 81 pasture/hay, 82 crops, 95 wetland, ...)
- used by: ALL_VEG_SOURCE, FOREST_SOURCE, CROPS_SOURCE
- licence: public domain (US government)

## land_cover/nlcd_2021_iowa/nlcd2021_00.tif
- url: https://www.mrlc.gov/geoserver/mrlc_download/wcs?service=WCS&version=2.0.1&request=GetCoverage&coverageId=mrlc_download__NLCD_2021_Land_Cover_L48&format=image/geotiff&subset=X(-62025,215025)&subset=Y(1927995,2113005)
- varies: made by the service on request: the same request may not give the same bytes
- size: 64753476
- sha256: 5c6518eee905db23b9c4df5543995cc83dba6065f80951eb6310469a49ca5a51

## land_cover/nlcd_2021_iowa/nlcd2021_01.tif
- url: https://www.mrlc.gov/geoserver/mrlc_download/wcs?service=WCS&version=2.0.1&request=GetCoverage&coverageId=mrlc_download__NLCD_2021_Land_Cover_L48&format=image/geotiff&subset=X(-62025,215025)&subset=Y(2113005,2298015)
- varies: made by the service on request: the same request may not give the same bytes
- size: 64753476
- sha256: 704c88d9c48f990ff1d2132f79951d3bff98df32b1e3c158f717125d24225d58

## land_cover/nlcd_2021_iowa/nlcd2021_10.tif
- url: https://www.mrlc.gov/geoserver/mrlc_download/wcs?service=WCS&version=2.0.1&request=GetCoverage&coverageId=mrlc_download__NLCD_2021_Land_Cover_L48&format=image/geotiff&subset=X(215025,492075)&subset=Y(1927995,2113005)
- varies: made by the service on request: the same request may not give the same bytes
- size: 64753476
- sha256: 69bd199daf9fc3fd638ac7400fb57d57a873347cc9b2a561ea0aa7464be639d4

## land_cover/nlcd_2021_iowa/nlcd2021_11.tif
- url: https://www.mrlc.gov/geoserver/mrlc_download/wcs?service=WCS&version=2.0.1&request=GetCoverage&coverageId=mrlc_download__NLCD_2021_Land_Cover_L48&format=image/geotiff&subset=X(215025,492075)&subset=Y(2113005,2298015)
- varies: made by the service on request: the same request may not give the same bytes
- size: 64753476
- sha256: f5486220c62b948c2d30d02ddff8fbe9637e2403fa404f294f228f820b615329

## water/nhd/NHD_H_Iowa_State_GPKG.zip
- url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Hydrography/NHD/State/GPKG/NHD_H_Iowa_State_GPKG.zip
- page: https://www.usgs.gov/national-hydrography/access-national-hydrography-products
- downloaded: 2026-12-14
- what: USGS National Hydrography Dataset (high resolution), Iowa
- used by: WATER_SOURCE: layers NHDWaterbody and NHDArea, FType 390 lake/pond, 436 reservoir, 460 stream/river
- licence: public domain (US government)
- size: 736493575
- sha256: f0dabaee2c3e9373b779542dfb9edee2779f5ad443fddf60856c7c72fd94bfd6

## water/hydrorivers/HydroRIVERS_v10_na_shp.zip
- url: https://data.hydrosheds.org/file/HydroRIVERS/HydroRIVERS_v10_na_shp.zip
- page: https://www.hydrosheds.org/products/hydrorivers
- downloaded: 2026-12-14
- what: HydroRIVERS v1.0, North America: rivers as lines, with UPLAND_SKM (catchment, km2) and ORD_STRA
- used by: WATER_LINES_SOURCE, with WATER_LINES_WHERE = "UPLAND_SKM >= 2000"
- licence: HydroSHEDS licence: free, with attribution (see its technical documentation)
- cite: Lehner, B., Grill G. (2013). Hydrological Processes, 27(15): 2171-2186
- size: 66335898
- sha256: 47c2e30041b1a6e07ba3c1d82f07c70f2bfdd376a263153699902cf96ea006ea
