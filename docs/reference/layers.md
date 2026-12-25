---
title: Layers
---

% Made by tools/make_node_reference.py from the program itself. Don't edit it here.

One node per painted layer. Each turns source data into shapes that are big enough to print.

(all-vegetation-node)=
## All Vegetation

Vegetation as smoothed patches. Without a Cropland node on the same data, cropland counts as vegetation.

- **Inputs:** **data** (land cover data), **extents** (mask, several), the outer border (automatic, no noodle)
- **Output:** **layer** (layer)

| Setting | Default | What it does |
|---|---|---|
| Filament | 3 | Slot it is painted with |
| Classes | from the data | Comma-separated; empty = nothing counts. Filled in from the data's provider |
| Cell size | auto (0.13 mm) | Land cover averaged to this |
| Min. cell cover | 0.5 | Fraction, 0.5 = half |
| Min. patch | auto (0.18 mm²) | Smaller patches and gaps dropped. 0 = keep all |
| Close gaps | auto (0.55 mm) | Gaps ≤ 2× this. 0 = none |
| Grow | auto (none) | Outlines then grown by this. 0 = none |
| Fill holes below | auto (1.4 mm²) | Smaller holes filled. 0 = none |
| Min. piece | auto (0.12 mm²) | Final pass; smaller pieces dropped (unprintable). 0 = keep all |
| Smoothing passes | 2 | Chaikin passes; each doubles the vertices. 0 = none |

(cropland-node)=
## Cropland

Cropland as smoothed patches. Goes below vegetation: natural patches lie among the fields.

- **Inputs:** **data** (land cover data), **extents** (mask, several), the outer border (automatic, no noodle)
- **Output:** **layer** (layer)

| Setting | Default | What it does |
|---|---|---|
| Filament | 6 | Slot it is painted with |
| Classes | from the data | Comma-separated; empty = nothing counts. Filled in from the data's provider |
| Cell size | auto (0.13 mm) | Land cover averaged to this |
| Min. cell cover | 0.5 | Fraction, 0.5 = half |
| Min. patch | auto (0.18 mm²) | Smaller patches and gaps dropped. 0 = keep all |
| Close gaps | auto (0.55 mm) | Gaps ≤ 2× this. 0 = none |
| Grow | auto (none) | Outlines then grown by this. 0 = none |
| Fill holes below | auto (1.4 mm²) | Smaller holes filled. 0 = none |
| Min. piece | auto (0.12 mm²) | Final pass; smaller pieces dropped (unprintable). 0 = keep all |
| Smoothing passes | 2 | Chaikin passes; each doubles the vertices. 0 = none |

(forest-node)=
## Forest

Forest as smoothed patches. Goes above all vegetation.

- **Inputs:** **data** (land cover data), **extents** (mask, several), the outer border (automatic, no noodle)
- **Output:** **layer** (layer)

| Setting | Default | What it does |
|---|---|---|
| Filament | 2 | Slot it is painted with |
| Classes | from the data | Comma-separated; empty = nothing counts. Filled in from the data's provider |
| Cell size | auto (0.08 mm) | Land cover averaged to this |
| Min. cell cover | 0.5 | Fraction, 0.5 = half |
| Min. patch | auto (0.065 mm²) | Smaller patches and gaps dropped. 0 = keep all |
| Close gaps | auto (0.27 mm) | Gaps ≤ 2× this. 0 = none |
| Grow | auto (0.055 mm) | Outlines then grown by this. 0 = none |
| Fill holes below | auto (2.8 mm²) | Smaller holes filled. 0 = none |
| Min. piece | auto (0.12 mm²) | Final pass; smaller pieces dropped (unprintable). 0 = keep all |
| Smoothing passes | 3 | Chaikin passes; each doubles the vertices. 0 = none |

(surface-water-node)=
## Surface Water

Printable lakes and rivers, joined and widened. Polygons, rivers drawn as lines, or both.

- **Inputs:** **data** (water data, optional), **extents** (mask, several), the outer border (automatic, no noodle)
- **Output:** **layer** (layer)

| Setting | Default | What it does |
|---|---|---|
| Filament | 1 | Slot it is painted with |
| Group by | empty | Attribute (river name / ID); grouped polygons count as one for Min. source polygon; empty = none |
| Min. source polygon | auto (4.4 mm²) | Smaller dropped. 0 = keep all |
| Close gaps | auto (0.16 mm) | Gaps ≤ 2× this. 0 = none |
| Min. piece | auto (0.44 mm²) | Smaller dropped, after closing gaps. 0 = keep all |
| Fill islands below | auto (0.58 mm²) | Smaller islands filled. 0 = none |
| Widen | auto (0.11 mm) | On each side. 0 = none |
| Min. river width | auto (0.25 mm) | Narrower water widened to this. 0 = off |
| Min. land width | auto (0.25 mm) | Narrower land between water filled. 0 = off |
| River lines | empty | Line source; same-schema files merged. Optional |
| Line layer | empty | Comma-separated; empty = first layer |
| Line filter | empty | SQL WHERE, e.g. ORD\_STRA >= 5; empty = all |
| Min. catchment | 630 mm² | Rivers draining less, on the print, dropped: Catchment field ≥ this × scale². Follows the print size. 0 = off |
| Catchment field | UPLAND\_SKM | Line attribute: catchment in km² (HydroRIVERS: UPLAND\_SKM) |
| Line width | auto (0.25 mm) | Painted width. 0 = off |
| Min. line length | auto (5 mm) | Connected lines count as one; shorter dropped. 0 = keep all |

(glaciers-node)=
## Glaciers

Glacier outlines as in the source. Small ones are judged together with those next to them.

- **Inputs:** **data** (glacier data, optional), **extents** (mask, several), the outer border (automatic, no noodle)
- **Output:** **layer** (layer)

| Setting | Default | What it does |
|---|---|---|
| Filament | 5 | Slot it is painted with |
| Source | empty | Own files, instead of Glacier Data. Polygons, or raster / tile folder with Raster values. Merged |
| Layer | empty | Own files only. Comma-separated; empty = first layer |
| Raster values | empty | Raster sources only: values meaning ice |
| Cell sizes | empty | Rasters with \{cell} in the path: available sizes (m) |
| Min. glacier | auto (0.12 mm²) | Smaller dropped, judged with those less than the thinnest line apart. 0 = keep all |
| Close gaps | auto (none) | Gaps ≤ 2× this. 0 keeps thin ridges of rock. 0 = none |
