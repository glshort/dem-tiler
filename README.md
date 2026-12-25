# dem-tiler

Turns elevation and map data into colour relief maps you can 3D print: pick a place and a print size, and get tiles that open in Bambu Studio or PrusaSlicer.

**[Documentation](https://glshort.github.io/dem-tiler/)**: [install](https://glshort.github.io/dem-tiler/install/),
[your first map](https://glshort.github.io/dem-tiler/first-map/), guides, and every node and setting.

![Preview of a relief map of Rhode Island](docs/images/rhode-island.png)

## Setup

Needs Python 3.12 on Windows, macOS 15 or later, or Linux. Used on Windows; on macOS and Linux only the automatic tests are run. From this folder:

Windows (PowerShell):

```
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

macOS / Linux:

```
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

With uv, on any system, the first line is `uv venv --seed --python 3.12`. `.venv` is not in git and can't be moved or copied; make it again with these lines.
`environment.yml` is an optional conda alternative (not tested).

## Run

Double-click `DEM Tiler.bat` (Windows) or `DEM Tiler.command` (macOS, and Linux if the file manager runs scripts), or type `python -m tiler.ui` with the Python in `.venv`.

Projects and downloaded data go to a folder called `DEM-Tiler` in your home folder, unless you pick another place in the App settings tab.

For the command line, the code's layout, the tests and how to build the docs, see [For developers](https://glshort.github.io/dem-tiler/developers/).
