---
title: Colours and layers
---

Every colour on the map is a {term}`filament` in a numbered {term}`slot`. A new project uses up to six:

| Slot | Used for | Colour in the built-in Bambu files |
|---|---|---|
| 1 | Sea, lakes, rivers, the base | Blue |
| 2 | Forest | Green |
| 3 | All other vegetation | Light green |
| 4 | Bare land, neighbouring land | Grey |
| 5 | Glaciers | White |
| 6 | Cropland | Sand |

## Fewer filaments

If your printer holds four spools, give several layers the same slot, or remove layers you don't need.
For example, put forest and vegetation both in slot 3.

The files contain only the filaments that the map really uses, renumbered from 1. A map without glaciers or cropland needs four.
**Citations & Info** lists which slot shows what in the finished files.

## Which layer wins

Where layers overlap, the one on top wins. Select **Paint** to see the order, and use **Up** and **Down** to change it. The usual order, from the top:

1. Neighbouring land (always on top)
2. Glaciers
3. Surface water
4. Forest
5. All vegetation
6. Cropland
7. Bare land

Cropland lies below the other plants on purpose: woods and grassland sit between fields as small patches, and would disappear under them.

## Change what counts as forest

Select a layer and edit **Classes**. The numbers are those of the data provider. An empty list means nothing counts, and **Defaults** brings the provider's own back.
The legends are on the providers' pages, see [](../data-sources.md).

## Too busy, or too plain?

| You see | Try |
|---|---|
| Lots of tiny specks | Raise **Min. patch** and **Close gaps** |
| Forest everywhere, no detail | Lower **Close gaps** and **Grow** |
| Too many rivers | Raise **Min. catchment** or **Min. source polygon** in Surface Water |
| Rivers too thin on the print | Raise **Min. river width** or **Widen** |
| Blocky edges | Raise **Smoothing passes** |

:::{dropdown} Going deeper: how a land cover layer is made
1. The classes you picked become a yes/no raster, averaged to **Cell size**. Cells that are at least **Min. cell cover** full stay.
2. Patches and gaps under **Min. patch** are dropped.
3. The patches are outlined, grown and shrunk again to close gaps, then grown by **Grow**.
4. Holes are filled and corners rounded (Chaikin's algorithm).
5. The result is clipped to the land, and pieces too small to print are dropped.

This is deliberate generalisation: the painted area differs from the source. The log of each layer gives both areas. For the exact mask, open the result in QGIS.
:::

## Add a layer of your own

Any polygon can become part of a layer, such as parks, burn scars or city limits:

1. Add a **File** node, kind *Mask*, and pick your file.
2. Add a **Union** node. Connect a layer first, then your file. The result is painted like the layer.

**Subtract** cuts your shape out of a layer, and **Intersect** keeps only what lies inside it.
