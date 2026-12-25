---
title: Terrain
---

% Made by tools/make_node_reference.py from the program itself. Don't edit it here.

The heights.

(dem-node)=
## Elevation Model

Height rasters on one grid; sea 0 m; land holes filled.

- **Inputs:** **data** (elevation data), **extents** (mask, several), the outer border (automatic, no noodle)
- **Output:** **heights** (heights)

| Setting | Default | What it does |
|---|---|---|
| Resampling | average | average for sources finer than the elevation model's cell. Choices: average, bilinear, cubic, cubic\_spline, lanczos, nearest, med, mode, min, max |
| Max. fill distance | 25 km | From nearest data |
| Fill smoothing | 5 | Filled cells only; 0 leaves streaks in large holes. 0 = none |
