---
title: Filters
---

% Made by tools/make_node_reference.py from the program itself. Don't edit it here.

Change a mask or a layer on its way to the next node. What goes in comes out: a layer stays a layer, with its filament.

(grow-node)=
## Grow

Outlines grown outward by a distance.

- **Inputs:** **in** (mask or layer), the outer border (automatic, no noodle)
- **Output:** **result** (same as the input)

| Setting | Default | What it does |
|---|---|---|
| Distance | auto (0.21 mm) | Outward, on each side. 0 = none |

(shrink-node)=
## Shrink

Outlines moved inward by a distance; parts narrower than twice that go.

- **Inputs:** **in** (mask or layer), the outer border (automatic, no noodle)
- **Output:** **result** (same as the input)

| Setting | Default | What it does |
|---|---|---|
| Distance | auto (0.21 mm) | Inward, on each side. 0 = none |

(close-gaps-node)=
## Close Gaps

Gaps and inlets narrower than twice the distance filled: grown, then shrunk back.

- **Inputs:** **in** (mask or layer), the outer border (automatic, no noodle)
- **Output:** **result** (same as the input)

| Setting | Default | What it does |
|---|---|---|
| Close gaps | auto (0.16 mm) | Gaps ≤ 2× this. 0 = none |

(remove-narrow-node)=
## Remove Narrow Parts

Parts narrower than a width removed: shrunk by half of it, then grown back.

- **Inputs:** **in** (mask or layer), the outer border (automatic, no noodle)
- **Output:** **result** (same as the input)

| Setting | Default | What it does |
|---|---|---|
| Min. width | auto (0.25 mm) | Narrower parts removed. 0 = none |

(widen-narrow-node)=
## Widen Narrow Parts

Parts narrower than a width widened to about that width; the rest keeps its outline.

- **Inputs:** **in** (mask or layer), the outer border (automatic, no noodle)
- **Output:** **result** (same as the input)

| Setting | Default | What it does |
|---|---|---|
| Min. width | auto (0.25 mm) | Narrower parts widened to this. 0 = none |

(drop-small-node)=
## Drop Small Pieces

Pieces smaller than an area removed.

- **Inputs:** **in** (mask or layer), the outer border (automatic, no noodle)
- **Output:** **result** (same as the input)

| Setting | Default | What it does |
|---|---|---|
| Min. piece | auto (0.44 mm²) | Smaller pieces removed. 0 = keep all |

(fill-holes-node)=
## Fill Holes

Holes smaller than an area filled.

- **Inputs:** **in** (mask or layer), the outer border (automatic, no noodle)
- **Output:** **result** (same as the input)

| Setting | Default | What it does |
|---|---|---|
| Fill holes below | auto (0.58 mm²) | Smaller holes filled. 0 = none |

(smooth-node)=
## Smooth

Corners rounded by Chaikin corner cutting.

- **Inputs:** **in** (mask or layer), the outer border (automatic, no noodle)
- **Output:** **result** (same as the input)

| Setting | Default | What it does |
|---|---|---|
| Smoothing passes | 2 | Each doubles the vertices. 0 = none |

(union-node)=
## Union

All inputs as one mask. Layers: painted as the first.

- **Inputs:** **in** (mask or layer, several), the outer border (automatic, no noodle)
- **Output:** **result** (same as the input)

No settings.

(subtract-node)=
## Subtract

The input without what the others cover.

- **Inputs:** **in** (mask or layer), **minus** (mask or layer, several, optional), the outer border (automatic, no noodle)
- **Output:** **result** (same as the input)

No settings.

(intersect-node)=
## Intersect

Only what lies inside the others too, e.g. clipped to a land mask.

- **Inputs:** **in** (mask or layer), **with** (mask or layer, several), the outer border (automatic, no noodle)
- **Output:** **result** (same as the input)

No settings.
