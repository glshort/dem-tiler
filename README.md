# dem-tiler

Turns a DEM plus GIS masks into printable, colour-painted 3D map tiles (Bambu Studio 3MF projects).

## Setup

Needs Python 3.12 on Windows, macOS 15 or later, or Linux. Only tested on Windows so far. From this folder, create the environment and
activate it (needed again in every new terminal):

Windows (PowerShell):

```
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

macOS / Linux:

```
python3.12 -m venv .venv
source .venv/bin/activate
```

With uv, on any system, the first line is `uv venv --seed --python 3.12`. If PowerShell refuses to run `Activate.ps1`, skip it and type
`.\.venv\Scripts\python.exe` instead of `python` below.

Then, on every system:

```
python -m pip install -r requirements.txt
python -m pytest -n auto --dist worksteal
```

`-n auto` runs the tests side by side, one per processor thread; a number instead of `auto` sets how many, and without it they run one by one.

`.venv` is not in git and cannot be moved or copied; recreate it with the lines above. `environment.yml` is an optional conda
alternative (not tested).

## Run

Use the app: it creates projects, downloads their source data, and shows each project as a graph of nodes, from the region and print settings to the
tiles, with a map of each node's result and a 3D preview of every tile. Double-click `DEM Tiler.bat` (Windows) or `DEM Tiler.command` (macOS, and Linux
if the file manager runs scripts), or, from this folder with the environment activated:

```
python -m tiler.ui
```

New project starts from a region template (US states, countries of Europe and the Americas, Greenland, Svalbard, or polygons of your own) and writes the
whole chain into the project's `graph.toml`, with the sources it needs listed in its `SOURCES.md`. Nothing runs by itself: run a node, or Run all.

The app keeps projects and their sources in a folder called `DEM-Tiler`, with `Projects` and `Sources` in it. It is made in your own (home) folder unless
you pick another place in the tab App settings. How many downloads, nodes and tiles run side by side is set there, too.

All projects share the `Sources` folder, so each file is kept and downloaded once. A project only uses the files on its own list, also where a node names a
whole folder of tiles. If two downloads need the same file at the same time, one gets it and the other waits. The Sources tab shows what is there, which
projects use it, and removes what none of them lists.

The same from the command line (`<project>` is a project's folder, for instance `~/DEM-Tiler/Projects/Iowa`):

```
python -m tiler.core.graph <project> --status               # the state of every node
python -m tiler.core.graph <project>                        # run every node that is out of date
python -m tiler.core.graph <project> --to tiles --tiles 3 7 # up to one node; of Build Tiles, only these tiles
python -m tiler.core.fetch <project>                        # download what SOURCES.md lists and isn't there
```

Projects made before the node editor (`project.toml`, `prep.toml`) are listed but not opened; make the project again from a template.

A project folder can be copied to another place or computer (as `Projects/<name>` in a `DEM-Tiler` folder; its sources are downloaded again, or copy
`Sources/` too). Finished results are still recognised; keep the files' modification times when copying, or the nodes run again.

## Layout

| Path | Contents |
|---|---|
| `tiler/core/` | `graph.py` and `runner.py` (the graph and how it runs), `nodes/` (one module per node type), `templates.py` (new projects), `sources.py` (where projects and sources are), `fetch.py` (source data), `build_tiles.py` (the tiler), `config.py` (its settings), `common.py` (shared rules) |
| `tiler/ui/` | the desktop app (PySide6) |
| `configs/defaults.toml` | the tiler's settings that Build Tiles doesn't show |
| `assets/` | Bambu Studio projects, one per printer, that the tile files take their printer, filament and print settings from, unless a project names its own (`BAMBU_TEMPLATE_3MF`) |
| `DEM-Tiler/Projects/<name>/`, outside the repository | one project: `graph.toml` (its nodes and settings), `SOURCES.md` (what it needs from `Sources/`), `interim/<node>/` (each node's results) and its tiles |
| `DEM-Tiler/Sources/`, outside the repository | the source data of all projects, as downloaded |
| `tests/` | config checks and end-to-end builds of a small synthetic map (a few minutes) |
