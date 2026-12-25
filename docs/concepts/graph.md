---
title: The graph
---

A project is a {term}`graph`: boxes called *nodes*, joined by lines called *noodles*. Each node does one job and hands its result to the nodes on its right.
If you have used node editors in Blender or similar programs, you know the idea already.

:::{figure} ../images/graph.png
:label: graph-shot
:alt: The Graph tab with the Rhode Island project
A project in the Graph tab. Top left: settings of the selected node, with the log below. Top right: the graph. Bottom right: the result of the selected node.
:::

A new project comes with a complete graph. You can make a map without adding or removing anything.

## The usual chain

1. **Print Region** and **Print Settings** say what to map, how large, and for which printer.
2. **Outer Border** draws the edge of the map. This fixes the scale.
3. The **land masks** separate land from sea.
4. **Data nodes** find and download heights, land cover, water and glaciers.
5. **Elevation Model** and the **layer nodes** turn them into terrain and colour patches.
6. **Tile Grid** cuts the map up; **Paint** puts the layers in order.
7. **Build Tiles** makes the 3D models; **Bambu 3MF** or **Prusa 3MF** writes the files.

## Running

Nothing runs by itself. **Run all** brings everything up to date. **Run to here** runs the selected node and whatever it needs. Only nodes that are out of
date run, so a small change is usually quick.

| Status | Meaning |
|---|---|
| Not run yet | No result yet |
| Up to date | The result matches the current settings |
| Out of date | Something it depends on has changed since |
| Waiting for ... | An earlier node has to run first, or a file has to be downloaded by hand |
| Queued, Running | Part of the current run |
| Error | It failed. The log says why |

**Stop** in a node's panel ends that node only; **Stop all** ends the run. Finished nodes keep their results.

Every change is saved at once. **Ctrl+Z** undoes, **Ctrl+Y** redoes. You can change the graph while it runs; the run goes on with the graph as it was.

## Working on the canvas

| To | Do this |
|---|---|
| Move around, zoom | Drag the background, mouse wheel |
| Show everything | **F** |
| Add a node | **Tab**, or right-click the background |
| Connect | Drag from one socket to another. Sockets that fit light up |
| Add a node already connected | Drag from a socket and let go over the background |
| Disconnect | Drag the noodle off its input, or click it and press **Delete** |
| Select several | **Ctrl**-click, or **Shift**-drag a box |
| Group the selected nodes | **Ctrl+G** |

Most nodes that need the map's edge and scale get them automatically, without a noodle.

:::{dropdown} Going deeper: files and what "up to date" means
The graph is stored as text in the project's `graph.toml`, which you can edit in a text editor while the app is open. Each node's results are in
`interim/<node>/`: vectors as GeoPackage, rasters as GeoTIFF. Many nodes also write a `debug.gpkg` that shows what was dropped, filled or clipped
(**Open debug output**).

Each node records what its result was made from: its settings, its inputs, its source files, and the version of its method. A node is out of date when any of these differ.
Things that don't affect a result, such as names, positions and groups, never put anything out of date.
:::

## See also

- [](../guides/reuse.md): groups, filters and templates
- [](../reference/map.md): every node and setting
