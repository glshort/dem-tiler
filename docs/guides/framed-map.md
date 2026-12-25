---
title: Make a map for a picture frame
---

The **Frame Picker** makes the map exactly as large as a frame's opening, and lets you place that rectangle on the map by dragging it.

:::{figure} ../images/photos/framed-angle.svg
:label: photo-framed-angle
:alt: The framed Inside Passage print seen at an angle
The map stands proud of its flat backer, which sits behind the frame.
:::

## 1. Measure the frame

Measure the **opening from the front**: the part you can see through. The size on the label is usually the recess at the back, which is larger.
Measure the recess as well. The flat rim behind the frame, the {term}`backer`, has to fit in it.

## 2. Swap in the Frame Picker

Make a project as usual. Then right-click the **Outer Border** node and choose **Replace with Frame Picker**. The tile grid switches to straight lines, which suit a frame.

## 3. Enter the sizes

| Setting | Meaning |
|---|---|
| Opening width, height | What you measured from the front |
| Clearance | Gap between map and frame, on each side |
| Backer | Width of the flat rim behind the frame, on each side |
| Raise map above backer | Lifts the map into the opening, so it sits closer to the front of the frame |

A new Frame Picker starts with the largest opening your printer can make in one piece, with a 5 mm backer and the map raised by 1 mm.

:::{important}
Opening + 2 × backer must fit the recess, in both directions.
:::

## 4. Place the box

Select the Frame Picker. The map below the graph shows your region with a red box.

- **Drag the box** to move it, or a **corner** to resize it. Its proportions stay those of the frame.
- **Fit to region** goes back to showing everything.
- Type a **scale** for a round number, such as 1 : 2,000,000.
- **Swap width / height** turns the frame on its side.

:::{figure} ../images/frame-picker.png
:label: frame-picker-shot
:alt: The Frame Picker with its box on Rhode Island
The box is the terrain; the dashed line around it is the backer.
:::

If north looks tilted, press **Center projection here** in the settings panel. North is then up in the middle of the box.

Land outside your region prints as sea unless there is an **Unmapped Land Mask** in the graph. *Region + surroundings* includes one.

## 5. Add a card

The **Citations & Info** node collects the map's scale, sizes, colours and data credits on one page, with short texts to start from. It gives you the facts; the story
is up to you. This is the card for the framed print above:

> **Alaska's Inside Passage**
>
> 1:2,000,000 scale
>
> Sheltered from the open Pacific by over 1,000 islands, these waters have been home to the Tlingit and Haida for thousands of years. From the late 1700s, Russian,
> British and American traders came here for sea otter pelts. Today, ferries and cruise ships call at Ketchikan, Sitka and Juneau, the state's capital.

:::{figure} ../images/photos/card.svg
:label: photo-card
:alt: The printed card next to the framed map
The finished card.
:::

:::{tip}
If you sell, exhibit or publish the map, check which credits the data asks for. Citations & Info lists them. The back of the frame is a good place for them.
:::
