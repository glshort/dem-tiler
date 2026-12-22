"""Project folders (Projects/<name>/) as the app sees them: names, and which folders hold a project. No Qt in here."""
from pathlib import Path

from tiler.core.graph import FILE as GRAPH

OLD = "project.toml"               # the settings of a project from before the node editor: listed, so it isn't missed, but not opened
_RESERVED = {"con", "prn", "aux", "nul", *(f"{p}{i}" for p in ("com", "lpt") for i in range(1, 10))}


class ProjectError(Exception):
    """Something the user has to fix; the text says what."""


def check_name(name, parent):
    """Stop on project names that are taken or that some system can't use as a folder name."""
    if not name or name != name.strip() or name.startswith(".") or name.endswith("."):
        raise ProjectError("The name can't be empty, start or end with a space or a dot.")
    if any(c in '<>:"/\\|?*' or ord(c) < 32 for c in name):
        raise ProjectError('The name can\'t contain any of < > : " / \\ | ? *')
    if name.split(".")[0].lower() in _RESERVED:
        raise ProjectError(f"Windows doesn't allow a folder called {name}.")
    if Path(parent).is_dir() and name.lower() in (p.name.lower() for p in Path(parent).iterdir()):
        raise ProjectError(f"There is already a project called {name}.")


def list_projects(parent):
    """Folders in `parent` that hold a project, of either kind."""
    parent = Path(parent)
    return sorted((p for p in parent.iterdir() if (p / OLD).is_file() or (p / GRAPH).is_file()), key=lambda p: p.name.lower()) if parent.is_dir() else []


def not_a_graph(folder):
    """Why a folder without graph.toml can't be opened, in words."""
    folder = Path(folder)
    if (folder / OLD).is_file():
        return (f"{folder.name} is a project from before the node editor (project.toml, prep.toml). This version only opens node projects "
                f"(graph.toml) and doesn't convert old ones: make a new project for the same map.")
    return f"{folder} holds no project (no graph.toml)."
