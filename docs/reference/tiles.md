---
title: Tiles
---

% Made by tools/make_node_reference.py from the program itself. Don't edit it here.

How the map is cut up, joined, mounted and painted, and the node that builds the tiles.

(tile-grid-node)=
## Tile Grid

Fewest tiles that fit the plate, with room for the prime tower. A first version: hand edits are kept.

- **Inputs:** the outer border (automatic, no noodle)
- **Output:** **grid** (tile grid)
- **Hand edits** to its result are kept, see [](../guides/editing-by-hand.md)

| Setting | Default | What it does |
|---|---|---|
| Grid layout | Latitude / longitude | Latitude / longitude: parallels and meridians (may curve or slant). Rectangular: straight, along map x / y. Choices: Latitude / longitude, Rectangular |
| Plate margin | 5 mm | Clearance around each tile. 0 = none |
| Merge pieces below | 10 % of tile | Into a neighbour, if it still fits. 0 = never |

(layout-border-node)=
## Layout Border

Outline of the layout sheets: the outermost border, moved inward so they stay hidden behind the tiles.

- **Inputs:** the outer border (automatic, no noodle)
- **Output:** **sheet** (layout border)

| Setting | Default | What it does |
|---|---|---|
| Setback | 5 mm | Inset from the outermost border. Mounting holes that get this sheet keep clear of its edge. 0 = none |

(connectors-node)=
## Connectors

Bow-tie keys across the shared edges of the tiles. Hand edits are kept.

- **Inputs:** **grid** (tile grid), the outer border (automatic, no noodle)
- **Output:** **connectors** (connectors)
- **Hand edits** to its result are kept, see [](../guides/editing-by-hand.md)

| Setting | Default | What it does |
|---|---|---|
| End width | 20 mm | Along the seam, widest point |
| Waist width | 15 mm | At the seam; must be &lt; end width |
| Length | 20 mm | Across the seam, half per tile |
| Min. wall | 3 mm | Pocket to map edge. 0 = none |
| Side clearance | none (exact fit) | Pocket oversize, all around, in tiles and layout sheets |
| Depth | automatic | Pocket depth from the back. 0 = automatic: about 3/4 of the base, in whole layers |
| Height clearance | 0.2 mm | Keys thinner than the pocket is deep. 0 = none |
| Smaller sizes | 0.5, 0.25 | Tried in turn on short edges, as fractions of the full size. Empty = none |
| Two from | 5 × end width | Edges longer than this get two. 0 = never |
| Inset of two | 0.25 | From the ends of the edge, as a fraction of its length |

(mounting-holes-node)=
## Mounting Holes

Screw holes in the back of every tile: in its corners, and where it sticks out far. Hand edits are kept.

- **Inputs:** **grid** (tile grid), **connectors** (connectors, optional), **sheet** (layout border, optional), the outer border (automatic, no noodle)
- **Output:** **holes** (mounting holes)
- **Hand edits** to its result are kept, see [](../guides/editing-by-hand.md)

| Setting | Default | What it does |
|---|---|---|
| Edge distance | 30 mm | Reduced on narrow or small tiles |
| Max. overhang | 40 mm | Beyond the holes. Lower = more holes |
| Hole diameter | 5.6 mm | In the tiles |
| Layout hole diameter | 4.5 mm | In the layout sheets, cut through |
| Hole depth | = connector depth | From the back. 0 = as deep as the connectors |
| Connector wall | 3 mm | Hole to connector pocket. 0 = none |

(paint-node)=
## Paint

Colours of the tiles. Later layers go over earlier ones; unmapped land goes over all of them, except layers that are drawn on it too.

- **Inputs:** **layers** (layer, several, optional), **unmapped** (mask, optional)
- **Output:** **paint** (paint)

| Setting | Default | What it does |
|---|---|---|
| Sea and base | 1 | All up to sea level, connector keys too |
| Bare land | 4 | Land without a layer |
| Unmapped land | 4 | Over all layers but those drawn there too |

(build-tiles-node)=
## Build Tiles

Each tile's solid and colours, once, for the output nodes after it. Pick tiles in the list to build only those.

- **Inputs:** **heights** (heights), **mapped land** (mask), **paint** (paint), **grid** (tile grid), **connectors** (connectors, optional), **holes** (mounting holes, optional), **sheet** (layout border, optional), the outer border (automatic, no noodle)
- **Output:** **tiles** (built tiles)

| Setting | Default | What it does |
|---|---|---|
| Vertical exaggeration | suggested | Vertical / horizontal scale ratio; 0 = the one suggested for the map's relief |
| Height curve | 1 | 1 = linear. &lt; 1 raises low ground, compresses peaks; highest point fixed |
| Reference altitude | Sea level | Lowest terrain: map's lowest land just above the base (all tiles). Avoids a thick slab inland. Choices: Sea level, Lowest terrain |
| Land lift above sea | 0.24 mm | Added to all land. Whole layers (0.08 mm) |
| Tile number (back) | off | Inset, own filament |
| North arrow (back) | off | Inset, own filament |
| Back marks | 2 | Number and arrow |

(info-node)=
## Citations & Info

A page about the map: scale, colours, how it was made, data with citations, short texts to start from. Describes the first Build Tiles node; no noodles needed.

- **Inputs:** none
- **Output:** **info** (text page)

| Setting | Default | What it does |
|---|---|---|
| Name of the map | empty | Empty = from the region or the project folder |
