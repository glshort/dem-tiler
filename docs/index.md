---
title: DEM Tiler
subtitle: Colour relief maps of anywhere, ready to 3D print
---

DEM Tiler turns elevation and map data into 3D-printed relief maps in colour. Pick a place and a print size. The app finds and downloads the
data, shapes the terrain, paints water, forest, fields and ice, cuts the map into tiles that fit your printer, and writes projects your slicer can open.

:::{figure} images/photos/framed.svg
:label: photo-framed
:alt: Framed relief print of Alaska's Inside Passage
Alaska's Inside Passage at about 1 : 2,000,000, printed and framed.
:::

:::{figure} images/rhode-island.png
:label: rhode-island-preview
:alt: 3D preview of a relief map of Rhode Island
:width: 520px
Rhode Island in the app's 3D preview, the example in [](first-map.md).
:::

It covers the whole way from map data to print. Mapping software stops at a map on the screen, and a slicer starts from a finished model.
DEM Tiler does the part in between: it knows how thin a river can get before the nozzle can't print it, which data is fine enough for your scale,
and how large a tile your printer can take.

## Where to start

::::{grid} 1 1 2 2

:::{card} I print, but maps are new to me
:link: background/maps.md
Scale, projections, elevation data and land cover in plain words. You don't need any mapping software.
:::

:::{card} I make maps, but printing is new to me
:link: background/printing.md
Nozzles, layers, filament slots, prime towers and slicers, and what they mean for map design.
:::

:::{card} Just show me
:link: first-map.md
Install the app, then go from nothing to a printable map of Rhode Island.
:::

:::{card} I know both
:link: concepts/graph.md
How the node graph works, then straight to the [node reference](reference/map.md).
:::

::::

Every page starts with the basics. Boxes marked **Going deeper** hold the detail for readers who already know the subject: skip them freely.
Words with a dotted underline, such as {term}`projection` or {term}`prime tower`, show their meaning when you point at them.

## What you can make

- **A map in a picture frame**, cut to the frame's opening: [](guides/framed-map.md)
- **A wall map of many tiles**, with keys that join them and holes to hang them: [](guides/tiles-and-mounting.md)
- **A map of your own area**, from a county to a continent: [](guides/regions.md)

## Status

DEM Tiler is not at version 1.0 yet. It is developed and used on Windows. Automatic tests also run on macOS and Linux, but nobody has worked with
the app there for long. The author prints with Bambu Lab printers; output for PrusaSlicer exists but has had much less use.
Please report problems on [GitHub](https://github.com/glshort/dem-tiler/issues).
