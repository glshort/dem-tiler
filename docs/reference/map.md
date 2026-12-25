---
title: Map
---

% Made by tools/make_node_reference.py from the program itself. Don't edit it here.

What the map shows, how big it gets, and where its edge is.

(region-node)=
## Print Region

Land the map is of, and its projection.

- **Inputs:** none
- **Output:** **outline** (region)

| Setting | Default | What it does |
|---|---|---|
| Template | Own land source | US states, or a land source of your own. Choices: Own land source, US states |
| Places | empty | Only with Template: US states. One or more |
| Projection | empty | Projected CRS in metres: EPSG code or PROJ string; empty = from template |
| Source | empty | Only with Template: Own land source. Polygons (coastline, or the area if landlocked), or raster / tile folder with Raster values |
| Layer | empty | Only with Template: Own land source. Comma-separated; empty = first layer |
| Filter | empty | Only with Template: Own land source. SQL WHERE, e.g. STUSPS = 'IA'; empty = all |
| Raster values | empty | Only with Template: Own land source. Raster sources only: values meaning land |
| Cell sizes | empty | Only with Template: Own land source. Rasters with \{cell} in the path: available sizes (m) |
| Only within | empty | Only with Template: Own land source. West, south, east, north in degrees; empty = all |
| Neighbours | empty | Only with Template: Own land source. Neighbouring land, for Unmapped Land Mask and to keep the border's sea strip off it. Optional |
| Neighbours filter | empty | Only with Template: Own land source. SQL WHERE excluding the map's own country; empty = all |

(border-node)=
## Outer Border

Map outline: smoothed hull of the land; bridges bays, follows straight borders exactly. Sets the scale (its bounding box = print size). Hand edits are kept. Sizes in print mm.

- **Inputs:** **outline** (region), **print** (print settings)
- **Output:** **frame** (outer border)
- **Hand edits** to its result are kept, see [](../guides/editing-by-hand.md)

| Setting | Default | What it does |
|---|---|---|
| Coast margin | 20 mm | 0 = land outline is the border; only Outline: settings apply then. 0 = none (land outline) |
| Outline: island join | 2 mm | Margin 0 only. Water ≤ 2× this between islands or in bays becomes map. Neighbouring land never does. 0 = none |
| Outline: min. part | 25 mm² | Margin 0 only. Smaller separate parts dropped. 0 = keep all |
| Outline: sea strip | none | Margin 0 only. Sea band along coasts; stops at neighbouring land, halfway across straits |
| Bridge bays | 55 mm | Bays / straits ≤ 2× this. 0 = none |
| Smooth bends below | 5 mm | Smaller bends removed. 0 = none |
| Smoothing passes | 4 | Chaikin passes; each doubles the vertices. 0 = none |
| Min. straight border | 60 mm | Straight land edges this long or more are followed exactly, sharp corners. 0 = never |
| Min. part share | 5 % of the land | Far-off islands below this share of land dropped. 0 = keep all |

(frame-picker-node)=
## Frame Picker

Map cut to fit a picture frame: a box of the frame's proportions, placed on the region. Sets outline, scale and print size. Replaces Outer Border.

- **Inputs:** **outline** (region), **print** (print settings)
- **Output:** **frame** (outer border)

| Setting | Default | What it does |
|---|---|---|
| Opening width | not set | Measure the opening from the front. Frames are usually sold by the recess at the back, which is larger |
| Opening height | not set | Measure the opening from the front. Frames are usually sold by the recess at the back, which is larger |
| Clearance | 1 mm | Per side. Terrain = opening − 2× this. 0 = none |
| Backer | none | Flat rim behind the frame, per side, from the opening's edge. Opening + 2× this must fit the frame's recess |
| Raise map above backer | none | Only with Backer above 0. Lifts everything in the opening, sea included. The backer stays at its height. Rounded to whole layers (0.2 mm) |
| Center | empty | Latitude, longitude; empty = the region's middle |
| Ground width | fit to region | Terrain's width on the ground; 0 = fits the region |

(land-mask-node)=
## Mapped Land Mask

Land polygons, clipped to the outermost border.

- **Inputs:** **outline** (region), the outer border (automatic, no noodle)
- **Output:** **mask** (mask)

| Setting | Default | What it does |
|---|---|---|
| Min. island | keep all | Smaller dropped |
| Fill holes below | none | Lagoons, lakes |
| Clip margin | 20 km | Land kept this far outside the outermost border |

(unmapped-land-node)=
## Unmapped Land Mask

Neighbouring land inside the outermost border: what lies around the region, or your own source. Connect it to a layer to draw that layer there.

- **Inputs:** **mapped land** (mask), the outer border (automatic, no noodle)
- **Output:** **mask** (mask)

| Setting | Default | What it does |
|---|---|---|
| Own source | empty | Neighbouring land; files are merged. Empty = the states and countries around the region |
| Layer | empty | Of your own source. Comma-separated; empty = first layer |
| Filter | empty | Of your own source. SQL WHERE: one for all files, or one per file separated by ; (empty = all) |
| Min. island | 3 km² | Smaller dropped. 0 = keep all |
| Coast step easing | 10 × step | Where coasts don't meet at the border, unmapped coast is bent to the mapped one over this multiple of the step (≥ 2). 0 = off |
| Max. step eased | 1000 m | Larger steps reported, not eased |

(print-node)=
## Print Settings

Print size, nozzle, and the printer whose plate the tiles fit.

- **Inputs:** none
- **Output:** **print** (print settings)

| Setting | Default | What it does |
|---|---|---|
| Print size | not set | Outermost border's bounding box |
| Along the | longer side | Width (E-W), height (N-S) or the longer one. Choices: longer side, width (east-west), height (north-south) |
| Target printer | H2D | Sets the plate the tiles fit; Other: type in the bed. Choices: A1 mini, A1, A2L, P1P, P1S, P2S, P3C, X1, X1 Carbon, X1E, X2D, H2S, H2D, H2D Pro, H2C, H3C, Other (bed size) |
| Nozzle | 0.4 mm | Sets feature sizes |
| Mesh cell | 0.67 × nozzle | Share of the nozzle |
| Rounded outer edge | off | Extends slightly past the outermost border and grid; tiles need that much room on the plate |
| Base thickness | 10 mm | Solid base below sea level; also the backer's thickness. Whole layers (0.2 mm) |
| Slicer template | empty | Not with Target printer: Other (bed size). Bambu Studio project; empty = built-in for the target printer, none = none. Sizes the prime tower |
| Bed width | not set | Only with Target printer: Other (bed size). Printable area, x |
| Bed depth | not set | Only with Target printer: Other (bed size). Printable area, y |
