"""Output nodes: the files for one slicer, from the meshes of the Build Tiles node before them (tiles.py). Each puts the tiles on its own plates
(turn, prime / wipe tower, template), and makes the connector keys and the layout sheets, which are plates too. Several may follow one Build Tiles:
a second one writes the same meshes again, in seconds, without rebuilding them."""
import json
from pathlib import Path

from tiler.core import prep_tools, relief
from tiler.core.common import KEYS, LAYOUT
from tiler.core.config import defaults, template_file, template_printer
from tiler.core.layout import parse_template_settings, prusa_colours, read_prusa_config, read_template_raw, template_bed_size
from tiler.core.nodes.base import In, Node, Out
from tiler.core.nodes.tiles import left_of
from tiler.core.prep_tools import info
from tiler.core.printers import BY_NAME
from tiler.core.settings import Setting

D = defaults()
AS_PRINT = ""                      # a setting left at this: as Print Settings says


class SlicerOutput(Node):
    """What the outputs share. A subclass says its slicer and its plate (plate())."""
    menu = "Outputs"
    slicer, folder_name = "", ""
    inputs = (In("tiles", "tiles"),)
    outputs = (Out("files", "files", "files.json"),)
    needs_frame = True
    builds_tiles = True
    common = (
        Setting("sheet_mm", "Layout thickness", "number", "Layout sheets and their keys", "mm", default=D["TEMPLATES_HEIGHT_MM"], minimum=0.2, maximum=50),
    )

    def folder(self, ctx):
        return (ctx.project / (ctx.s.folder.strip() or self.folder_name)).resolve()

    def plate(self, ctx):
        """{key: value} of the tiler's settings for its plates, beside those of Build Tiles."""
        raise NotImplementedError

    def problems(self, ctx):
        out, folder, g = [], self.folder(ctx), ctx.graph
        if folder == ctx.project or ctx.project not in folder.parents or ctx.interim.resolve() in (folder, *folder.parents):
            out.append("Output folder must be a folder of its own in the project folder, outside interim")
        for i in g.ids if g else ():
            if i != ctx.id and not g.muted(i) and isinstance(k := g.kind(i), SlicerOutput) and k.folder(g.ctx(i)) == folder:
                out.append(f"{g.label(i)} ({i}) has the same Output folder")
                break
        return out

    def _source(self, ctx):
        """(Build Tiles node, its ctx)."""
        g = ctx.graph
        node = g.source_of(ctx.id, "tiles")
        if node is None:
            raise SystemExit("no Build Tiles node connected")
        return g.kind(node), g.ctx(node)

    def config(self, ctx, workers=None):
        """The tiler's Config: that of Build Tiles, with this node's plates and folder."""
        kind, up = self._source(ctx)
        return kind.config(up, workers, plate={**self.plate(ctx), "OUTPUT_FORMAT": "3mf", "OUTPUT_FOLDER": str(self.folder(ctx)), "TEMPLATES_HEIGHT_MM": ctx.s.sheet_mm,
                                                 "PART_FOLDER": str(ctx.folder / "writing")})          # a stopped run leaves no half file in its folder

    def meshes(self, ctx):
        kind, up = self._source(ctx)
        return kind.meshes(up)

    def params(self, ctx):
        from tiler.core import build_tiles
        cfg = self.config(ctx)
        return {"fit": build_tiles.plate_fit_signature(cfg), "layout": cfg.TEMPLATES_BAMBU_TEMPLATE_3MF and Path(cfg.TEMPLATES_BAMBU_TEMPLATE_3MF).is_file()
                and prep_tools.content_id(Path(cfg.TEMPLATES_BAMBU_TEMPLATE_3MF)), "folder": self.folder(ctx).name}

    # ---------------------------------------------------------------- its files
    def tiles(self, ctx):
        """As BuildTiles.tiles, for its files: the tiles, then keys and layout."""
        from tiler.core import build_tiles
        cfg = self.config(ctx)
        found, problem = build_tiles.output_status(cfg, self.meshes(ctx))
        named = {KEYS: "Connector keys", LAYOUT: "Layout"}
        suits = relief.suggest(cfg.DEM_PATH, cfg.SCALE, cfg.HEIGHTS_FROM_LOWEST_LAND, cfg.HEIGHT_CURVE)        # the preview's height, when Build Tiles has none
        return ([{**t._asdict(), "label": named.get(t.tag, t.label), "file": str(Path(build_tiles.output_path(cfg, t.tag)))} for t in found if t.state != "off"],
                problem, suits and {"factor": suits.factor, "text": suits.text})

    def left_to_do(self, ctx):
        return left_of(self, ctx, "files.json", "files written")

    def run(self, ctx):
        from tiler.core import build_tiles
        wish = ctx.wish
        cfg = self.config(ctx, wish.get("workers"))
        build_tiles.speak(prep_tools.EVENTS)
        every = [t["tag"] for t in self.tiles(ctx)[0]]
        picked = wish.get("tiles") or every
        failed = build_tiles.write_files(cfg, self.meshes(ctx), list(picked), rebuild=bool(wish.get("again")))
        found, problem, _ = self.tiles(ctx)
        by_name = {n: t for t in found for n in (t["label"], t["tag"])}
        bad = [t["label"] for n in dict.fromkeys(picked) if (t := by_name.get(n)) and t["state"] not in ("current", "empty")]
        ctx.write_json("files.json", {"folder": self.folder(ctx).name, "files": [{"tag": t["tag"], "label": t["label"], "state": t["state"],
                                                                                  "file": Path(t["file"]).name} for t in found]})
        if failed:
            info(f"Not written: {', '.join(failed)}")
        return problem or (f"{len(bad)} not written: {', '.join(bad)}. See the log" if bad else "")

    def preview(self, ctx):
        return [("tiles3d", ctx.out("files.json"))]


class Bambu3MF(SlicerOutput):
    type, label = "bambu_3mf", "Bambu 3MF"
    about = ("Bambu Studio projects: one per tile, ready to slice, plus connector keys and layout sheets. Only the filaments the map uses, moved up into slots 1, 2, 3... "
             "Pick files in the list to write only those.")
    slicer, folder_name = "bambu", "tiles/bambu"
    settings = (
        Setting("printer", "Printer", "choice", "Its plate size and template", default=AS_PRINT, choices=(AS_PRINT, *BY_NAME), texts=("As Print Settings", *BY_NAME)),
        Setting("template", "Slicer template", "template", "Bambu Studio project; empty = as Print Settings (another printer: its built-in), none = none", default=""),
        *SlicerOutput.common,
        Setting("folder", "Output folder", "text", f"In the project folder; empty = {folder_name}", default=""),
    )

    def _printer(self, ctx):
        """(printer, template setting) it writes for; printer None: Print Settings has none of Bambu's. From Print's settings, so it is known before it runs."""
        s, g = ctx.s, ctx.graph
        p = g.source_of(g.frames()[0], "print") if g and g.frames() else None
        given = g.settings(p) if p else {"printer": ctx.frame.page.printer, "template": ctx.frame.page.template or ""}
        own = given["printer"] if given["printer"] in BY_NAME else None
        printer = s.printer or own
        return printer, s.template or (given["template"] if printer == own else "")

    def problems(self, ctx):
        out = super().problems(ctx)
        printer, value = self._printer(ctx)
        if not printer:
            return out + ["Print Settings has no Bambu printer: pick one"]
        tpl = template_file("BAMBU_TEMPLATE_3MF", value, ctx.project, printer)
        if tpl is not None and not tpl.is_file():
            out.append(f"the slicer template {tpl.name} is not there")
        elif tpl is not None and (made_for := template_printer(tpl)) and made_for != printer:
            out.append(f"the slicer template {tpl.name} was saved for the {made_for}, not the {printer}")
        return out

    def colours(self, ctx):
        """The filament colours of its slicer template, in order; [] if it doesn't say or there is none."""
        printer, value = self._printer(ctx)
        tpl = template_file("BAMBU_TEMPLATE_3MF", value, ctx.project, printer) if printer else None
        cols = parse_template_settings(read_template_raw(tpl)).get("filament_colour") if tpl else None
        return [str(c)[:7] for c in cols] if isinstance(cols, list) else []

    def plate(self, ctx):
        printer, value = self._printer(ctx)
        tpl = template_file("BAMBU_TEMPLATE_3MF", value, ctx.project, printer)
        sheets = template_file("TEMPLATES_BAMBU_TEMPLATE_3MF", "none" if value == "none" else "", ctx.project, printer)
        bed = BY_NAME[printer].settings
        w, d = template_bed_size(parse_template_settings(read_template_raw(tpl)) if tpl else {}, bed["BED_W_MM"], bed["BED_D_MM"])
        return {"SLICER": "bambu", "TARGET_PRINTER": printer, "BED_W_MM": w, "BED_D_MM": d, "DUAL_W_MM": bed["DUAL_W_MM"], "DUAL_D_MM": bed["DUAL_D_MM"],
                "DUAL_X_MM": bed["DUAL_X_MM"] or None, "BAMBU_TEMPLATE_3MF": tpl, "TEMPLATES_BAMBU_TEMPLATE_3MF": sheets}


class Prusa3MF(SlicerOutput):
    type, label = "prusa_3mf", "Prusa 3MF"
    about = ("PrusaSlicer projects: one per tile, painted, with the profile picked in PrusaSlicer; keys and layout as a file per plate. "
             "The map's filaments are tools 1, 2, 3... "
             "Pick files in the list to write only those.")
    slicer, folder_name = "prusa", "tiles/prusa"
    settings = (
        Setting("bed_w_mm", "Bed width", "number", "Printable area, x; 0 = as Print Settings", "mm", "as Print Settings"),
        Setting("bed_d_mm", "Bed depth", "number", "Printable area, y; 0 = as Print Settings", "mm", "as Print Settings"),
        Setting("config", "PrusaSlicer config", "prusa_config", "File > Export > Export Config. Gives the filament colours, the number of tools and the wipe tower's "
                "size; empty = PrusaSlicer's default tower (60 mm)", default=""),
        *SlicerOutput.common,
        Setting("folder", "Output folder", "text", f"In the project folder; empty = {folder_name}", default=""),
    )

    def problems(self, ctx):
        s, out = ctx.s, super().problems(ctx)
        if bool(s.bed_w_mm) != bool(s.bed_d_mm):
            out.append("set both Bed width and Bed depth, or neither")
        if (conf := self.config_file(ctx)) and not conf.is_file():
            out.append(f"the PrusaSlicer config {conf.name} is not there")
        elif conf and not read_prusa_config(conf).get("nozzle_diameter"):
            out.append(f"{conf.name} is no PrusaSlicer config (File > Export > Export Config)")
        return out

    def config_file(self, ctx):
        """Its PrusaSlicer config, or None."""
        return (ctx.project / ctx.s.config.strip()).resolve() if ctx.s.config.strip() else None

    def plate(self, ctx):
        s, page = ctx.s, ctx.frame.page
        if s.bed_w_mm and s.bed_d_mm:
            (w, d), (tw, td) = (s.bed_w_mm, s.bed_d_mm), (s.bed_w_mm, s.bed_d_mm)
        else:
            (w, d), (tw, td) = page.bed_mm, page.tile_zone_mm
        conf = self.config_file(ctx)
        return {"SLICER": "prusa", "BED_W_MM": w, "BED_D_MM": d, "DUAL_W_MM": tw, "DUAL_D_MM": td, "DUAL_X_MM": None,
                "BAMBU_TEMPLATE_3MF": None, "TEMPLATES_BAMBU_TEMPLATE_3MF": None, **({"PRUSA_CONFIG": str(conf)} if conf else {})}

    def colours(self, ctx):
        """The filament colours of its PrusaSlicer config, by the graph's slots once those the map uses are known, else in tool order; [] without one."""
        conf = self.config_file(ctx)
        tools = prusa_colours(read_prusa_config(conf)) if conf and conf.is_file() else []
        try:
            used = self.config(ctx).FILAMENTS if tools else ()
        except (OSError, KeyError, ValueError, AttributeError, SystemExit):              # a node before it has to run first
            return tools
        by_slot = dict(zip(used, tools))
        return [by_slot.get(s, "#808080") for s in range(1, max(used, default=0) + 1)]
