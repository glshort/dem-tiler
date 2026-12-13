# dem-tiler

Turns a DEM plus GIS masks into printable, colour-painted 3D map tiles (Bambu Studio 3MF projects).

## Setup

Needs Python 3.12. From this folder, in PowerShell:

```
py -3.12 -m venv .venv          # or, with uv:  uv venv --seed --python 3.12
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest
```

`.venv` is not in git and cannot be moved or copied; recreate it with the lines above. `environment.yml` is an optional conda
alternative (not tested).

## Run (from this folder)

```
.\.venv\Scripts\python.exe -m tiler.core.prep_inputs projects/alaska_prep.toml     # raw sources -> interim layers
.\.venv\Scripts\python.exe -m tiler.core.build_tiles projects/alaska.toml          # interim layers -> one 3MF per tile
```

When settings or inputs change, `build_tiles` deletes the whole `OUTPUT_FOLDER` and rebuilds it. Keep a copy of tiles you want to keep.

## Layout

| Path | Contents |
|---|---|
| `tiler/core/` | `prep_inputs.py`, `build_tiles.py`, `common.py` |
| `tiler/ui/` | user interface (not started) |
| `configs/defaults.toml` | every tiler setting, project-specific ones left empty; a template for now |
| `projects/<name>.toml` | one project's settings (`<name>_prep.toml` for the prep stages) |
| `projects/<name>/` | that project's sources, interim layers, masks and tiles (not in git) |
| `tests/` | end-to-end test on a small synthetic map |
