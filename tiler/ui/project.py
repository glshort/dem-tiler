"""A project folder (projects/<name>/) as the app sees it: create, open, change settings, save. No Qt in here.

The two TOML files stay the only place settings are kept, so the command line and a text editor work on the same project. They are
edited in place: comments, order and untouched values stay exactly as they are."""
import os
import re
from pathlib import Path

import tomlkit
from tomlkit.exceptions import TOMLKitError

ROOT = Path(__file__).resolve().parents[2]   # repository folder
PROJECTS = ROOT / "projects"
FILES = {"project": "project.toml", "prep": "prep.toml"}
TEMPLATES = {"project": ROOT / "configs" / "defaults.toml", "prep": ROOT / "configs" / "prep_defaults.toml"}

# what a new project starts with besides the defaults: the prep stages write these files, so their names are known
NEW_PROJECT_VALUES = {"DEM_PATH": "interim/dem.tif", "LAND_MASK_PATH": "interim/land_mask.gpkg", "OUTPUT_FOLDER": "tiles"}

_RESERVED = {"con", "prn", "aux", "nul", *(f"{p}{i}" for p in ("com", "lpt") for i in range(1, 10))}


class ProjectError(Exception):
    """Something the user has to fix; the text says what."""


def check_name(name, parent=PROJECTS):
    """Stop on project names that are taken or that some system can't use as a folder name."""
    if not name or name != name.strip() or name.startswith(".") or name.endswith("."):
        raise ProjectError("The name can't be empty, start or end with a space or a dot.")
    if any(c in '<>:"/\\|?*' or ord(c) < 32 for c in name):
        raise ProjectError('The name can\'t contain any of < > : " / \\ | ? *')
    if name.split(".")[0].lower() in _RESERVED:
        raise ProjectError(f"Windows doesn't allow a folder called {name}.")
    if Path(parent).is_dir() and name.lower() in (p.name.lower() for p in Path(parent).iterdir()):
        raise ProjectError(f"There is already a project called {name}.")


def list_projects(parent=PROJECTS):
    """Folders in `parent` that hold a project."""
    parent = Path(parent)
    return sorted((p for p in parent.iterdir() if (p / FILES["project"]).is_file()), key=lambda p: p.name.lower()) if parent.is_dir() else []


def _read(path):
    try:
        return path.read_bytes().decode("utf-8")         # bytes: keeps the file's own line endings
    except FileNotFoundError:
        raise ProjectError(f"{path} doesn't exist.")
    except (OSError, UnicodeDecodeError) as e:
        raise ProjectError(f"{path} can't be read: {e}")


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
    def create(cls, name, parent=PROJECTS):
        """New project folder with both files filled from the defaults; what depends on the map is left empty."""
        check_name(name, parent)
        texts = {}
        for which, template in TEMPLATES.items():
            text = _read(template).replace("\r\n", "\n")
            text = f"# {name}: " + text.split("\n#\n", 1)[1].removeprefix("# ")      # the template's own title gives way to the project's
            texts[which] = text
        folder = Path(parent) / name
        folder.mkdir(parents=True)
        for which, text in texts.items():
            (folder / FILES[which]).write_bytes(text.encode("utf-8"))
        project = cls(folder)
        for key, value in NEW_PROJECT_VALUES.items():
            project.set(key, value)
        project.save()
        return project

    @property
    def name(self):
        return self.folder.name

    def has(self, which):
        return which in self._doc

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
        """New setting as the first line of its section (at the end, it would land below the next section's heading comments)."""
        line = f"{key} = {tomlkit.item(value).as_string()}"
        text = tomlkit.dumps(self._doc[which])
        nl = "\r\n" if "\r\n" in text else "\n"
        new, n = re.subn(rf"(?m)^(\[{re.escape(section)}\][^\r\n]*)(\r?\n|\Z)", lambda m: m[1] + nl + line + nl, text, count=1)
        self._doc[which] = tomlkit.parse(new if n else f"{text.rstrip()}{nl}{nl}{nl}[{section}]{nl}{line}{nl}")

    @property
    def modified(self):
        return any(tomlkit.dumps(d) != self._text[w] for w, d in self._doc.items())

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
                os.replace(tmp, path)
            except OSError as e:
                raise ProjectError(f"{path} can't be saved: {e}")
            self._text[which] = text

    def to_setting(self, path):
        """A file as it is written in the settings: relative to the project folder if it is inside it, always with / ."""
        path = Path(path).resolve()
        return (path.relative_to(self.folder) if path.is_relative_to(self.folder) else path).as_posix()

    def to_path(self, setting):
        """The file a path setting points to (None if empty)."""
        return self.folder / setting if setting else None
