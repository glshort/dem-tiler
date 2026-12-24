"""Region templates as graphs: the whole chain from Print Region to Build Tiles and Citations & Info, wired and laid out in columns, left to right
in the order things are made. The recipes (tiler/ui/us_states.py, greenland.py, svalbard.py, countries.py, custom_region.py) say what goes in;
this module puts it together. No Qt in here."""
import os
import re
import shutil
from datetime import date
from pathlib import Path
from typing import NamedTuple

import tomlkit
from tomlkit.exceptions import TOMLKitError

from tiler.core.fetch import LIST
from tiler.core.graph import FILE, NOT_IDS, Graph, GraphError, split
from tiler.core.sources import ROOT, home_of, shared_folder

COLUMN, ROW = 264, 144                 # canvas units, on its grid of dots (24): one box width and a gap; a box with up to three sockets and a gap
LAYERS = ("cropland", "all_vegetation", "forest")   # land cover layers, in paint order: first = bottom


def chain(folder, size_mm, region, *, border=None, unmapped=None, cover=(), glaciers=None, glacier_data=None, water_data=None, water=None,
          info=None):
    """A new graph (not saved) for a map of `region`, from its land to its tiles.

    region: settings of Print Region. border: of Outer Border (only those that differ from its defaults). unmapped: None = no Unmapped Land Mask,
    else its settings ({} = the land around the region). cover: land cover layers to have (types in LAYERS), from one Land Cover Data node.
    glaciers: None, or settings of Glaciers, with a source of its own. glacier_data: None, or settings of Glacier Data for it instead.
    water_data: None = no surface water, else settings of Surface Water Data. water: of Surface Water.
    info: of Citations & Info.

    Heights and the unmapped land's colour cover the unmapped land; the layers stay on the mapped land (as "Draw on unmapped land" off)."""
    g = Graph(folder)
    at = lambda col, row: (col * COLUMN, round(row * ROW / 24) * 24)

    def node(kind, node_id, place, values=None, **links):
        g.add(kind, node_id, at=at(*place))
        for name, sources in links.items():                 # inputs first in the file, then the settings
            for source in sources if isinstance(sources, list) else [sources]:
                g.connect(source, node_id, name)
        for key, value in (values or {}).items():
            g.set(node_id, key, value)
        return node_id

    node("region", "region", (0, 0), region)
    node("print", "print", (0, 1), {"size_mm": float(size_mm)})
    node("border", "border", (1, 0), border, outline="region", print="print")
    node("land_mask", "land", (1, 1.25), outline="region")
    extents = ["land"]
    if unmapped is not None:
        node("unmapped_land", "unmapped", (1, 2.5), unmapped, mapped_land="land")
        extents.append("unmapped")
    node("heights_data", "heights", (2, 0), extents=extents)
    node("dem", "dem", (3, 0), data="heights", extents=extents)

    layers, row = [], 1.25
    cover = [k for k in LAYERS if k in cover]
    if cover:
        node("cover_data", "cover", (2, row), extents="land")
    for kind in cover:
        layers.append(node(kind, {"cropland": "crops", "all_vegetation": "veg", "forest": "forest"}[kind], (3, row), data="cover", extents="land"))
        row += 1
    if water_data is not None:
        node("water_data", "water_data", (2, row), water_data, extents="land")
        layers.append(node("surface_water", "water", (3, row), water, data="water_data", extents="land"))
        row += 1
    elif water:
        raise GraphError("Surface Water without Surface Water Data")
    if glaciers is not None or glacier_data is not None:
        data = {} if glacier_data is None else {"data": node("glacier_data", "glacier_data", (2, row), glacier_data, extents="land")}
        layers.append(node("glaciers", "ice", (3, row), glaciers, **data, extents="land"))
        row += 1

    node("tile_grid", "grid", (4, 0))
    node("paint", "paint", (4, max(1.25, (1.25 + row - 1) / 2)), layers=layers, **({"unmapped": "unmapped"} if unmapped is not None else {}))
    node("build_tiles", "tiles", (5, 0), heights="dem", mapped_land="land", paint="paint", grid="grid")
    node("bambu_3mf", "bambu", (6, 0), tiles="tiles")
    node("info", "info", (5, 2), info)
    return g


def empty(folder, size_mm=300.0):
    """An empty project: the chain without layers, for land of your own (Print Region's source, not set yet)."""
    return chain(folder, size_mm, {})


def source(folder, path):
    """A file below the shared sources folder as a setting of a project in `folder`: relative where both lie in one storage folder."""
    return as_setting(Path(folder).resolve(), shared_folder(folder) / path)


def as_setting(folder, path):
    """A file as it is written in the settings: relative to the project folder if it is inside it, or if both are in the repository or in the same
    DEM-Tiler folder (then a copy of that works anywhere), always with / ."""
    path = Path(path).resolve()
    if any(both and path.is_relative_to(both) and folder.is_relative_to(both) for both in (ROOT, home_of(folder))):
        return Path(os.path.relpath(path, folder)).as_posix()
    return (path.relative_to(folder) if path.is_relative_to(folder) else path).as_posix()


# ---------------------------------------------------------------- templates of one's own
# <storage folder>/Templates/<name>/: graph.toml with a [template] table (name, about, kind = project | group, saved), the project's SOURCES.md, and
# the files of the project folder that its settings name (a land source of one's own, a hand-drawn grid). Never results. Settings that name the shared
# sources (../../Sources/...) stay as written: Templates/<name> is as deep as Projects/<name>, so they lead to the same place.
FILE_KINDS = ("vector", "vectors", "raster", "rasters", "mask", "masks", "edits")
KINDS = ("project", "group")
BAD_NAME = set('<>:"/\\|?*')


class Template(NamedTuple):
    name: str
    about: str
    kind: str                          # project or group
    saved: str                         # date, YYYY-MM-DD
    folder: Path


def templates_in(projects_folder):
    """The folder of one's own templates, next to that of the projects."""
    projects = Path(projects_folder)
    return projects.parent / ("templates" if projects.name == "projects" else "Templates")


def own_templates(folder, kind=None):
    """The templates in that folder (templates_in), by name; those that can't be read are left out."""
    found = []
    for sub in sorted(Path(folder).iterdir(), key=lambda p: p.name.casefold()) if Path(folder).is_dir() else ():
        try:
            about = tomlkit.parse((sub / FILE).read_bytes().decode("utf-8-sig")).get("template", {})
        except (OSError, UnicodeDecodeError, TOMLKitError):
            continue
        t = Template(str(about.get("name") or sub.name), str(about.get("about") or ""), str(about.get("kind") or "project"), str(about.get("saved") or ""), sub)
        if t.kind in KINDS and (kind is None or t.kind == kind):
            found.append(t)
    return found


def name_problem(name):
    name = name.strip()
    if not name:
        return "a name is needed"
    if BAD_NAME & set(name) or name.endswith(".") or name.lower() in NOT_IDS:
        return f"{name!r} can't be a folder name"
    return ""


def save_template(graph, folder, name, about="", group=None, replace=False):
    """The graph (or one group of it, with the links between its nodes) as a template in `folder`; returns it. replace: over one of that name."""
    if bad := name_problem(name):
        raise GraphError(bad)
    name = name.strip()
    target = Path(folder) / name
    if (target / FILE).exists() and not replace:
        raise GraphError(f"there is a template {name} already")
    doc = tomlkit.parse(graph.text)
    keep = graph.members(group) if group else graph.ids
    if group:
        if not keep:
            raise GraphError(f"{graph.group_label(group)} has no nodes")
        for node_id in [i for i in graph.ids if i not in keep]:
            del doc["nodes"][node_id]
        for node_id in keep:                                # links that lead out of the group go
            node = doc["nodes"][node_id]
            inputs = graph.links(node_id)
            left = {k: [x for x in v if split(x)[0] in keep] for k, v in inputs.items()}
            if left != inputs:
                node.pop("inputs", None)
                table = tomlkit.inline_table()
                many = {i.name for i in graph.kind(node_id).inputs if i.many} if graph.kind(node_id) else set()
                table.update({k: v if k in many else v[0] for k, v in left.items() if v})
                if table:
                    node["inputs"] = table
        for part, wanted in (("view", {*keep, group}), ("groups", {group})):
            for key in [k for k in doc.get(part, {}) if k not in wanted]:
                del doc[part][key]
        doc["groups"][group]["open"] = False
        doc.pop("swapped", None)
    info = tomlkit.table()
    info.update({"name": name, "about": about.strip(), "kind": "group" if group else "project", "saved": date.today().isoformat()})
    doc["template"] = info
    part = target.with_name(target.name + ".part")
    shutil.rmtree(part, ignore_errors=True)
    try:
        part.mkdir(parents=True)
        (part / FILE).write_bytes(tomlkit.dumps(doc).encode("utf-8"))
        for path in own_files(graph, keep):
            to = part / path.relative_to(graph.folder)
            to.parent.mkdir(parents=True, exist_ok=True)
            (shutil.copytree if path.is_dir() else shutil.copy2)(path, to)
        if not group and (graph.folder / LIST).is_file():
            shutil.copy2(graph.folder / LIST, part / LIST)
        if target.exists():
            shutil.rmtree(target)
        part.rename(target)
    except OSError as e:
        shutil.rmtree(part, ignore_errors=True)
        raise GraphError(f"the template can't be saved: {e}")
    return Template(name, about.strip(), "group" if group else "project", info["saved"], target)


def own_files(graph, ids):
    """The files and folders of the project folder that settings of these nodes name (a shapefile with the files that go with it); not results."""
    found = []
    for node_id in ids:
        kind = graph.kind(node_id)
        for s in kind.settings if kind else ():
            value = graph.raw(node_id).get(s.key)
            if s.kind not in FILE_KINDS or not value:
                continue
            for text in value if isinstance(value, list) else [value]:
                if not isinstance(text, str) or not text or Path(text).is_absolute():
                    continue
                path = graph.folder / text
                while not path.exists() and path.parent != graph.folder and path.is_relative_to(graph.folder):
                    path = path.parent                      # x.zip/y.shp: the packed file
                path = path.resolve()
                if path == graph.folder or not path.exists() or not path.is_relative_to(graph.folder) or path.is_relative_to(graph.interim):
                    continue
                found += [path] if path.is_dir() else sorted(p for p in path.parent.iterdir() if p.is_file() and p.name.split(".")[0] == path.name.split(".")[0])
    return list(dict.fromkeys(found))


def _copy_files(template, folder, overwrite):
    """The template's files (all but graph.toml) into a project folder; those there already are kept unless `overwrite`."""
    for path in sorted(template.folder.rglob("*")):
        to = Path(folder) / path.relative_to(template.folder)
        if path.is_dir() or path.name == FILE or to.exists() and not overwrite:
            continue
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, to)


def project_from(template, folder, size_mm=None):
    """A new project (saved) from a project template; size_mm: the print size, else the template's."""
    folder = Path(folder)
    if (folder / FILE).exists():
        raise GraphError(f"{folder} holds a project already")
    try:
        doc = tomlkit.parse((template.folder / FILE).read_bytes().decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError, TOMLKitError) as e:
        raise GraphError(f"the template {template.name} can't be read: {e}")
    doc.pop("template", None)
    graph = Graph(folder, tomlkit.dumps(doc))
    if size_mm is not None:
        for node_id in [i for i in graph.ids if graph.raw(i).get("type") == "print"]:
            graph.set(node_id, "size_mm", float(size_mm))
    try:
        folder.mkdir(parents=True, exist_ok=True)
        _copy_files(template, folder, overwrite=True)
    except OSError as e:
        raise GraphError(f"the template's files can't be copied: {e}")
    graph.save()
    return graph


def insert_group(graph, template, at):
    """A group template into a graph: its nodes with new ids where those are taken (forest -> forest_2), grouped, collapsed, its corner at `at`.
    Returns the new group's id. Files of the template that the project has already are kept."""
    try:
        doc = tomlkit.parse((template.folder / FILE).read_bytes().decode("utf-8-sig"))
        source = Graph(template.folder, tomlkit.dumps(doc))
    except (OSError, UnicodeDecodeError, TOMLKitError) as e:
        raise GraphError(f"the template {template.name} can't be read: {e}")
    group = next(iter(source.groups), None)
    ids = source.members(group) if group else source.ids
    places = [p for i in ids if (p := source.position(i))]
    x0, y0 = min((p[0] for p in places), default=0), min((p[1] for p in places), default=0)
    taken, new = {i.lower() for i in (*graph.ids, *graph.groups)}, {}
    for node_id in ids:
        base, n = re.sub(r"_\d+$", "", node_id), 1
        name = node_id
        while name.lower() in taken:
            n += 1
            name = f"{base}_{n}"
        taken.add(name.lower())
        new[node_id] = name
    for node_id in ids:
        raw, place = source.raw(node_id), source.position(node_id)
        graph.add(raw["type"], new[node_id], at=(at[0] + place[0] - x0, at[1] + place[1] - y0) if place else None, fresh=False)
        for key, value in raw.items():
            if source.kind(node_id) and key in source.kind(node_id).notes:
                graph.note(new[node_id], key, value)
            elif key not in ("type", "inputs"):
                try:
                    graph.set(new[node_id], key, value)
                except GraphError:                          # a setting this version doesn't have
                    pass
    for node_id in ids:
        for name, links in source.links(node_id).items():
            for link in links:
                node, socket = split(link)
                if node in new:
                    graph.connect(new[node] + (f".{socket}" if socket else ""), new[node_id], name)
    made = graph.group([new[i] for i in ids], label=source.group_label(group) if group else template.name)
    graph.move(made, *at)
    try:
        _copy_files(template, graph.folder, overwrite=False)
    except OSError as e:
        raise GraphError(f"the template's files can't be copied: {e}")
    return made


def save_new(graph, sources=None):
    """Writes a new project: its folder (which must not hold a project yet), graph.toml and, if given, the text of its SOURCES.md."""
    folder = Path(graph.folder)
    if (folder / FILE).exists():
        raise GraphError(f"{folder} holds a project already")
    folder.mkdir(parents=True, exist_ok=True)
    graph.save()
    if sources is not None:
        try:
            (folder / LIST).write_text(sources, encoding="utf-8", newline="\n")
        except OSError as e:
            raise GraphError(f"The list of sources can't be written: {e}")
    return folder
