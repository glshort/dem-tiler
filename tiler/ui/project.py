"""A project folder (Projects/<name>/) as the app sees it: create, open, change settings, save. No Qt in here.

The two TOML files stay the only place settings are kept, so the command line and a text editor work on the same project. They are
edited in place: comments, order and untouched values stay exactly as they are."""
import os
import time
import re
from pathlib import Path

import tomlkit
from tomlkit.exceptions import TOMLKitError

from tiler.core.config import template_file
from tiler.core.graph import FILE as GRAPH
from tiler.core.sources import home_of

ROOT = Path(__file__).resolve().parents[2]   # repository folder
FILES = {"project": "project.toml", "prep": "prep.toml"}
TEMPLATES = {"project": ROOT / "configs" / "defaults.toml", "prep": ROOT / "configs" / "prep_defaults.toml"}

OPTIONAL_STAGES = ROOT / "configs" / "prep_optional.toml"
_HEADING = r"(?m)^(?=# -{10,} stage)"        # the comment line each stage starts with

# optional prep stages: the setting in project.toml that points the tiler at the result, and the result's name
STAGE_RESULTS = {"outer_border": ("BORDER_PATH", "outer_border.gpkg"), "tile_grid": ("GRID_PATH", "tile_grid.gpkg"),
                 "unmapped": ("UNMAPPED_PATH", "unmapped_mask.gpkg"), "all_veg": ("ALL_VEG_PATH", "all_veg_mask.gpkg"),
                 "crops": ("CROPS_PATH", "crops_mask.gpkg"),
                 "forest": ("FOREST_PATH", "forest_mask.gpkg"), "ice": ("SURFACE_ICE_PATH", "ice_mask.gpkg"),
                 "water": ("SURFACE_WATER_PATH", "water_mask.gpkg"), "bowties": ("BOWTIES_PATH", "bowties.gpkg"),
                 "mount_points": ("MOUNT_POINTS_PATH", "mount_points.gpkg"),
                 "layout_border": ("OVERHANG_PATH", "layout_border.gpkg")}
STAGE_ORDER = ("outer_border", "land_mask", "unmapped", "dem_collect", "dem", "cover_collect", "all_veg", "forest", "crops", "ice", "water_collect", "water",
               "tile_grid", "bowties", "mount_points", "layout_border", "info")

# what a new project starts with besides the defaults: the prep stages write these files, so their names are known
NEW_PROJECT_VALUES = {"DEM_PATH": "interim/dem.tif", "LAND_MASK_PATH": "interim/land_mask.gpkg",
                      "VERT_EXAG": ""}                       # "": the suggested one, until another is picked
MADE_UNLESS_GIVEN = ("outer_border", "tile_grid")     # stages a project starts with as long as it has no file of its own
NEW_PROJECT_STAGES = ("dem_collect", "cover_collect", "water_collect")      # and these, in new projects: heights, land cover and water found for the map

_RESERVED = {"con", "prn", "aux", "nul", *(f"{p}{i}" for p in ("com", "lpt") for i in range(1, 10))}


def _head(line):
    """'[name]' if the line starts a section, else ''."""
    m = re.match(r"\[\s*(\w+)\s*\]\s*(#.*)?$", line)
    return f"[{m[1]}]" if m else ""


def _start(lines, head):
    """First line of the comment block right above a section's [name] line."""
    while head > 0 and lines[head - 1].startswith("#"):
        head -= 1
        if re.match(_HEADING, lines[head]):
            break
    return head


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
    """Folders in `parent` that hold a project."""
    parent = Path(parent)
    return sorted((p for p in parent.iterdir() if (p / FILES["project"]).is_file() or (p / GRAPH).is_file()), key=lambda p: p.name.lower()) if parent.is_dir() else []


def _read(path):
    try:
        return path.read_bytes().decode("utf-8")         # bytes: keeps the file's own line endings
    except FileNotFoundError:
        raise ProjectError(f"{path} doesn't exist.")
    except (OSError, UnicodeDecodeError) as e:
        raise ProjectError(f"{path} can't be read: {e}")


def _from_template(which, name):
    text = _read(TEMPLATES[which]).replace("\r\n", "\n")
    return f"# {name}: " + text.split("\n#\n", 1)[1].removeprefix("# ")      # the template's own title gives way to the project's


def _replace(new, path, patience=3.0):
    """os.replace, but on Windows that is refused while a process of ours happens to read the file, which takes it an instant: try for a while."""
    end = time.monotonic() + patience
    while True:
        try:
            return os.replace(new, path)
        except PermissionError:
            if time.monotonic() > end:
                raise
            time.sleep(0.02)


def as_setting(folder, path):
    """A file as it is written in the settings: relative to the project folder if it is inside it, or if both are in the
    repository or in the same DEM-Tiler folder (then a copy of that works anywhere), always with / ."""
    path = Path(path).resolve()
    if any(path.is_relative_to(both) and folder.is_relative_to(both) for both in (ROOT, home_of(folder)) if both):
        return Path(os.path.relpath(path, folder)).as_posix()
    return (path.relative_to(folder) if path.is_relative_to(folder) else path).as_posix()


class Project:
    def __init__(self, folder):
        self.folder = Path(folder).resolve()
        self._text, self._doc = {}, {}
        for which, name in FILES.items():
            path = self.folder / name
            if which == "prep" and not path.exists():    # optional: the inputs may have been made some other way
                continue
            self._text[which] = _read(path)
            try:
                self._doc[which] = tomlkit.parse(self._text[which])
            except TOMLKitError as e:
                raise ProjectError(f"{path} is not valid TOML: {e}")

    @classmethod
    def create(cls, name, parent):
        """New project folder with both files filled from the defaults; what depends on the map is left empty."""
        check_name(name, parent)
        texts = {which: _from_template(which, name) for which in TEMPLATES}
        folder = Path(parent) / name
        folder.mkdir(parents=True)
        for which, text in texts.items():
            (folder / FILES[which]).write_bytes(text.encode("utf-8"))
        project = cls(folder)
        for key, value in NEW_PROJECT_VALUES.items():
            project.set(key, value)
        project.set("OUTPUT_FOLDER", project.default_output)
        project.add_missing_stages()
        for stage in NEW_PROJECT_STAGES:
            project.add_stage(stage)
        project.save()
        return project

    @property
    def name(self):
        return self.folder.name

    @property
    def default_output(self):
        """Folder for the tiles, unless the user names another."""
        return f"{self.name}_tiles"

    def has(self, which):
        return which in self._doc

    def add_prep(self):
        """Give a project without a prep.toml one, from the defaults. Written right away: the stages run from the file."""
        path = self.folder / FILES["prep"]
        text = _from_template("prep", self.name)
        try:
            with open(path, "xb") as fh:
                fh.write(text.encode("utf-8"))
        except OSError as e:
            raise ProjectError(f"{path} can't be created: {e}")
        self._text["prep"], self._doc["prep"] = text, tomlkit.parse(text)
        self.add_missing_stages()

    def add_missing_stages(self):
        """Have an outermost border and a tile grid made, if the project has none."""
        for stage in MADE_UNLESS_GIVEN:
            if not self.get(STAGE_RESULTS[stage][0]):
                self.add_stage(stage)

    def _section(self, key, which):
        return next((t for t in self._doc[which].values() if isinstance(t, dict) and key in t), None)

    def get(self, key, default=None, which="project"):
        """Value of a setting, whatever section it is in."""
        table = self._section(key, which)
        if table is None:
            return default
        value = table[key]
        return value.unwrap() if hasattr(value, "unwrap") else value

    def set(self, key, value, which="project", section=None):
        """Change a setting; `section` is needed only for one the file doesn't have yet."""
        table = self._section(key, which)
        if table is None:
            if section is None:
                raise KeyError(key)
            if value != "":                              # empty = not set, the same as leaving it out
                self._add(key, value, which, section)
            return
        if self.get(key, which=which) == value:
            return                                       # leaves e.g. 2000 and 2000.0 as written
        table[key] = value

    def _add(self, key, value, which, section):
        """New setting where the section has it as a commented-out example (its comment stays), else as the first line of its section (at the
        end, it would land below the next section's heading comments)."""
        line = f"{key} = {tomlkit.item(value).as_string()}"
        text = tomlkit.dumps(self._doc[which])
        nl = "\r\n" if "\r\n" in text else "\n"
        head = re.search(rf"(?m)^\[{re.escape(section)}\][^\r\n]*$", text)
        if head:
            end = (m.start() + head.end() if (m := re.search(r"(?m)^\[", text[head.end():])) else len(text))
            example = re.compile(rf"(?m)^#\s*{re.escape(key)}\s*=[^#\r\n]*(#[^\r\n]*)?$")
            if found := example.search(text, head.end(), end):
                written = line if not found[1] else f"{line:<34} {found[1]}"
                self._doc[which] = tomlkit.parse(text[:found.start()] + written + text[found.end():])
                return
        new, n = re.subn(rf"(?m)^(\[{re.escape(section)}\][^\r\n]*)(\r?\n|\Z)", lambda m: m[1] + nl + line + nl, text, count=1)
        self._doc[which] = tomlkit.parse(new if n else f"{text.rstrip()}{nl}{nl}{nl}[{section}]{nl}{line}{nl}")

    # ---------------------------------------------------------------- optional prep stages
    def has_stage(self, stage):
        return self.has("prep") and stage in self._doc["prep"]

    def stage_result(self, stage):
        """How project.toml names the result of an optional stage."""
        return f"{self.get('INTERIM_FOLDER', 'interim', 'prep').rstrip('/')}/{STAGE_RESULTS[stage][1]}"

    def tiler_uses(self, stage):
        """True if project.toml points at the stage's result, False if it names another file, None if it names none."""
        path = self.get(STAGE_RESULTS[stage][0])
        return self.to_path(path).resolve() == self.to_path(self.stage_result(stage)).resolve() if path else None

    def use_result(self, stage):
        self.set(STAGE_RESULTS[stage][0], self.stage_result(stage), section="paths")

    def add_stage(self, stage):
        """Put an optional stage's section into prep.toml, with its usual settings, where it belongs in the order of the stages. The tiler
        is pointed at the result unless it already uses another file."""
        block = next(b.rstrip() for b in re.split(_HEADING, _read(OPTIONAL_STAGES).replace("\r\n", "\n")) if f"\n[{stage}]\n" in b)
        text = tomlkit.dumps(self._doc["prep"])
        nl = "\r\n" if "\r\n" in text else "\n"
        lines = text.replace("\r\n", "\n").split("\n")
        at = len(lines)
        for later in STAGE_ORDER[STAGE_ORDER.index(stage) + 1:]:
            if f"[{later}]" in (heads := [_head(ln) for ln in lines]):
                at = _start(lines, heads.index(f"[{later}]"))
                break
        before, after = "\n".join(lines[:at]).rstrip(), "\n".join(lines[at:]).strip("\n")
        new = f"{before}\n\n\n{block}\n" + (f"\n\n{after}\n" if after else "")
        self._replace_prep(new.replace("\n", nl), {**self._doc["prep"].unwrap(), stage: tomlkit.parse(block).unwrap()[stage]})
        if stage in STAGE_RESULTS and self.tiler_uses(stage) is None:
            self.use_result(stage)

    def remove_stage(self, stage):
        """Take an optional stage out of prep.toml, with its settings, and its result out of project.toml. No other file is touched."""
        uses = self.tiler_uses(stage) if stage in STAGE_RESULTS else None
        text = tomlkit.dumps(self._doc["prep"])
        nl = "\r\n" if "\r\n" in text else "\n"
        lines = text.replace("\r\n", "\n").split("\n")
        heads = [_head(ln) for ln in lines]
        first = heads.index(f"[{stage}]") if f"[{stage}]" in heads else 0
        end = next((i for i in range(first + 1, len(lines)) if heads[i]), len(lines))
        while end > first + 1 and (not lines[end - 1].strip() or lines[end - 1].startswith("#")):
            end -= 1                                     # the next section's own heading stays
        while end < len(lines) and lines[end].startswith("#"):
            end += 1                                     # a switched-off setting right below the last one goes
        start = _start(lines, first)
        following = next((i for i in range(end, len(lines)) if heads[i]), None)
        if following is not None and _start(lines, following) == following:
            start = first                                # the next section has no heading of its own: this one is for both
        left = {k: v for k, v in self._doc["prep"].unwrap().items() if k != stage}
        before, after = "\n".join(lines[:start]).rstrip("\n"), "\n".join(lines[end:]).strip("\n")
        gap = "\n" if before.split("\n")[-1].startswith("#") else "\n\n\n"
        self._replace_prep((before + (gap + after if after else "")).rstrip("\n").replace("\n", nl) + nl, left)
        if uses:
            self.set(STAGE_RESULTS[stage][0], "")

    def _replace_prep(self, text, expected):
        """Take over an edited prep.toml, but only if it says exactly what it should: the file may be laid out in some unusual way."""
        try:
            doc = tomlkit.parse(text)
        except TOMLKitError:
            doc = None
        if doc is None or doc.unwrap() != expected:
            raise ProjectError("prep.toml is laid out in a way this app can't change. Add or remove the section in a text editor.")
        self._doc["prep"] = doc

    @property
    def modified(self):
        return any(tomlkit.dumps(d) != self._text[w] for w, d in self._doc.items())

    def unsaved(self, keys):
        """{setting of project.toml: its value now} of those that differ from the saved file; "" = left out."""
        saved = {k: v for table in tomlkit.parse(self._text["project"]).unwrap().values() if isinstance(table, dict) for k, v in table.items()}
        return {k: value for k in keys if (value := self.get(k, "")) != saved.get(k, "")}

    def changed_on_disk(self):
        """Names of the files that someone else (a text editor) changed since they were read."""
        out = []
        for which, text in self._text.items():
            try:
                same = _read(self.folder / FILES[which]) == text
            except ProjectError:
                same = False
            if not same:
                out.append(FILES[which])
        return out

    def save(self):
        """Write the files that have changes. Each one is replaced in one go, so a crash can't leave half a file."""
        for which, doc in self._doc.items():
            text = tomlkit.dumps(doc)
            if text == self._text[which]:
                continue
            path = self.folder / FILES[which]
            tmp = path.with_name(path.name + ".part")
            try:
                tmp.write_bytes(text.encode("utf-8"))
                _replace(tmp, path)
            except OSError as e:
                raise ProjectError(f"{path} can't be saved: {e}")
            self._text[which] = text

    def to_setting(self, path):
        return as_setting(self.folder, path)

    @property
    def slicer_template(self):
        """The Studio project the tiles take their printer settings from: the built-in one for its printer unless the project names another; None = none."""
        return template_file("BAMBU_TEMPLATE_3MF", self.get("BAMBU_TEMPLATE_3MF"), self.folder, self.get("TARGET_PRINTER"), self.get("SLICER"))

    def to_path(self, setting):
        """The file a path setting points to (None if empty)."""
        return self.folder / setting if setting else None
