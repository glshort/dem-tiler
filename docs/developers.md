---
title: For developers
---

DEM Tiler is written in Python: a core without any user interface, and a desktop app (PySide6) that runs the core as separate processes. The code is on
[GitHub](https://github.com/glshort/dem-tiler), dedicated to the public domain (CC0).

## Command line

The app does nothing you can't do from a terminal. `<project>` is a project's folder:

```bash
python -m tiler.core.graph <project> --status                # state of every node
python -m tiler.core.graph <project>                         # run what is out of date
python -m tiler.core.graph <project> --to bambu --tiles 3 7  # one node and what it needs, only these tiles
python -m tiler.core.fetch <project>                         # download what SOURCES.md lists
```

`--to` takes a node's id as in `graph.toml`. `--help` lists all options.

## Code layout

| Path | Contents |
|---|---|
| `tiler/core/graph.py`, `runner.py` | The graph file, and how it runs |
| `tiler/core/nodes/` | Node types, one or more per module |
| `tiler/core/build_tiles.py` | Meshes, painting, 3MF files |
| `tiler/core/*_catalog*` | Data providers and the rules that choose between them |
| `tiler/ui/` | The app, including the region templates |
| `configs/` | Defaults, and the lists of regions and data files |
| `tools/` | Scripts that make the files in `configs/`, `assets/printers/` and the node reference |

## Add a node type

A node type is a class in `tiler/core/nodes/` with a `type`, a `label`, a `menu`, its `inputs`, `outputs` and `settings`, and a `run` method. Import its module in
`nodes/__init__.py`. The Add menu, the settings panel and the checks follow from the class. `filters.py` has the shortest examples.

- Raise `version` when the same input gives a different result, so that old results count as out of date.
- A node gets its paths and settings from `ctx`, and never looks for other nodes itself.

## Tests

```bash
python -m pytest -n auto --dist worksteal
```

They build a small synthetic map and need no downloads. GitHub runs them on Windows, macOS and Linux.

## These docs

The pages are [MyST Markdown](https://mystmd.org) in `docs/`. With [Node.js](https://nodejs.org) installed:

```bash
npm install -g mystmd
cd docs
myst start
```

The node reference comes from the code. After changing a node's texts or settings, run `python tools/make_node_reference.py`. A test fails if you forget.
