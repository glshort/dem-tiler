---
title: Outputs
---

% Made by tools/make_node_reference.py from the program itself. Don't edit it here.

Files for the slicer. They reuse the built tiles, so a second output or another printer doesn't build them again.

(bambu-3mf-node)=
## Bambu 3MF

Bambu Studio projects: one per tile, ready to slice, plus connector keys and layout sheets. Only the filaments the map uses, moved up into slots 1, 2, 3... Pick files in the list to write only those.

- **Inputs:** **tiles** (built tiles), the outer border (automatic, no noodle)
- **Output:** **files** (files)

| Setting | Default | What it does |
|---|---|---|
| Printer | As Print Settings | Its plate size and template. Choices: As Print Settings, A1 mini, A1, A2L, P1P, P1S, P2S, P3C, X1, X1 Carbon, X1E, X2D, H2S, H2D, H2D Pro, H2C, H3C |
| Slicer template | empty | Bambu Studio project; empty = as Print Settings (another printer: its built-in), none = none |
| Layout thickness | 5 mm | Layout sheets and their keys |
| Output folder | empty | In the project folder; empty = tiles/bambu |

(prusa-3mf-node)=
## Prusa 3MF

PrusaSlicer projects: one per tile, painted, with the profile picked in PrusaSlicer; keys and layout as a file per plate. The map's filaments are tools 1, 2, 3... Pick files in the list to write only those.

- **Inputs:** **tiles** (built tiles), the outer border (automatic, no noodle)
- **Output:** **files** (files)

| Setting | Default | What it does |
|---|---|---|
| Bed width | as Print Settings | Printable area, x; 0 = as Print Settings |
| Bed depth | as Print Settings | Printable area, y; 0 = as Print Settings |
| PrusaSlicer config | empty | File > Export > Export Config. Gives the filament colours, the number of tools and the wipe tower's size; empty = PrusaSlicer's default tower (60 mm) |
| Layout thickness | 5 mm | Layout sheets and their keys |
| Output folder | empty | In the project folder; empty = tiles/prusa |
