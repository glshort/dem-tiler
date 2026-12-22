"""Makes assets/printers/: the two slicer templates (tiles, layout) for every Bambu Lab printer, from the hand-made ones for the H2D.

  python tools/make_printer_templates.py [Bambu Studio's folder]

Needed again after a change to assets/bambu_template.3mf or bambu_layout_template.3mf, or for a newer Bambu Studio. A template is the printer's own settings
from the profiles that come with Studio (0.4 mm nozzle, its standard print settings, the same filament), then what was changed by hand in the H2D one:
Studio keeps a list of that (different_settings_to_system). As a check, the H2D's is made the same way first: it has to come out as the hand-made one."""
import json
import os
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tiler.core.config import PRINTER_TEMPLATES, TEMPLATES, built_in_template  # noqa: E402
from tiler.core.printers import PRINTERS  # noqa: E402

STUDIO = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Bambu Studio"
MASTER, SETTINGS = "H2D", "Metadata/project_settings.config"
ABOUT = {"type", "name", "inherits", "from", "setting_id", "instantiation", "include", "filament_id", "description",         # of a profile itself
         "compatible_printers", "compatible_printers_condition"}
PER_NOZZLE = re.compile(r"extruder_|flush_multiplier|nozzle_volume_type$")                                                  # not in any profile


class Profiles:
    def __init__(self, studio):
        folder = Path(studio) / "resources" / "profiles" / "BBL"
        if not folder.is_dir():
            raise SystemExit(f"No printer profiles in {folder}: name the folder Bambu Studio is installed in")
        self.files = {kind: {} for kind in ("machine", "process", "filament")}
        for kind, found in self.files.items():
            for path in (folder / kind).rglob("*.json"):
                profile = json.loads(path.read_text(encoding="utf-8"))
                found[profile.get("name")] = profile

    def get(self, kind, name):
        """Every setting of a profile, those it inherits or includes too."""
        own = self.files[kind][name]
        out = dict(self.get(kind, own["inherits"])) if own.get("inherits") else {}
        include = own.get("include") or []
        for part in [include] if isinstance(include, str) else include:
            out |= {k: v for k, v in self.get(kind, part).items() if k not in ABOUT}
        return out | own

    def of(self, printer, filament):
        """(machine, process, filament) for a printer; filament: the name of one, without the part after the @."""
        machine = self.get("machine", f"Bambu Lab {printer} 0.4 nozzle")
        fits = [n for n in self.files["filament"] if n and n.split(" @")[0] == filament
                and machine["name"] in (self.get("filament", n).get("compatible_printers") or [])]
        if len(fits) != 1:
            raise SystemExit(f"{printer}: {len(fits)} profiles for {filament}")
        return machine, self.get("process", machine["default_print_profile"]), self.get("filament", fits[0])


def settings_for(printer, master, profiles):
    """The project settings of the hand-made template, for another printer."""
    names = {n.split(" @")[0] for n in master["filament_settings_id"]}
    changed = master["different_settings_to_system"]
    if len(names) != 1 or any(changed[1:]):
        raise SystemExit("The template has several kinds of filament, or changed filament or printer settings: this program only knows changed print settings")
    old, new = (profiles.of(p, *names) for p in (MASTER, printer))
    machine, process, filament = new
    count, nozzles = len(master["filament_settings_id"]), len(machine["nozzle_diameter"])
    in_profiles = set().union(*old)

    out = {k: v for k, v in master.items() if k not in in_profiles or k in ABOUT}                  # what no profile says: Studio's own defaults, colours
    for k, v in out.items():
        if PER_NOZZLE.match(k) and isinstance(v, list) and len(v) == 2:
            out[k] = v[:nozzles]
    for profile in (machine, process):
        out |= {k: v for k, v in profile.items() if k not in ABOUT}
    for k, v in filament.items():                                                                  # these once for every slot
        if k not in ABOUT:
            out[k] = v * count if isinstance(v, list) else [v] * count if isinstance(master.get(k), list) else v
    out |= {k: master[k] for k in changed[0].split(";") if k}                                      # the settings made by hand
    variants = len(filament.get("filament_extruder_variant") or [1])
    out |= {"printer_settings_id": machine["name"], "print_settings_id": process["name"], "filament_settings_id": [filament["name"]] * count,
            "print_compatible_printers": process.get("compatible_printers") or [machine["name"]],
            "filament_self_index": [str(i + 1) for i in range(count) for _ in range(variants)],
            "flush_volumes_matrix": master["flush_volumes_matrix"][:count * count * nozzles]}
    if printer != MASTER:                                                                          # somewhere on the plate; the tiler moves it
        depth = bed(out)[1]
        out |= {"wipe_tower_x": ["15"], "wipe_tower_y": [f"{depth - 65:g}"]}
    return out


def bed(settings):
    return tuple(float(v) for v in settings["printable_area"][2].strip().split("x"))


def same(a, b):
    """Whether two settings mean the same: Studio writes some of them in another way than its profiles do."""
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(map(same, a, b))
    if isinstance(a, list) or isinstance(b, list):
        return isinstance(b, list) and len(b) == 1 and same(a, b[0]) or isinstance(a, list) and len(a) == 1 and same(a[0], b)
    a, b = (str(v).replace("x", ",").removesuffix("%") for v in (a, b))
    try:
        return float(a) == float(b)
    except ValueError:
        return a == b


def write(path, source, settings, old_bed):
    """The template `source` with other settings, its sample cubes in the middle of the other plate."""
    (w, d), one_nozzle = bed(settings), len(settings["nozzle_diameter"]) == 1

    def moved(m):
        place = m[2].split()
        place[9:11] = (f"{float(v) + (new - old) / 2:g}" for v, new, old in zip(place[9:11], (w, d), old_bed))
        return m[1] + " ".join(place) + m[3]
    with zipfile.ZipFile(source) as src, zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as out:
        for name in src.namelist():
            data = src.read(name)
            if name == SETTINGS:
                data = json.dumps(settings, indent=4, ensure_ascii=False).encode("utf-8")
            elif name == "3D/3dmodel.model":
                data = re.sub(r'(<item [^>]*transform=")([^"]*)(")', moved, data.decode("utf-8")).encode("utf-8")
            elif name == "Metadata/model_settings.config" and one_nozzle:                          # which nozzle each filament is on
                data = re.sub(r'(key="filament_maps" value=")([^"]*)', lambda m: m[1] + " ".join("1" for _ in m[2].split()), data.decode("utf-8")).encode("utf-8")
            out.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), data, zipfile.ZIP_DEFLATED)  # no times: the same file every time


def main():
    profiles = Profiles(sys.argv[1] if len(sys.argv) > 1 else STUDIO)
    PRINTER_TEMPLATES.mkdir(exist_ok=True)
    for key, source in TEMPLATES.items():
        with zipfile.ZipFile(source) as z:
            master = json.loads(z.read(SETTINGS).decode("utf-8-sig"))
        again = settings_for(MASTER, master, profiles)
        if wrong := [k for k in master if k not in again or not same(again[k], master[k])]:
            raise SystemExit(f"{source.name}: the {MASTER}'s template can't be made from this Studio's profiles, these would differ: {', '.join(wrong)}")
        for printer in PRINTERS:
            if printer.name != MASTER:
                settings = settings_for(printer.name, master, profiles)
                write(built_in_template(key, printer.name), source, settings, bed(master))
        print(f"{source.name}: by hand {master['different_settings_to_system'][0]}; made for {len(PRINTERS) - 1} printers")


if __name__ == "__main__":
    main()
