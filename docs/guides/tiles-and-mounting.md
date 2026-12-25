---
title: Tiles, joints and mounting
---

A map larger than your printer's plate is split into tiles. This page covers how they are cut, joined and hung. For a map that prints in one piece you can skip it.

## The tile grid

**Tile Grid** cuts the map into the fewest tiles that fit your printer, with room for the {term}`prime tower`. Select it to see the tiles on the map: green outlines fit, red ones don't.

- **Latitude / longitude** follows parallels and meridians, so the seams look like part of the map. They may slant or curve.
- **Rectangular** cuts straight along the map's edges.

You can move the lines yourself: [](editing-by-hand.md).

Tiles are turned on the plate to whatever angle fits best, so a tile longer than your plate's side may still fit.

## Connectors

Add a **Connectors** node, connect the *grid* to it, and connect it to Build Tiles. It places bow-tie shaped pockets in the back of the tiles, across the seams. You print
matching keys and press them in.

:::{figure} ../images/photos/back.svg
:label: photo-back
:alt: Back of a tile with key pockets, screw holes, number and north arrow
The back of a tile: pockets for the keys, a mounting hole, number and north arrow.
:::

**Side clearance** starts at 0, an exact fit. Printers differ, so print one key and a small test first. If it is too tight, try 0.1 mm.

## Mounting holes

**Mounting Holes** adds screw holes in the back of each tile, near the corners and wherever a tile sticks out far. Connect the Connectors node
to it too, so that holes and pockets keep clear of each other. The holes are blind: they don't come through to the front.

## A template for the wall

**Layout Border** adds *layout sheets*: thin, flat copies of the tiles with every hole cut through. Tape them to the wall, mark the holes, and the tiles will line up. The sheets sit
a little inside the map's edge, so you can also leave them up behind the tiles.

## Numbers and arrows

In **Build Tiles**, switch on **Tile number (back)** and **North arrow (back)**. They're worth having from about four tiles on.

:::{dropdown} Going deeper: sizes and depths
- Pockets and holes are about three quarters as deep as the base by default. A thinner base (**Base thickness** in Print Settings) makes them shallower.
- Keys are 0.2 mm thinner than the pockets are deep, so they never hold two tiles apart.
- Short seams get smaller keys (½, then ¼ of the full size), long ones get two.
- **Rounded outer edge** makes the outer tiles about 2 mm larger at 10 mm base thickness.
:::
