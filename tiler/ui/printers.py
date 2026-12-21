"""The printer a project of project.toml uses; the printers themselves are in core/printers.py."""
from tiler.core.config import template_printer  # noqa: F401  (here too, for the app)
from tiler.core.printers import PRINTERS, Printer  # noqa: F401  (here too, for the app)


def current_printer(project):
    """The printer whose sizes the project uses: the named one, else the one its Studio template is for. None if the sizes are nobody's
    (edited by hand) or fit several."""
    same = [p for p in PRINTERS if all((project.get(k) or "") == v for k, v in p.settings.items())]
    for name in (project.get("TARGET_PRINTER"), template_printer(project.slicer_template)):
        for p in same:
            if p.name == name:
                return p
    return same[0] if len(same) == 1 else None
