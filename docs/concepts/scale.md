---
title: Scale and detail
---

You choose an area and a print size. The scale follows from those two, and the scale and the nozzle together decide how much detail the map can show.

$$\text{scale} = \frac{\text{size on the ground}}{\text{size on the print}}$$

For example, an area 118 km long printed 200 mm long is 118,000,000 mm / 200 mm = 1 : 590,000.

:::{note} The edge counts, too
The print size is that of the whole map, sea margin included, not just of the land. A map with a wide margin has a smaller scale.
:::

## Sizes are in print millimetres

Settings such as **Close gaps** or **Min. river width** are in mm on the print. If you double the print size, they still mean the same to your printer, and
the map shows more detail by itself.

Most of these start on **auto**, which means they come from the nozzle. A finer nozzle gives finer rivers and smaller patches without further changes.

| Setting | On auto with a 0.4 mm nozzle |
|---|---|
| Narrowest river | 0.25 mm (narrower ones are widened) |
| Smallest patch of forest | 0.065 mm² |
| Cell of the terrain mesh | 0.27 mm |

:::{dropdown} Going deeper: where the numbers come from
Usual sizes are multiples of a printed line, 1.05 × the nozzle (0.42 mm at 0.4). Smallest printable sizes are multiples of the thinnest line that prints
reliably with *Arachne* walls, 0.625 × the nozzle (0.25 mm at 0.4). If your slicer uses classic walls, thin lines may vanish. In that case set these sizes by hand.

The multiples were tuned by eye on one map, all of Alaska at about 1 : 1.9 million. They carry over to other scales, but they haven't been judged on
prints at every scale. The log lists every size a node used, both on the print and on the ground.
:::

## Which data is fine enough

Heights should come from cells at most half as large as the mesh's own. The [Elevation Data](#heights-data-node) node follows that rule. With a 0.4 mm nozzle:

| Source cells | Fine enough down to |
|---|---|
| 90 m | 1 : 672,000 |
| 30 m | 1 : 224,000 |
| 10 m | 1 : 75,000 |
| 5 m | 1 : 37,000 |
| 1 m | 1 : 7,500 |

If nothing that fine exists for your area, the app takes the finest there is and warns you. **Detailed maps can mean very large downloads.** 1 m data over a
whole county is tens of GB. **Find only**, in the panel of a data node, lists files and sizes without downloading them.

## Changing the print size

Change it in **Print Settings**. The scale changes, so nearly everything runs again, and the map may need other source data. Files you already have
stay in `Sources` and are used again if you change back.
