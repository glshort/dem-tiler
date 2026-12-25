---
title: Choose a region
---

**File > New project** offers four ways to start.

| Start with | Use it for |
|---|---|
| Region template | A country, state or province from the list |
| Custom region | An area you have drawn or downloaded yourself |
| My template | A project you saved as a template |
| Empty project | A chain without colour layers, for land data of your own |

## Region templates

Search by name or code, then tick the place. There are templates for:

- **US states**, one or several together
- **Countries** of Europe, North America and South America
- **States and provinces** of 76 of those countries, one or several of the same country
- **Greenland** and **Svalbard**, with their own polar data

Untick **Recipes only** to see the rest of the world. Grey places have no template yet: use a custom region for them.

### Map edge

- **Region + surroundings** shows neighbouring land in one plain colour, with sea all round and the map's edge about 20 mm off the coast.
- **Region Only** cuts the map along the place's own outline. Coastal places can keep a strip of sea.

## A region of your own

Choose **Custom region** and pick a GeoPackage (`.gpkg`) with the area as polygons. Its outline becomes the map's edge. It can be anything:
an island, a watershed, a national park, a circle around your house.

:::{dropdown} Never made one? Draw an area in QGIS
1. Install [QGIS](https://qgis.org) and open it. Double-click **XYZ Tiles > OpenStreetMap** in the Browser panel for a background map.
2. **Layer > Create Layer > New GeoPackage Layer**. Choose a file name, geometry type **Polygon**, and the project's coordinate system.
3. Click the pencil (*Toggle Editing*), then *Add Polygon Feature*. Click around your area; right-click to finish.
4. Click the pencil again and save.
5. In DEM Tiler, pick that file.
:::

:::{dropdown} Going deeper: what a custom region sets up
- The file is copied into the project folder and used as the land source of Print Region.
- The coast margin is 0, so the outline itself is the map's edge, and every separate piece is kept.
- The projection is chosen from the extent. Change it in Print Region if you need another.
- Heights, land cover, lakes and glaciers are found by the data nodes. Rivers drawn as lines need a source of your own: **River lines** in
  [Surface Water](#surface-water-node). HydroRIVERS works well, because its catchment field is what **Min. catchment** expects.
:::

## Adding surroundings later

Add an **Unmapped Land Mask** node, and connect *mapped land* from Mapped Land Mask. Connect its result to Elevation Data, Elevation Model and the *unmapped*
input of Paint. Then raise **Coast margin** in Outer Border: with a margin of 0 there is no room for neighbours.

To colour the neighbouring land like the rest instead of in one colour, also connect the Unmapped Land Mask to the *extents* of the layers and of their data nodes.
