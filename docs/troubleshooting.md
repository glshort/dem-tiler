---
title: Troubleshooting
---

Start with the **log** at the bottom left: it says what each node did, and what went wrong. **Open debug output** in a node's panel shows on a map what
was dropped or filled.

## The app

**It doesn't start.** `.venv` is missing or incomplete, or was moved. Delete the folder and repeat [step 2 of the installation](install.md).

**My older project won't open.** Projects made before the node editor, with a `project.toml` but no `graph.toml`, can't be opened. Make the project again from a template.

## Running

**A node says "Waiting: file needed".** The file has to be downloaded in a browser. See [](#manual-downloads).

**A download fails.** Run the node again. Finished files are kept, and most partial ones continue where they stopped. If a site is down, try later or pick another provider.

**"sha256 mismatch".** The provider has published a new version. To accept it, delete the `size` and `sha256` lines of that file in the project's `SOURCES.md`.

**The computer runs out of memory or slows to a crawl.** Lower **Parallel tiles / previews** and **Parallel nodes** in App settings, then run again. Finished tiles are kept.

**A file can't be replaced.** It's open in QGIS or in the slicer. Close it there and run the node again.

**Everything is out of date again.** Something near the start of the chain changed: the region, the print size, the border or the nozzle. **Ctrl+Z** brings the old state back, and
its results count again as long as they haven't been replaced.

## The map

**Neighbouring land is missing, and there is sea instead.** Add an Unmapped Land Mask, see [](guides/regions.md).

**The map looks flat, or like a bed of needles.** Change **Vertical exaggeration** in Build Tiles, see [](concepts/heights.md).

**My inland map stands on a thick slab.** Set **Reference altitude** to *Lowest terrain* in Build Tiles.

**The coast looks like a cliff.** Coastal land really is high there, and the exaggeration multiplies it. Lower the exaggeration.

**An island is missing.** Far-off islands with less than 5 % of the land are left out. Set **Min. part share** in Outer Border to 0 to keep them all. The scale may get smaller.

**Rivers or lakes are missing.** They may be too small at this scale. Lower **Min. source polygon** and **Min. catchment** in Surface Water. Anything thinner than a printed line is still widened.

**A tile is outlined in red.** It doesn't fit the printer. Run Tile Grid again, or change your edits to it.

## Printing

**Bambu Studio shows no colours.** The file was opened as geometry only. Open it as a project.

**The first layers above the sea look rough or patchy.** Check in the slicer that the variable layer height is still there: 0.2 mm up to sea level, 0.08 mm above.

**Colours look stained.** Raise the flushing volumes, or set the prime volume mode back to *Default*, see [](guides/slicing.md).

**Keys don't fit.** Raise **Side clearance** in Connectors by 0.05 to 0.1 mm. This changes the pockets, so the tiles have to be built again. If the tiles are already printed, scale the
keys down slightly in the slicer.

## Still stuck?

Open an issue on [GitHub](https://github.com/glshort/dem-tiler/issues). Include the log, your `graph.toml`, and your operating system.
