---
title: Build, slice and print
---

## Build the files

1. Select **Build Tiles**. The list shows every tile. Click one for a 3D preview made from your data before anything is built.
2. Adjust heights and colours until you like it. See [](../concepts/heights.md) and [](colours.md).
3. Select the output node, **Bambu 3MF** or **Prusa 3MF**, tick what you want, and press **Build**.

**Open** starts your slicer with the selected file. **Show folder** takes you to all of them, in `tiles/bambu` or `tiles/prusa` in the project folder.

:::{tip} Print one tile first
Build and print the tile with the most going on before you print the rest. Colours and relief look different in plastic than on the screen.
:::

## Bambu Studio

Pick your printer in **Print Settings**. Each file is a complete project with printer, filaments, colours, layer heights and prime tower set.

1. Open the file. If Bambu Studio asks, open it **as a project**, not as geometry only.
2. Assign the filaments to the spools you have loaded.
3. Slice. Look through the layers: up to sea level they should be 0.2 mm, above it 0.08 mm.
4. Print.

The built-in settings are made for a 0.4 mm nozzle and matte PLA.

:::{dropdown} Use your own print settings
In Bambu Studio, set up printer, filaments and process the way you like, in the same slot order as your map. Save any project as a `.3mf`, and select it as **Slicer template** in Print
Settings. The app copies all settings from it and ignores its models.
:::

## PrusaSlicer

PrusaSlicer files are painted too, but use whatever printer profile is active in PrusaSlicer.

1. In **Print Settings**, choose **Other** as target printer and type in your bed size.
2. Add a **Prusa 3MF** node from the menu **Outputs** and connect *tiles*. Remove the Bambu node if you don't need it.
3. Optional: in PrusaSlicer, **File > Export > Export Config**, and select that file as **PrusaSlicer config**. The app then knows your filament colours, number of tools and wipe tower size.
4. In PrusaSlicer, pick your multi-material profile, open the tile and slice.

:::{warning}
PrusaSlicer output has had far less use than Bambu's. Check the colours and layer heights in the slicer's preview before you print.
:::

## Another printer later

Add a second output node instead of changing the first. The tiles are built only once, so extra files take little time. The tile grid still follows the printer in **Print Settings**, so
the tiles have to fit both.

:::{dropdown} Going deeper: settings that matter for relief maps
- **Wall generator: Arachne.** Thin rivers and ridges depend on it.
- **Variable layer height** comes with the file. Don't reset it.
- **Flush into infill: off.** The map's colours are shallow, and the wrong colour can shine through.
- **Prime volume mode: Saving** (Bambu) keeps the prime tower small. If a light colour looks stained next to a dark one, set it back to *Default*, and make sure the larger tower still fits.
:::
