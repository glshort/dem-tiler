"""Bambu Lab printers and their plate sizes, from Bambu Studio 02.09's printer profiles (resources/profiles/BBL/machine: printable_area and
extruder_printable_area). Tiles need two nozzles on a multi-nozzle printer, so there the area that BOTH nozzles reach counts."""
import json
import zipfile
from dataclasses import dataclass


@dataclass(frozen=True)
class Printer:
    name: str                          # without "Bambu Lab"
    bed_w: float                       # whole bed, mm
    bed_d: float
    zone_w: float = None               # area every nozzle reaches, and where it starts (from the left edge); None = the whole bed
    zone_x: float = None

    @property
    def size(self):
        """Usable width and depth for a tile."""
        return self.zone_w or self.bed_w, self.bed_d

    @property
    def label(self):
        return f"{self.name} ({self.size[0]:g} x {self.size[1]:g})"

    @property
    def settings(self):
        """The same as project.toml settings. DUAL_X_MM is left empty when the area is centred on the bed."""
        w, d = self.size
        x = "" if self.zone_x is None or self.zone_x == (self.bed_w - w) / 2 else self.zone_x
        return {"BED_W_MM": self.bed_w, "BED_D_MM": self.bed_d, "DUAL_W_MM": w, "DUAL_D_MM": d, "DUAL_X_MM": x}


PRINTERS = (
    Printer("A1 mini", 180.0, 180.0),
    Printer("A1", 256.0, 256.0),
    Printer("A2L", 330.0, 320.0),
    Printer("P1P", 256.0, 256.0),
    Printer("P1S", 256.0, 256.0),
    Printer("P2S", 256.0, 256.0),
    Printer("P3C", 256.0, 256.0),
    Printer("X1", 256.0, 256.0),
    Printer("X1 Carbon", 256.0, 256.0),
    Printer("X1E", 256.0, 256.0),
    Printer("X2D", 256.0, 256.0, 235.5, 20.5),
    Printer("H2S", 340.0, 320.0),
    Printer("H2D", 350.0, 320.0, 300.0, 25.0),
    Printer("H2D Pro", 350.0, 320.0, 300.0, 25.0),
    Printer("H2C", 330.0, 320.0, 300.0, 25.0),
    Printer("H3C", 330.0, 320.0),
)


def template_printer(path):
    """Name of the printer a Bambu Studio project (.3mf) was saved for, without "Bambu Lab"; None if it doesn't say."""
    try:
        with zipfile.ZipFile(path) as z:
            return json.loads(z.read("Metadata/project_settings.config"))["printer_model"].removeprefix("Bambu Lab ")
    except Exception:                  # no such file, not a project, ...: the tiler itself copes with that too
        return None


def current_printer(project):
    """The printer whose sizes the project uses: the named one, else the one its Studio template is for. None if the sizes are nobody's
    (edited by hand) or fit several."""
    same = [p for p in PRINTERS if all((project.get(k) or "") == v for k, v in p.settings.items())]
    for name in (project.get("TARGET_PRINTER"), template_printer(project.to_path(project.get("BAMBU_TEMPLATE_3MF")))):
        for p in same:
            if p.name == name:
                return p
    return same[0] if len(same) == 1 else None
