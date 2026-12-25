---
title: Install
---

There is no installer yet. You download the program, set up Python once, and then start the app with a double click.

## What you need

- **A computer** with Windows, macOS 15 or later, or Linux. Large maps need several GB of memory for each tile that is built at the same time.
- **Disk space** for source data: a few hundred MB for a small state, tens of GB for very large or very detailed maps.
- **Python 3.12**, from [python.org](https://www.python.org/downloads/). Other versions are not supported.
- **A slicer**: Bambu Studio or PrusaSlicer.
- **Optional: [QGIS](https://qgis.org)**, free mapping software. You only need it to look at results in detail or to edit them by hand.

## 1. Get the program

On the [GitHub page](https://github.com/glshort/dem-tiler), choose **Code > Download ZIP** and unpack it somewhere permanent.
If you use git, clone it instead.

## 2. Set up Python

Open a terminal in the program's folder. In Windows Explorer: right-click in the folder, **Open in Terminal**.

::::{tab-set}
:::{tab-item} Windows
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```
:::
:::{tab-item} macOS / Linux
```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```
:::
::::

This puts everything into a folder called `.venv` inside the program's folder. If you move the program later, delete `.venv` and repeat this step.

## 3. Start the app

- **Windows:** double-click `DEM Tiler.bat`
- **macOS:** double-click `DEM Tiler.command`. This also works on Linux if your file manager runs scripts.
- **From a terminal:** `.\.venv\Scripts\python.exe -m tiler.ui` on Windows, `.venv/bin/python -m tiler.ui` elsewhere

## Where your files go

The app makes a folder called `DEM-Tiler` in your home folder when it first needs it:

| Folder | Contents |
|---|---|
| `DEM-Tiler/Projects` | One folder per map |
| `DEM-Tiler/Sources` | Downloaded data, shared by all maps, so nothing is downloaded twice |
| `DEM-Tiler/Templates` | Templates you save yourself |

Projects and sources belong together: to take a project to another computer, copy its folder into `DEM-Tiler/Projects` there. The app downloads the data
again, or you copy `Sources` too. Keep the files' modification times when copying, or the nodes will run again.

To use another place, such as a bigger drive, open the **App settings** tab before you make your first project. Existing files are not moved.

:::{dropdown} Going deeper: memory and speed
**App settings** has three numbers for how much happens side by side:

- **Parallel downloads**, for each node
- **Parallel nodes**
- **Parallel tiles / previews**

Each starts at 3. If the computer runs out of memory, lower the last two first. What a tile needs depends on how detailed its coast and
colour patches are, not only on its size.
:::

Next: [](first-map.md)
