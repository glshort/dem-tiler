---
title: 3D printing for people who map
---

If you know GIS but have never prepared a print, this page covers what limits a printed map and what the app does about it. If you print already, go to
[](maps.md) instead.

## How a printer draws

The usual home printer (FDM) melts plastic wire, called {term}`filament`, and draws it as lines through a {term}`nozzle`, one flat {term}`layer height` on top of
another. Two numbers set the resolution:

- **Sideways:** the nozzle's width, usually 0.4 mm. Think of it as the pen width of your map.
- **Upwards:** the height of a layer. DEM Tiler uses 0.2 mm up to sea level, where nothing shows, and 0.08 mm above it.

Hills therefore look like fine contour lines when you look closely. Each step is one layer.

:::{figure} ../images/photos/surface.svg
:label: photo-surface
:alt: Close-up of the printed surface with its layers and colour borders
Close-up of a print: layers read as fine contour lines, and colours meet along the outlines of the map data.
:::

## What that means for map design

A printed map needs {term}`generalisation`, just like a paper map, only more of it. A river 100 m wide at 1 : 1,000,000 would be 0.1 mm on the print, too thin for a
0.4 mm nozzle. It has to be widened or left out.

The app does this for you. Sizes are given in millimetres *on the print*, and by default they come from the nozzle. See [](../concepts/scale.md).

## Colours are filaments

A multi-colour printer switches between filaments within a layer. In the slicer each filament sits in a numbered {term}`slot`. A colour on your map is a slot number, not
an RGB value: the colour you get is that of the spool you load.

Each change costs time and some wasted plastic. The printer cleans the nozzle on a {term}`prime tower`, a small block printed beside the model. It takes up
room on the plate, so the app reserves space for it when it sizes your tiles.

## Plates and tiles

A printer can only print what fits on its {term}`plate`, commonly around 256 × 256 mm. A larger map is split into tiles that you print one by one.
The app cuts the fewest tiles that fit, and can add keys that join them.

## The slicer

A {term}`slicer` turns a 3D model into movements for the printer. You'll use one of:

- **Bambu Studio** for Bambu Lab printers
- **PrusaSlicer** for Prusa and many other printers

DEM Tiler writes {term}`3MF` files, which hold the model along with its colours and layer heights. You open one, check it, click *Slice*, then print.

:::{dropdown} Going deeper: what's inside a tile
- One closed solid: a flat base (10 mm at first) with the terrain on top. Sea level is the top of the base.
- Colours are painted on the surface, as if you had used the slicer's own paint tool.
- Land gets its own top pattern (concentric), so that slopes don't show the usual diagonal lines.
- All land is lifted by 0.24 mm, three thin layers, so that flat coasts still stand out from the sea.
:::

## What to read next

- [](../first-map.md)
- [](../concepts/heights.md): why relief is exaggerated
- [](../guides/slicing.md): from file to finished print
