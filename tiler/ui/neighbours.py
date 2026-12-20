"""The land around a map, for an unmapped stage added to a project after it was made: taken from the template the project was made with
(REGION_TEMPLATE), as that template would have set it up. No Qt in here."""
import re

from tiler.core.sources import shared_folder
from tiler.ui import countries, greenland, svalbard, us_states

TEMPLATES = {r.NAME: r for r in (us_states, greenland, svalbard, countries)}    # each has neighbours(project) -> [(path, filter, SOURCES.md entry or None)]


def fill_unmapped(project):
    """Set the unmapped stage's sources (and filters) from the project's template, unless it has some already, and add what they need to
    SOURCES.md. Returns what was done, in words, or None if the template is unknown or names no land around."""
    if project.get("UNMAPPED_SOURCE", "", "prep"):
        return None
    recipe = TEMPLATES.get(project.get("REGION_TEMPLATE", "", "prep") or "")
    found = recipe.neighbours(project) if recipe else []
    if not found:
        return None
    files = [project.to_setting(shared_folder(project.folder) / path) for path, _, _ in found]
    wheres = [where for _, where, _ in found]
    project.set("UNMAPPED_SOURCE", files[0] if len(files) == 1 else files, "prep", "unmapped")
    if any(wheres):
        project.set("UNMAPPED_WHERE", wheres[0] if len(wheres) == 1 else wheres, "prep", "unmapped")
    _list(project, [entry for _, _, entry in found if entry])
    return f"Sources from the {recipe.NAME} template: " + ", ".join(path.rsplit("/", 1)[-1] for path, _, _ in found)


def _list(project, entries):
    """Add these entries to the project's SOURCES.md, those whose heading isn't there yet."""
    path = project.folder / "SOURCES.md"
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    have = set(re.findall(r"(?m)^## (.+?)\s*$", text))
    new = [e for e in entries if e.split("\n", 1)[0][3:].strip() not in have]
    if new:
        path.write_text((text.rstrip("\n") + "\n\n" if text.strip() else "") + "\n".join(new), encoding="utf-8", newline="\n")
