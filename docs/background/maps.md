---
title: Maps and GIS for people who print
---

You can make a good map without knowing any of this, because the templates choose sensible values. This page explains the words you will meet, and
which choices change your print. If you already make maps, go to [](printing.md) instead.

## Scale: how much the world shrinks

A scale of 1 : 500,000 means 1 mm on the print is 500,000 mm, or 500 m, on the ground. To convert: divide the scale by 1,000 to get metres per millimetre.

You don't type a scale. You choose the area and the print size, and the scale follows. It decides nearly everything else:

| Scale | 1 mm on the print | Typical map at 300 mm | What shows |
|---|---|---|---|
| 1 : 10,000 | 10 m | A small town, 3 km | Streams, small woods |
| 1 : 250,000 | 250 m | A large county, 75 km | Lakes, larger rivers |
| 1 : 1,000,000 | 1 km | A state, 300 km | Mountain ranges, big rivers |
| 1 : 10,000,000 | 10 km | A continent-sized area, 3,000 km | Only the largest shapes |

"Large scale" means zoomed in. It's a common source of confusion: 1 : 10,000 is a *larger* scale than 1 : 1,000,000.

## Elevation data: the shape of the land

A {term}`DEM` is a grid of heights, like an image whose pixels hold metres instead of colours. Its {term}`cell size` says how fine it is.
A DEM with 30 m cells can't show anything much smaller than 30 m.

Finer is not always better. At 1 : 1,000,000 a 0.4 mm nozzle covers 400 m, so 1 m data would be a huge download that looks the same.
The app picks data that is just fine enough.

:::{dropdown} Going deeper: bare ground or surface?
A **bare ground** model shows the ground itself. A **surface** model includes treetops and roofs. At small scales you can't tell. At large scales forest
edges in a surface model become little cliffs. The [Elevation Data](#heights-data-node) node prefers bare ground at scales finer than 1 : 750,000, where
30 m trees would be thicker than a printed layer.
:::

## Projection: flattening a round Earth

A {term}`projection` is the recipe for drawing the round Earth on a flat sheet. Every projection distorts something. The larger the area, the more it shows.

The region templates choose a projection that suits the place. You would change it if a region looks tilted or squashed compared with the map you're used to.

:::{dropdown} Going deeper: which projection the app picks
Some places use an established one: Alaska alone is in Alaska Albers (EPSG:3338), Greenland in polar stereographic (EPSG:3413), Svalbard in UTM zone 33N (EPSG:25833).
Other US states get an Albers equal-area projection centred on the chosen states.

Regions of your own get, depending on their extent, a UTM zone (small areas), an Albers projection, or a Lambert azimuthal equal-area projection
(near a pole or across the equator). You can enter any projected system in metres in [Print Region](#region-node), as an EPSG code or a PROJ string.
:::

## Vector and raster: two kinds of map data

- **{term}`Raster`:** a grid of cells, such as heights or land cover
- **{term}`Vector`:** shapes with exact outlines, such as coastlines, lakes and borders

DEM Tiler turns the colour layers into vector shapes, because outlines give cleaner colour edges on the print.

## Land cover: what grows where

{term}`Land cover` data says for each cell whether it is forest, grass, cropland, water, buildings and so on, each as a numbered *class*. The numbers differ from
one data provider to the next. The app fills in the right ones, and you can change them, for example to count shrubland as forest.

## Masks and layers

- A **{term}`mask`** is a shape that says "here, not there". The land mask, for example, separates land from sea.
- A **{term}`layer`** is a mask with a filament: "paint this area green".

## What to read next

- [](../concepts/scale.md): how the app decides what is too small to print
- [](../data-sources.md): where the data comes from, and what credit it asks for
- [](../glossary.md)
