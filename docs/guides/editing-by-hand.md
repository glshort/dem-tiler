---
title: Edit results by hand
---

Automatic results are a starting point. You can open any result in [QGIS](https://qgis.org), change it, and save it. The app notices when you come back.

**Open result**, in a node's panel, opens it. If the app doesn't find QGIS, set it with **File > Set QGIS path**.

## Edits that are kept

Four nodes expect to be edited. They keep your version even when something before them changes:

- **Outer Border**
- **Tile Grid**
- **Connectors**
- **Mounting Holes**

Only running the node itself replaces your version, and the app asks first.

## Edits to other results

You can edit other results too, a forest mask for example, and the nodes after it will use your version. But once such a node has to run again,
your changes would be lost. The app asks before it overwrites them.

For lasting changes, keep them in a file of your own: draw what to add or remove, load it with a **File** node, and combine it with **Union** or **Subtract**.

## Example: move a tile seam

1. Run **Tile Grid** and press **Open result**.
2. In QGIS, switch on *Toggle Editing* and choose the *Vertex Tool*. Turn on **Topological Editing** in the snapping toolbar, so that both neighbours move together.
3. Drag the corners, then save and stop editing.
4. Back in DEM Tiler, select **Tile Grid**. Outlines in red no longer fit the printer.

:::{note} Close the file in QGIS
On Windows, a file that is open in QGIS can't be replaced. If a node reports this, remove the layer from QGIS and run the node again.
:::
