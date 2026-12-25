---
title: Filters, groups and templates
---

Once you know the usual chain, these three let you adapt it and reuse your work.

## Filters

A filter changes a mask or layer on its way to the next node. Drag from a layer's output, let go over the background, and pick one.

| To | Use |
|---|---|
| Thicken thin shapes | Widen Narrow Parts, Grow |
| Remove clutter | Drop Small Pieces, Remove Narrow Parts, Fill Holes |
| Calm down an outline | Smooth, Close Gaps |
| Combine shapes | Union, Subtract, Intersect |

A filtered layer keeps its filament. Connect the filter's result to Paint in place of the layer's own. Details: [](../reference/filters.md).

## Groups

Select some nodes and press **Ctrl+G** to show them as one box. Double-click it to open or collapse it. Grouping only changes how the graph looks, never the results.

## Templates

- **A whole project:** **File > Save as template**. It then appears under **New project > My template**.
- **A group:** right-click it, **Save as template**. It then appears in the Add menu under **My Groups**.

A template holds the nodes, their settings, and any files of your own from the project folder that they use. It doesn't hold results or downloaded data. To use a project
template for another place, change **Places** or **Source** in Print Region.
