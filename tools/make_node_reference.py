"""Writes the node reference of the docs (docs/reference/) from the node types themselves: what each does, its inputs, outputs and settings.

    python tools/make_node_reference.py

Run it after changing a node's label, about text, inputs or settings; tests/test_docs.py says when it is needed. Don't edit the pages by hand."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tiler.core import print_sizes                          # noqa: E402
from tiler.core.nodes.base import MENUS, SAME               # noqa: E402
from tiler.core.nodes import REGISTRY                       # noqa: E402

FOLDER = ROOT / "docs" / "reference"
NOZZLE = 0.4                                                # for the sizes that come from the nozzle
INTRO = {
    "Map": "What the map shows, how big it gets, and where its edge is.",
    "Data Sources": "Nodes that find and download source data, or take files of your own. See [](../data-sources.md) for who makes the data.",
    "Layers": "One node per painted layer. Each turns source data into shapes that are big enough to print.",
    "Filters": "Change a mask or a layer on its way to the next node. What goes in comes out: a layer stays a layer, with its filament.",
    "Terrain": "The heights.",
    "Tiles": "How the map is cut up, joined, mounted and painted, and the node that builds the tiles.",
    "Outputs": "Files for the slicer. They reuse the built tiles, so a second output or another printer doesn't build them again.",
}
TYPES = {"outline": "region", "print": "print settings", "frame": "outer border", "mask": "mask", "layer": "layer", "heights": "heights",
         "dataset.heights": "elevation data", "dataset.cover": "land cover data", "dataset.water": "water data", "dataset.glaciers": "glacier data",
         "grid": "tile grid", "connectors": "connectors", "holes": "mounting holes", "sheet": "layout border", "paint": "paint", "tiles": "built tiles",
         "files": "files", "info": "text page", SAME: "same as the input"}


def clean(text):
    """Text for a table cell: nothing in it may count as Markdown."""
    for a, b in (("\\", "\\\\"), ("|", "\\|"), ("*", "\\*"), ("_", "\\_"), ("<", "&lt;"), ("{", "\\{"), ("$", "\\$"), ("~", "\\~"), ("\n", " ")):
        text = text.replace(a, b)
    return text


def number(value, unit):
    return f"{value:g}{' ' + unit if unit else ''}"


def default(s):
    """What a setting is while it isn't set, in words."""
    if s.kind == "size":
        return f"auto ({print_sizes.nozzle_size(s, NOZZLE):.2g} {s.unit})" if s.lines else f"auto ({s.zero or 0})"
    if s.kind == "toggle":
        return "on" if s.default else "off"
    if s.kind == "choice":
        return dict(zip(s.choices, s.texts or s.choices)).get(s.default, str(s.default))
    if s.kind == "classes" and s.default is None:
        return "from the data"
    if isinstance(s.default, (list, tuple)):
        return ", ".join(f"{v:g}" if isinstance(v, (int, float)) else str(v) for v in s.default) or "empty"
    if isinstance(s.default, (int, float)):
        return s.zero if s.default == 0 and s.zero else number(s.default, s.unit)
    return str(s.default) or "empty"


def condition(s, settings):
    """When a setting shows at all."""
    if not s.only:
        return ""
    other, wanted = next(o for o in settings if o.key == s.only[0]), str(s.only[1])
    names = {str(c): str(t) for c, t in zip(other.choices, other.texts or other.choices)}
    if wanted == ">0":
        return f"Only with {other.label} above 0. "
    if wanted.startswith("!"):
        return f"Not with {other.label}: {names.get(wanted[1:], wanted[1:])}. "
    return f"Only with {other.label}: {names.get(wanted, wanted)}. "


def described(s, settings):
    text = condition(s, settings) + s.help
    if s.kind == "choice" and s.key != "year":
        text = f"{text.rstrip('. ')}{'. ' if text else ''}Choices: {', '.join(map(str, s.texts or s.choices))}"
    if s.zero and s.default != 0 and s.kind in ("number", "whole", "size"):
        text = f"{text.rstrip('. ')}{'. ' if text else ''}0 = {s.zero}"
    return text


def sockets(items, of_input):
    out = []
    for i in items:
        kinds = dict.fromkeys(TYPES[t] for t in ((i.type, *i.accepts) if of_input else (i.type,)))
        notes = [n for n, on in (("several", of_input and i.many), ("optional", of_input and not i.required)) if on]
        out.append(f"**{i.name.replace('_', ' ')}** ({' or '.join(kinds)}{''.join(', ' + n for n in notes)})")
    return ", ".join(out) or "none"


def node_text(cls):
    lines = [f"({cls.type.replace('_', '-')}-node)=", f"## {cls.label}", "", clean(cls.about), ""]
    inputs = sockets(cls.inputs, True)
    if cls.needs_frame:
        inputs = ("" if inputs == "none" else inputs + ", ") + "the outer border (automatic, no noodle)"
    lines += [f"- **Inputs:** {inputs}", f"- **Output:** {'one, by Kind: ' if cls.type == 'file' else ''}{sockets(cls.outputs, False)}"]
    if cls.editable:
        lines.append("- **Hand edits** to its result are kept, see [](../guides/editing-by-hand.md)")
    if cls.settings:
        lines += ["", "| Setting | Default | What it does |", "|---|---|---|"]
        lines += [f"| {clean(s.label)} | {clean(default(s))} | {clean(described(s, cls.settings))} |" for s in cls.settings]
    else:
        lines += ["", "No settings."]
    return "\n".join(lines) + "\n"


def pages():
    """{file name: text} of the whole reference."""
    out = {}
    for menu in MENUS:
        kinds = [c for c in REGISTRY.values() if c.menu == menu]
        head = f"---\ntitle: {menu}\n---\n\n% Made by tools/make_node_reference.py from the program itself. Don't edit it here.\n\n{INTRO[menu]}\n\n"
        out[menu.lower().replace(" ", "-") + ".md"] = head + "\n".join(node_text(c) for c in kinds)
    return out


if __name__ == "__main__":
    FOLDER.mkdir(parents=True, exist_ok=True)
    for name, text in pages().items():
        (FOLDER / name).write_text(text, encoding="utf-8", newline="\n")
        print(f"docs/reference/{name}")
