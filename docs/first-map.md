---
title: Your first map
---

In this tutorial you make a map of Rhode Island, 200 mm tall, from nothing to a file you can print. It's a good first map: small, coastal, and printed in one piece.

**You need:** the app [installed](install.md), about 2 GB of free disk space, and a printer with multi-colour support, or just the wish to look at one.
On the author's computer the whole run took about five minutes, downloads included. The downloads are about 0.7 GB, so on a slow connection it takes longer.

## 1. Create the project

1. Start the app and press **New project...**
2. Next to **Start with**, choose **Region template**.
3. Search for *Rhode Island* and tick it.
4. Set **Print size** to **200 mm**. This is the longer side of the finished map.
5. Leave **Map edge** on **Region + surroundings**, and press **Create**.

:::{figure} images/new-project.png
:label: new-project-shot
:alt: The New project dialog with Rhode Island ticked
:width: 420px
The New project dialog.
:::

## 2. Choose your printer

The project opens as a [graph](concepts/graph.md). Each box is one step, from the region on the left to the finished files on the right.

Click **Print Settings**. Its settings appear on the left. Set **Target printer** to yours. If you don't have a Bambu Lab printer, choose **Other**, enter your bed size,
and follow the [PrusaSlicer steps](guides/slicing.md) later.

## 3. Run it

Press **Run all**. The app now downloads the data and works through the graph. The status at the foot of each box shows how far it is, and the log on the left tells you what it finds.

You can look around in the meantime. Click any finished node to see its result on the map below.

:::{figure} images/graph.png
:label: first-map-graph
:alt: The finished graph with the Forest node selected
All nodes are up to date. The Forest node is selected, so the map shows the forest.
:::

:::{dropdown} Going deeper: what the app decided
Click through the nodes, or read the log. With a 0.4 mm nozzle on 2026-12-24 it was:

- **Scale:** 1 : 587,852. The map is 82 × 118 km, neighbouring land and sea included. That's a smaller scale than the estimate in the dialog, which leaves out the margin.
- **Heights:** USGS 3DEP, 30 m cells, bare ground. The mesh has 158 m cells, so finer data wouldn't show.
- **Land cover:** Annual NLCD 2025
- **Water:** lakes and wide rivers of at least 1.5 km² from the National Hydrography Dataset, and rivers with a catchment of 220 km² or more from HydroRIVERS
- **Vertical exaggeration:** × 12. The highest point, 273 m, stands 5.6 mm above the sea.
:::

## 4. Look at it in 3D

Click **Build Tiles** and wait a moment for the preview. Drag to rotate, right-drag to move, and use the wheel to zoom.

:::{figure} images/preview.png
:label: first-map-preview
:alt: Build Tiles with the 3D preview of the Rhode Island tile
Build Tiles shows each tile as it will print. Grey is bare or built-up land, and the neighbouring states.
:::

Now try something: set **Vertical exaggeration** to 6, then to 20. The preview follows at once. Set it back to 0 for *suggested*, or keep what you like better.

## 5. Write the file

If you changed something, press **Run all** again. Only what depends on your change runs.

Click **Bambu 3MF**, select tile 1 in the list, and press **Open**. Your slicer starts with the map: coloured, with the right layer heights, and the prime tower beside it.
Assign your filaments, slice, and print. [](guides/slicing.md) has the details.

:::{figure} images/photos/rhode-island.svg
:label: photo-rhode-island
:alt: The finished Rhode Island print
The finished print.
:::

## 6. Give credit

Click **Citations & Info** for a page with your map's scale, colours, and the credits for its data.

## What next?

- Another place: [](guides/regions.md)
- Other colours, or fewer: [](guides/colours.md)
- A map that fits a picture frame: [](guides/framed-map.md)
- Something larger: [](guides/tiles-and-mounting.md)
