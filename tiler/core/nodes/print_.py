"""Print: how big the map is printed, on which printer, for which slicer."""
from types import SimpleNamespace

from tiler.core.common import check_print_settings, file_bytes_id
from tiler.core.config import SLICERS, defaults, template_file, template_printer
from tiler.core.layout import parse_template_settings, read_template_raw, template_bed_size, tower_box
from tiler.core.nodes.base import Node, Out
from tiler.core.prep_tools import info
from tiler.core.printers import BY_NAME
from tiler.core.settings import Setting

ALONG = {"long": "longer side", "width": "width (east-west)", "height": "height (north-south)"}
TOWER = {k: defaults()[k] for k in ("PRIME_TOWER_AUTOPLACE", "PRIME_TOWER_DEPTH_MM", "PRIME_TOWER_GAP_MM")}


class Print(Node):
    type, label, menu = "print", "Print Settings", "Map"
    about = "Print size, printer, nozzle, slicer."
    outputs = (Out("print", "print", "print.json"),)
    settings = (
        Setting("size_mm", "Print size", "number", "Outermost border's bounding box", "mm", "not set"),
        Setting("axis", "Along the", "choice", "Width (E-W), height (N-S) or the longer one", default="long", choices=tuple(ALONG), texts=tuple(ALONG.values())),
        Setting("slicer", "Slicer", "choice", "Bambu Studio (pick printer) or PrusaSlicer (enter bed size)", default="bambu", choices=tuple(SLICERS), texts=tuple(SLICERS.values())),
        Setting("printer", "Target printer", "choice", "Sets plate size", default="H2D", choices=tuple(BY_NAME),
                only=("slicer", "bambu")),
        Setting("nozzle_mm", "Nozzle", "number", "Sets feature sizes", "mm", default=0.4, maximum=5, minimum=0.05),
        Setting("cell_nozzle_ratio", "Mesh cell", "number", "Share of the nozzle", "× nozzle", default=0.67, maximum=4, minimum=0.1),
        Setting("rounded_edge", "Rounded outer edge", "toggle", "Extends slightly past the outermost border and grid; tiles need that much room on the plate", default=False),
        Setting("template", "Slicer template", "template", "Bambu Studio project; empty = built-in for the target printer, none = none", default="",
                only=("slicer", "bambu")),
        Setting("bed_w_mm", "Bed width", "number", "Printable area, x", "mm", "not set", only=("slicer", "prusa")),
        Setting("bed_d_mm", "Bed depth", "number", "Printable area, y", "mm", "not set", only=("slicer", "prusa")),
    )

    def template(self, ctx):
        return template_file("BAMBU_TEMPLATE_3MF", ctx.s.template, ctx.project, ctx.s.printer, ctx.s.slicer)

    def problems(self, ctx):
        s = ctx.s
        if not s.size_mm:
            return ["no print size set yet"]
        try:
            check_print_settings(s.size_mm, s.axis, s.nozzle_mm, s.cell_nozzle_ratio)
        except SystemExit as e:
            return [str(e).removeprefix("config: ")]
        if s.slicer != "bambu":
            return [] if s.bed_w_mm > 0 and s.bed_d_mm > 0 else ["the bed size is not set: x and y in mm"]
        tpl = self.template(ctx)
        if tpl is None:
            return []
        if not tpl.is_file():
            return [f"the slicer template {tpl.name} is not there"]
        made_for = template_printer(tpl)
        if made_for and made_for != s.printer:
            return [f"the slicer template {tpl.name} was saved for the {made_for}, not the {s.printer}"]
        return []

    def params(self, ctx):
        tpl = self.template(ctx)
        return {"template": tpl and file_bytes_id(tpl)}

    def preview(self, ctx):
        return [("plate", ctx.out("print.json"))]

    def run(self, ctx):
        s, tpl = ctx.s, self.template(ctx)
        if s.slicer == "bambu":
            bed = BY_NAME[s.printer].settings
        else:                                              # no Studio printer: the bed as typed in
            bed = {"BED_W_MM": s.bed_w_mm, "BED_D_MM": s.bed_d_mm, "DUAL_W_MM": s.bed_w_mm, "DUAL_D_MM": s.bed_d_mm, "DUAL_X_MM": ""}
        settings = parse_template_settings(read_template_raw(tpl)) if tpl else {}
        tower = tower_box(SimpleNamespace(**bed, **TOWER, SLICER=s.slicer), settings)
        ctx.write_json("print.json", {
            "size_mm": s.size_mm, "axis": s.axis, "nozzle_mm": s.nozzle_mm, "cell_nozzle_ratio": s.cell_nozzle_ratio,
            "mesh_cell_mm": round(s.nozzle_mm * s.cell_nozzle_ratio, 4), "slicer": s.slicer, "printer": s.printer if s.slicer == "bambu" else None,
            "bed_mm": list(template_bed_size(settings, bed["BED_W_MM"], bed["BED_D_MM"])), "tile_zone_mm": [bed["DUAL_W_MM"], bed["DUAL_D_MM"]],
            "tile_zone_from_left_mm": bed["DUAL_X_MM"] or None, "template": s.template or None, "prime_tower_mm": tower and list(tower),
            "rounded_edge": s.rounded_edge})
        info(f"Print Settings: {s.size_mm:g} mm along the {ALONG[s.axis]}; {s.nozzle_mm:g} mm nozzle; "
             + (s.printer if s.slicer == "bambu" else f"{SLICERS[s.slicer]}, bed {s.bed_w_mm:g} x {s.bed_d_mm:g} mm"))
