---
title: Heights and relief
---

Printed to true scale, most maps would look flat. At 1 : 1,000,000 a 1,000 m mountain is 1 mm tall. Relief maps therefore stretch the heights, which is
called {term}`vertical exaggeration`. At × 4 the same mountain is 4 mm tall.

## The four settings

All are in [Build Tiles](#build-tiles-node), and all show in the 3D preview before you build.

**Vertical exaggeration.** Left at *suggested*, the app works out a value from your map's relief. Flat places get a large one, mountains a small one.
Raise it for drama, lower it if peaks look like needles.

**Reference altitude.** Heights normally count from sea level. That's right for coasts, but a high plateau would then stand on a thick slab of plastic. *Lowest terrain*
starts at the map's lowest point instead. Use it for inland maps.

**Height curve.** 1 leaves heights alone. Below 1, low ground is raised while the highest peak stays put, so gentle hills show up beside high mountains.
Start near 0.8: small values make coasts very steep.

**Land lift above sea.** A small step at the shore, 0.24 mm, so that flat coasts stand out from the water.

:::{dropdown} Going deeper: how the suggestion is made
The suggestion aims for 4.9 mm on the print between low and high ground (the 1st and 99th percentile of land heights), with the highest point at most 15 mm above the reference. It picks from fixed steps
between × 1 and × 50.

4.9 mm is what looked right on one map, Alaska at × 4. Treat the suggestion as a starting point.

The height curve is $h' = h_{max} \cdot (h / h_{max})^c$, with $h_{max}$ the highest land of the *whole map*. Reference, curve and exaggeration are the same for
every tile, so neighbouring tiles always meet at the same height.
:::

:::{dropdown} Going deeper: sea, holes and lakes
- Everything outside the land masks is set to exactly 0 m. There is no sea floor.
- Land below sea level is raised to 2 m, so it doesn't turn into sea.
- Holes in the data are filled from their surroundings, up to 25 km from the nearest value.
- Lakes keep the height the elevation data gives them. They are painted, not cut in.
:::
