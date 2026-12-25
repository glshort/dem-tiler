---
title: Data Sources
---

% Made by tools/make_node_reference.py from the program itself. Don't edit it here.

Nodes that find and download source data, or take files of your own. See [](../data-sources.md) for who makes the data.

(file-node)=
## File

A file of your own as a mask, tile grid, connectors, mounting holes, layout border or heights. The file itself is never changed.

- **Inputs:** none
- **Output:** one, by Kind: **mask** (mask), **grid** (tile grid), **connectors** (connectors), **holes** (mounting holes), **sheet** (layout border), **heights** (heights)

| Setting | Default | What it does |
|---|---|---|
| Kind | Mask | What the file is used as. Choices: Mask, Tile Grid, Connectors, Mounting Holes, Layout Border, Heights |
| File | empty | Vector file; heights: raster in metres |
| Layer | empty | Empty = first layer |
| Side clearance | none (exact fit) | Only with Kind: Connectors. Pocket oversize, all around, in tiles and layout sheets |
| Depth | automatic | Only with Kind: Connectors. Pocket depth from the back. 0 = automatic: about 3/4 of the base, in whole layers |
| Height clearance | 0.2 mm | Only with Kind: Connectors. Keys thinner than the pocket is deep. 0 = none |
| Hole diameter | 5.6 mm | Only with Kind: Mounting Holes. In the tiles |
| Layout hole diameter | 4.5 mm | Only with Kind: Mounting Holes. In the layout sheets, cut through |
| Hole depth | = connector depth | Only with Kind: Mounting Holes. From the back. 0 = as deep as the connectors |
| Setback | none | Only with Kind: Layout Border. How far the outline lies inside the outermost border. Mounting holes that get it keep clear of its edge |

(heights-data-node)=
## Elevation Data

Finds and downloads height rasters for the map's land, cells ≤ ½ elevation model cell. Bare ground where canopy would show at print scale, else surface; Copernicus fills gaps.

- **Inputs:** **extents** (mask, several), the outer border (automatic, no noodle)
- **Output:** **data** (elevation data)

| Setting | Default | What it does |
|---|---|---|
| Model type | automatic | Automatic: bare ground finer than 1 : 750,000 (30 m canopy > 0.08 mm at × 2), else surface. Others: that type first. Choices: automatic, bare ground, surface |
| Own files | empty | Files or tile folders, used instead of a search. First with data wins |

(cover-data-node)=
## Land Cover Data

Finds and downloads land cover rasters for the map's land, or takes your own. Supplies the classes for vegetation, forest and cropland.

- **Inputs:** **extents** (mask, several), the outer border (automatic, no noodle)
- **Output:** **data** (land cover data)

| Setting | Default | What it does |
|---|---|---|
| Provider | automatic | Automatic: national source covering the whole map (Annual NLCD, NLCD Alaska, NRCan), else ESA WorldCover. Cells &lt; 60 m: first a regional source covering the whole map, the coarsest with cells ≤ half the map's. Esri: only if picked. Choices: automatic, nlcd, nlcd\_hawaii, nlcd\_alaska, nrcan, worldcover, esri, iowa\_hrlc, chesapeake, epa\_region3, ccap\_refined, ccap\_2016, ccap\_hawaii, texas\_10m |
| Year | latest | latest = provider's most recent. nlcd: 1985-2025; nlcd\_hawaii: 2000-2025; nlcd\_alaska: 2001, 2011, 2016; nrcan: 2010, 2015, 2020; worldcover: 2020, 2021; esri: 2017-2023; iowa\_hrlc: 2009; chesapeake: 2013, 2017, 2021; epa\_region3: 2021; ccap\_refined: 2021; ccap\_2016: 2016; ccap\_hawaii: 2005, 2010; texas\_10m: 2021 |
| Own files | empty | Classified rasters or tile folders, used instead of a search. Set Classes in the layers |

(water-data-node)=
## Surface Water Data

Finds and downloads lake and river polygons for the map's land, or takes your own.

- **Inputs:** **extents** (mask, several), the outer border (automatic, no noodle)
- **Output:** **data** (water data)

| Setting | Default | What it does |
|---|---|---|
| Provider | automatic | Automatic: NHD in US states, OpenStreetMap elsewhere. Choices: automatic, nhd, osm |
| Extra water | automatic | Automatic: cells &lt; 2× the polygons' detail (NHD 12 m, OSM 10 m): adds a finer raster's water where the polygons have none. None: polygons only. Choices: automatic, none |
| Own files | empty | Lake and river polygons, used instead of a search. Files are merged |
| Layer | empty | Own files only. Comma-separated; empty = first layer |
| Filter | empty | Own files only. SQL WHERE, e.g. kind IN ('Lake', 'River'); empty = all |

(glacier-data-node)=
## Glacier Data

Finds and downloads glacier outlines for the map's land. A map without glaciers gets none.

- **Inputs:** **extents** (mask, several), the outer border (automatic, no noodle)
- **Output:** **data** (glacier data)

| Setting | Default | What it does |
|---|---|---|
| Provider | automatic | Automatic: Alaska's own outlines there; in Greenland GIMP 2020 (Earthdata login), else land cover; the American West inventory if already in Sources; else RGI 6.0. rgi6: worldwide, about 2000, no ice sheets; rgi7: the same, newer; Earthdata user name and password; alaska: Alaska, 1986-2020; west\_24k: WA OR CA ID MT WY CO NV, by hand; gimp: Greenland with its ice sheet; land\_cover: snow and ice class, coarser. Choices: automatic, rgi6, rgi7, alaska, west\_24k, gimp, land\_cover |
| Year | latest | latest = provider's most recent. alaska: every second year, 1986-2020; gimp: 2020; land\_cover: its provider's; others: latest only |
| Debris-covered ice | on | alaska only. Off = only ice without rock debris on it |
