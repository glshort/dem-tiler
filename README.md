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

## Run (from this folder, environment activated)

```
python -m tiler.core.fetch <project>                        # download the raw sources
python -m tiler.core.prep_inputs <project>/prep.toml        # raw sources -> interim layers
python -m tiler.core.build_tiles <project>/project.toml     # interim layers -> one 3MF per tile
```

`<project>` is the folder of a project, for instance `~/DEM-Tiler/Projects/Alaska`. The repository comes without any: the app makes them.

`fetch` gets what is listed in the project's `SOURCES.md` and isn't there yet, checks it, and says how to get by hand what a program can't
download (an account is needed, for instance). Stopped downloads go on where they were. `--status` only says what is there, `--only` picks datasets.

All projects share one folder for these downloads, `Sources` next to `Projects`, so each file is kept and downloaded once. A project only uses the files on its
own list, also where its settings name a whole folder of tiles. If two downloads need the same file at the same time, one gets it and the other waits.
Before you delete anything in there, look whether another project's `SOURCES.md` lists it.

`prep_inputs` with `--status` only says which stages are out of date.

No ocean border (the outline of the map) or tile grid yet? Two prep stages make them: a smooth line around the land, and a first grid along latitudes
and longitudes that fits the target printer, to be refined in QGIS. New projects made in the app have both; by hand, copy `[ocean_border]` and `[tile_grid]` from
`configs/prep_optional.toml` and set `OCEAN_PATH` and `GRID_PATH` to their results.

To join the tiles, the `[bowties]` stage places bow-tie connectors along the edges they share; the tiler cuts the pockets into their backs and writes a file with the keys to print.

To screw the tiles to a board, the `[mount_points]` stage places a few holes in the back of every tile, in the corners and clear of the connectors
(`MOUNT_POINTS_PATH`; points of your own work too). To mark where the screws go, the tiler can also make a layout: flat sheets with the same holes cut
through, one plate per tile in `layout.3mf`. Its outline comes from the `[layout_border]` stage; tick Layout in the app's list of tiles, or run
`build_tiles` with `--tiles layout`. Its numbers are stencils, so nothing falls out of them. The keys of the connectors are an item of that list too
(Bowties, or `--tiles bowties`).

For a map of one or more US states (the lower 48 and DC), the app fills in a whole project: New project > US states. It lists the source data each
state needs, ready to download, and sets the projection, the layers and the rivers to suit the print size. States with a coast can get a strip of sea.

Or use the app: it creates projects, downloads their source data, edits their settings, runs the prep stages and builds the tiles you pick from a list, with a 3D preview of what each one will look like. Double-click
`DEM Tiler.bat` (Windows) or `DEM Tiler.command` (macOS, and Linux if the file manager runs scripts), or:

```
python -m tiler.ui
```

The app keeps new projects and their sources in a folder called `DEM-Tiler`, with `Projects` and `Sources` in it. It is made in your own (home) folder unless you pick
another place in the tab App settings; pick this repository's folder to work with the projects in here. How many downloads, stages and tiles run side by side is set
there, too. The commands above find the sources by themselves: next to the folder the project lies in.

`build_tiles --status` says which tiles are built and up to date; `--tiles 3 7` builds only those and leaves the others as they are.

If settings or inputs changed since the tiles in `OUTPUT_FOLDER` were built, `build_tiles` without `--tiles` stops. Run it with `--rebuild` to
delete that whole folder and build every tile again. (`RESUME = false` in `project.toml` does that on every run, without asking.)

A project folder can be copied to another place or computer (as `Projects/<name>` in a `DEM-Tiler` folder; its sources are downloaded again, or copy
`Sources/` too; pick the slicer templates again if this repository lies somewhere else there). Finished tiles are still recognised; keep the files' modification times
when copying, or the prep stages run again.

## Layout

| Path | Contents |
|---|---|
| `tiler/core/` | `sources.py` (where projects and sources are), `fetch.py` (source data), `prep_inputs.py`, `build_tiles.py`, `config.py` (tiler settings), `common.py` (shared rules) |
| `tiler/ui/` | the desktop app (PySide6) |
| `configs/defaults.toml` | every tiler setting, project-specific ones left empty; what a new project starts with (`prep_defaults.toml`: the same for the prep stages, `prep_optional.toml`: the ones a map may not need) |
| `assets/` | Bambu Studio projects (H2D) the tile files take their printer, filament and print settings from; shared by all projects |
| `DEM-Tiler/Projects/<name>/`, outside the repository | one project: `project.toml` (tiler settings), `prep.toml` (prep stages), `SOURCES.md` (what it needs from `Sources/`), and its interim layers, masks and tiles |
| `DEM-Tiler/Sources/`, outside the repository | the source data of all projects, as downloaded |
| `tests/` | config checks and end-to-end builds of a small synthetic map (a few minutes) |
