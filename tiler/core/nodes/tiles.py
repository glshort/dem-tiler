"""Build Tiles: the printable files, by the tiler (build_tiles.py), with its settings taken from the graph."""
import json
from pathlib import Path

from tiler.core import prep_tools, relief
from tiler.core.common import KEYS, LAYOUT, file_bytes_id
from tiler.core.config import CURVE_RANGE, PATH_KEYS, defaults, make_config, template_file
from tiler.core.nodes import paint
from tiler.core.nodes.base import In, Node, Out
from tiler.core.nodes.grid import PLATE, printer_settings
from tiler.core.nodes.joints import MountingHoles
from tiler.core.prep_tools import info
from tiler.core.settings import Setting, slot_setting

D = defaults()
LAYER_MM = D["LAYER_HEIGHT_ABOVE_SEA_MM"]
SEA, LOWEST = "sea", "lowest"
FOLDER = "tiles"
# not in the node's signature: how it is built, not what; and what is there through its inputs and frame
NOT_COUNTED = {"N_WORKERS", "RESUME", "VERBOSE", "CONFIG_PATH", "OUTPUT_FOLDER", "IGNORED_KEYS", "CRS", "PAINT", *PATH_KEYS}


class BuildTiles(Node):
    type, label, menu = "build_tiles", "Build Tiles", "Tiles"
    about = "Print files: one per tile, plus connector keys and layout sheets if connected. Pick tiles in the list to build only those."
    inputs = (In("heights", "heights"), In("mapped_land", "mask"), In("paint", "paint"), In("grid", "grid"), In("connectors", "connectors", required=False),
              In("holes", "holes", required=False), In("sheet", "sheet", required=False))
    was = {"mapped_land": "land"}
    outputs = (Out("tiles", "tiles", "tiles.json"),)
    needs_frame = True
    settings = (
        Setting("vert_exag", "Vertical exaggeration", "number", "Vertical / horizontal scale ratio; 0 = the one suggested for the map's relief", "\u00d7", "suggested", maximum=100),
        Setting("height_curve", "Height curve", "number", "1 = linear. < 1 raises low ground, compresses peaks; highest point fixed", default=D["HEIGHT_CURVE"],
                minimum=CURVE_RANGE[0], maximum=CURVE_RANGE[1]),
        Setting("reference", "Reference altitude", "choice", "Lowest terrain: map's lowest land just above the base (all tiles). Avoids a thick slab inland", default=SEA,
                choices=(SEA, LOWEST), texts=("Sea level", "Lowest terrain")),
        Setting("coast_step_mm", "Land lift above sea", "number", f"Added to all land. Whole layers ({LAYER_MM:g} mm)", "mm", default=D["COAST_STEP_MM"], minimum=LAYER_MM, maximum=10),
        Setting("mark_id", "Tile number (back)", "toggle", "Inset, own filament", default=False),
        Setting("mark_arrow", "North arrow (back)", "toggle", "Inset, own filament", default=False),
        slot_setting("mark_filament", "Back marks", "Number and arrow", D["MARK_FILAMENT"]),
        Setting("connector_depth_mm", "Connector depth", "number", "Pocket depth from the back", "mm", default=D["DOVETAIL_HEIGHT_MM"], maximum=PLATE["BASE_MM"]),
        Setting("connector_gap_mm", "Connector height clearance", "number", "Keys thinner than the pocket is deep", "mm", "none", D["DOVETAIL_HEIGHT_CLEARANCE_MM"], PLATE["BASE_MM"]),
        Setting("hole_depth_mm", "Mounting hole depth", "number", "From the back", "mm", "= connector depth", maximum=PLATE["BASE_MM"]),
        Setting("sheet_mm", "Layout thickness", "number", "Layout sheets and their keys", "mm", default=D["TEMPLATES_HEIGHT_MM"], minimum=0.2, maximum=50),
        Setting("folder", "Output folder", "text", f"In the project folder; empty = {FOLDER}. Existing tiles stay in place", default=""),
    )

    def folder(self, ctx):
        return (ctx.project / (ctx.s.folder.strip() or FOLDER)).resolve()

    def problems(self, ctx):
        s, out, folder = ctx.s, [], self.folder(ctx)
        layers = s.coast_step_mm / LAYER_MM
        if abs(layers - round(layers)) > 1e-6:
            out.append(f"Land lift above sea must be whole layers of {LAYER_MM:g} mm, e.g. {max(1, round(layers)) * LAYER_MM:g}")
        if "connectors" in ctx.inputs and not 0 < s.connector_depth_mm < PLATE["BASE_MM"]:
            out.append(f"Connector depth must be above 0 and below the base's {PLATE['BASE_MM']:g} mm")
        elif s.connector_gap_mm and s.connector_gap_mm >= s.connector_depth_mm:
            out.append("Connector height clearance must be below Connector depth")
        if s.hole_depth_mm >= PLATE["BASE_MM"]:
            out.append(f"Mounting hole depth must be below the base's {PLATE['BASE_MM']:g} mm")
        if folder == ctx.project or ctx.project not in folder.parents or ctx.interim.resolve() in (folder, *folder.parents):
            out.append("Output folder must be a folder of its own in the project folder, outside interim")
        g = ctx.graph
        for i in g.ids if g else ():
            if i == ctx.id:
                break
            if g.raw(i).get("type") == self.type and not g.muted(i) and str(g.settings(i)["folder"]).strip().lower() == s.folder.strip().lower():
                out.append(f"{g.label(i)} ({i}) has the same Output folder")
        return out

    # ---------------------------------------------------------------- the tiler's settings
    def config(self, ctx, workers=None):
        """The tiler's Config. What no node has a setting for is as in configs/defaults.toml; plate, clearances and hole sizes are those the
        grid, the connectors and the holes were made with."""
        s, page = ctx.s, ctx.frame.page
        layers, colours = paint.load(ctx.inputs["paint"], ctx.project)
        holes = {x.key: x.default for x in MountingHoles.settings}
        sheets = template_file("TEMPLATES_BAMBU_TEMPLATE_3MF", "none" if page.template == "none" else "", ctx.project, page.printer, page.slicer)
        v = {**defaults(), **printer_settings(ctx.project, page),
             "DEM_PATH": ctx.inputs["heights"], "LAND_MASK_PATH": ctx.inputs["mapped_land"], "UNMAPPED_PATH": colours.unmapped_path, "GRID_PATH": ctx.inputs["grid"],
             "BORDER_PATH": str(ctx.frame.path), "BOWTIES_PATH": ctx.inputs.get("connectors"), "MOUNT_POINTS_PATH": ctx.inputs.get("holes"),
             "OVERHANG_PATH": ctx.inputs.get("sheet"), "OUTPUT_FOLDER": str(self.folder(ctx)),
             "CRS": ctx.frame.crs, "PRINT_SIZE_MM": page.size_mm, "PRINT_SIZE_AXIS": page.axis, "NOZZLE_MM": page.nozzle_mm, "CELL_NOZZLE_RATIO": page.cell_nozzle_ratio,
             "TARGET_PRINTER": page.printer, "TEMPLATES_BAMBU_TEMPLATE_3MF": sheets,
             "VERT_EXAG": s.vert_exag or "", "HEIGHT_CURVE": s.height_curve, "HEIGHTS_FROM_LOWEST_LAND": s.reference == LOWEST, "COAST_STEP_MM": s.coast_step_mm,
             "MARK_ID_ENABLED": s.mark_id, "MARK_ARROW_ENABLED": s.mark_arrow, "MARK_FILAMENT": s.mark_filament,
             "DOVETAIL_HEIGHT_MM": s.connector_depth_mm, "DOVETAIL_HEIGHT_CLEARANCE_MM": s.connector_gap_mm,
             "DOVETAIL_CLEARANCE_MM": ctx.of("connectors", "clearance_mm", 0.0),
             "MOUNT_HOLE_DIAMETER_MM": ctx.of("holes", "diameter_mm", holes["diameter_mm"]), "MOUNT_HOLE_DEPTH_MM": s.hole_depth_mm or None,
             "TEMPLATES_MOUNT_HOLE_DIAMETER_MM": ctx.of("holes", "sheet_diameter_mm", holes["sheet_diameter_mm"]), "TEMPLATES_HEIGHT_MM": s.sheet_mm,
             "BAMBU_SEA_FILAMENT": colours.sea, "LAND_BASE_FILAMENT": colours.land, "UNMAPPED_FILAMENT": colours.unmapped,
             # the project file's own slots for its layers: a graph's are in PAINT
             **{k: None for k in ("SURFACE_WATER_FILAMENT", "SURFACE_ICE_FILAMENT", "ALL_VEG_FILAMENT", "FOREST_FILAMENT", "CROPS_FILAMENT")},
             "PAINT": layers}
        if workers:
            v["N_WORKERS"] = workers
        for key in ("BAMBU_TEMPLATE_3MF", "TEMPLATES_BAMBU_TEMPLATE_3MF"):
            v[key] = v[key] and str(v[key])
        try:
            return make_config(v, ctx.project / "graph.toml")
        except SystemExit as e:
            raise SystemExit(str(e).removeprefix("config: "))

    def params(self, ctx):
        cfg = self.config(ctx)
        return {"config": {k: v for k, v in vars(cfg).items() if k not in NOT_COUNTED},
                "templates": [t and Path(t).is_file() and file_bytes_id(t) for t in (cfg.BAMBU_TEMPLATE_3MF, cfg.TEMPLATES_BAMBU_TEMPLATE_3MF)],
                "folder": self.folder(ctx).name}

    # ---------------------------------------------------------------- its tiles
    def tiles(self, ctx):
        """([{tag, label, state, text, sig}] of all it can build, what keeps it from building or "", the suggested exaggeration or None)."""
        from tiler.core import build_tiles
        cfg = self.config(ctx)
        found, problem = build_tiles.tile_status(cfg)
        suits = relief.suggest(cfg.DEM_PATH, cfg.SCALE, cfg.HEIGHTS_FROM_LOWEST_LAND, cfg.HEIGHT_CURVE)
        named = {KEYS: "Connector keys", LAYOUT: "Layout"}
        return ([{**t._asdict(), "label": named.get(t.tag, t.label), "file": str(Path(build_tiles.output_path(cfg, t.tag)))} for t in found if t.state != "off"],
                problem, suits and {"factor": suits.factor, "text": suits.text})

    def left_to_do(self, ctx):
        made = json.loads(ctx.out("tiles.json").read_text(encoding="utf-8"))["files"]
        folder = self.folder(ctx)
        done = [t for t in made if t["state"] == "empty" or t["state"] == "current" and (folder / t["file"]).exists()]
        return "" if len(done) == len(made) else f"{len(done)} of {len(made)} files built" if done else "not built yet"

    def run(self, ctx):
        from tiler.core import build_tiles
        wish = ctx.wish
        cfg = self.config(ctx, wish.get("workers"))
        build_tiles.speak(prep_tools.EVENTS)
        every = [t["tag"] for t in self.tiles(ctx)[0]]
        picked = wish.get("tiles") or every
        info(f"Building {'all' if len(picked) == len(every) else 'some'} of {len(every)} files into {self.folder(ctx).name}")
        build_tiles.build(cfg, rebuild=bool(wish.get("again")), tiles=list(picked))
        found, problem, _ = self.tiles(ctx)
        by_name = {n: t for t in found for n in (t["label"], t["tag"])}
        bad = [t["label"] for n in dict.fromkeys(picked) if (t := by_name.get(n)) and t["state"] not in ("current", "empty")]
        ctx.write_json("tiles.json", {"folder": self.folder(ctx).name, "files": [{"tag": t["tag"], "label": t["label"], "state": t["state"], "file": Path(t["file"]).name} for t in found]})
        return problem or (f"{len(bad)} not built: {', '.join(bad)}. See the log" if bad else "")

    def preview(self, ctx):
        """Its tiles, one at a time: ("tiles3d", its file)."""
        return [("tiles3d", ctx.out("tiles.json"))]


def graph_config(folder, node_id):
    """The Config a Build Tiles node of a project builds with now."""
    from tiler.core.graph import Graph, GraphError
    graph = Graph.load(folder)
    kind = graph.kind(node_id)
    if not isinstance(kind, BuildTiles):
        raise GraphError(f"{node_id} is no Build Tiles node")
    if wrong := graph.problems(node_id):
        raise SystemExit("; ".join(wrong))
    return kind.config(graph.ctx(node_id))
