"""Build Tiles: each tile's solid and paint, by the tiler (build_tiles.py), with its settings taken from the graph. In a form no slicer owns
(OUTPUT_FORMAT "mesh", in its interim folder): the output nodes after it (outputs.py) put them on plates and write the slicers' files."""
import json
from pathlib import Path

from tiler.core import prep_tools, relief
from tiler.core.common import KEYS, LAYOUT
from tiler.core.config import CURVE_RANGE, PATH_KEYS, defaults, make_config, template_file
from tiler.core.nodes import paint
from tiler.core.nodes.base import In, Node, Out, insert_key
from tiler.core.nodes.grid import base_of, connector_depth, printer_settings
from tiler.core.nodes.joints import MountingHoles
from tiler.core.prep_tools import info
from tiler.core.settings import Setting, slot_setting

D = defaults()
LAYER_MM = D["LAYER_HEIGHT_ABOVE_SEA_MM"]
SEA, LOWEST = "sea", "lowest"
MESHES = "meshes"                  # in its interim folder
# not in the node's signature: how it is built, not what; and what is there through its inputs and frame
NOT_COUNTED = {"N_WORKERS", "RESUME", "VERBOSE", "CONFIG_PATH", "OUTPUT_FOLDER", "IGNORED_KEYS", "CRS", "PAINT", *PATH_KEYS}
# how the tiles are put on plates and written: the output nodes' business, not in the meshes
PLATE_KEYS = {"SLICER", "BED_W_MM", "BED_D_MM", "DUAL_W_MM", "DUAL_D_MM", "DUAL_X_MM", "TARGET_PRINTER", "TEMPLATES_HEIGHT_MM", "OUTPUT_FORMAT"}


class BuildTiles(Node):
    type, label, menu = "build_tiles", "Build Tiles", "Tiles"
    about = "Each tile's solid and colours, once, for the output nodes after it. Pick tiles in the list to build only those."
    inputs = (In("heights", "heights"), In("mapped_land", "mask"), In("paint", "paint"), In("grid", "grid"), In("connectors", "connectors", required=False),
              In("holes", "holes", required=False), In("sheet", "sheet", required=False))
    was = {"mapped_land": "land"}
    outputs = (Out("tiles", "tiles", "tiles.json"),)
    needs_frame = True
    builds_tiles = True
    gone = ("sheet_mm", "folder")      # settings it had before the output nodes: dropped when a graph is read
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
    )

    @classmethod
    def upgrade_links(cls, node, nodes):
        """The depths were settings of this node: now of the nodes they come from. A depth of holes left at that of the connectors, on a map without
        any, is typed in there."""
        old = {k: node.pop(k) for k in ("connector_depth_mm", "connector_gap_mm", "hole_depth_mm") if k in node}
        inputs = node.get("inputs") if old else None
        if not isinstance(inputs, dict):
            return
        source = lambda name: nodes.get(link.partition(".")[0]) if isinstance(link := inputs.get(name), str) else None
        joints, holes = source("connectors"), source("holes")
        if joints is None and "connector_depth_mm" in old:
            old.setdefault("hole_depth_mm", old["connector_depth_mm"])
        for to, key, was in ((joints, "depth_mm", "connector_depth_mm"), (joints, "height_clearance_mm", "connector_gap_mm"), (holes, "hole_depth_mm", "hole_depth_mm")):
            if isinstance(to, dict) and was in old and key not in to:
                insert_key(to, key, old[was])

    def folder(self, ctx):
        return ctx.folder / MESHES

    def problems(self, ctx):
        s, out = ctx.s, []
        layers = s.coast_step_mm / LAYER_MM
        if abs(layers - round(layers)) > 1e-6:
            out.append(f"Land lift above sea must be whole layers of {LAYER_MM:g} mm, e.g. {max(1, round(layers)) * LAYER_MM:g}")
        return out

    # ---------------------------------------------------------------- the tiler's settings
    def config(self, ctx, workers=None, plate=None):
        """The tiler's Config. What no node has a setting for is as in configs/defaults.toml; plate, clearances and hole sizes are those the
        grid, the connectors and the holes were made with. plate: an output node's {key: value} for its plates and files; without it, meshes."""
        s, page = ctx.s, ctx.frame.page
        base = base_of(page)
        layers, colours = paint.load(ctx.inputs["paint"], ctx.project)
        holes = {x.key: x.default for x in MountingHoles.settings}
        sheets = template_file("TEMPLATES_BAMBU_TEMPLATE_3MF", "none" if page.template == "none" else "", ctx.project, page.printer, page.slicer)
        v = {**defaults(), **printer_settings(ctx.project, page), "BASE_MM": base, "RIM_MM": page.rim_mm or None, "RAISE_MM": page.raise_mm or None,
             "DEM_PATH": ctx.inputs["heights"], "LAND_MASK_PATH": ctx.inputs["mapped_land"], "UNMAPPED_PATH": colours.unmapped_path, "GRID_PATH": ctx.inputs["grid"],
             "BORDER_PATH": str(ctx.frame.path), "BOWTIES_PATH": ctx.inputs.get("connectors"), "MOUNT_POINTS_PATH": ctx.inputs.get("holes"),
             "OVERHANG_PATH": ctx.inputs.get("sheet"), "OUTPUT_FOLDER": str(self.folder(ctx)),
             "CRS": ctx.frame.crs, "PRINT_SIZE_MM": page.size_mm, "PRINT_SIZE_AXIS": page.axis, "NOZZLE_MM": page.nozzle_mm, "CELL_NOZZLE_RATIO": page.cell_nozzle_ratio,
             "TARGET_PRINTER": page.printer, "TEMPLATES_BAMBU_TEMPLATE_3MF": sheets,
             "VERT_EXAG": s.vert_exag or "", "HEIGHT_CURVE": s.height_curve, "HEIGHTS_FROM_LOWEST_LAND": s.reference == LOWEST, "COAST_STEP_MM": s.coast_step_mm,
             "MARK_ID_ENABLED": s.mark_id, "MARK_ARROW_ENABLED": s.mark_arrow, "MARK_FILAMENT": s.mark_filament,
             "DOVETAIL_HEIGHT_MM": connector_depth(ctx.of("connectors", "depth_mm", 0.0), base),
             "DOVETAIL_HEIGHT_CLEARANCE_MM": ctx.of("connectors", "height_clearance_mm", D["DOVETAIL_HEIGHT_CLEARANCE_MM"]),
             "DOVETAIL_CLEARANCE_MM": ctx.of("connectors", "clearance_mm", 0.0),
             "MOUNT_HOLE_DIAMETER_MM": ctx.of("holes", "diameter_mm", holes["diameter_mm"]), "MOUNT_HOLE_DEPTH_MM": ctx.of("holes", "hole_depth_mm") or None,
             "TEMPLATES_MOUNT_HOLE_DIAMETER_MM": ctx.of("holes", "sheet_diameter_mm", holes["sheet_diameter_mm"]),
             "BAMBU_SEA_FILAMENT": colours.sea, "LAND_BASE_FILAMENT": colours.land, "UNMAPPED_FILAMENT": colours.unmapped,
             # the project file's own slots for its layers: a graph's are in PAINT
             **{k: None for k in ("SURFACE_WATER_FILAMENT", "SURFACE_ICE_FILAMENT", "ALL_VEG_FILAMENT", "FOREST_FILAMENT", "CROPS_FILAMENT")},
             "PAINT": layers, "OUTPUT_FORMAT": "mesh", **({"FILAMENTS": None, **plate} if plate else {})}
        if workers:
            v["N_WORKERS"] = workers
        for key in ("BAMBU_TEMPLATE_3MF", "TEMPLATES_BAMBU_TEMPLATE_3MF"):
            v[key] = v[key] and str(v[key])
        try:
            return make_config(v, ctx.project / "graph.toml")
        except SystemExit as e:
            raise SystemExit(str(e).removeprefix("config: "))

    def params(self, ctx):
        """Plate and slicer aren't counted: an output with another printer doesn't put the meshes out of date (their files' records tell)."""
        cfg = self.config(ctx)
        return {"config": {k: v for k, v in vars(cfg).items() if k not in NOT_COUNTED | PLATE_KEYS and (v or k not in ("RIM_MM", "RAISE_MM"))}}

    # ---------------------------------------------------------------- its tiles
    def tiles(self, ctx):
        """([{tag, label, state, text, sig, file}] of all it can build, what keeps it from building or "", the suggested exaggeration or None)."""
        from tiler.core import build_tiles
        cfg = self.config(ctx)
        found, problem = build_tiles.tile_status(cfg)
        suits = relief.suggest(cfg.DEM_PATH, cfg.SCALE, cfg.HEIGHTS_FROM_LOWEST_LAND, cfg.HEIGHT_CURVE)
        return ([{**t._asdict(), "file": str(Path(build_tiles.output_path(cfg, t.tag)))} for t in found if t.state != "off"],
                problem, suits and {"factor": suits.factor, "text": suits.text})

    def meshes(self, ctx):
        """What the output nodes take: build_tiles.mesh_record."""
        from tiler.core import build_tiles
        return build_tiles.mesh_record(self.config(ctx))

    def left_to_do(self, ctx):
        return left_of(self, ctx, "tiles.json", "tiles built")

    def run(self, ctx):
        from tiler.core import build_tiles
        wish = ctx.wish
        cfg = self.config(ctx, wish.get("workers"))
        build_tiles.speak(prep_tools.EVENTS)
        every = [t["tag"] for t in self.tiles(ctx)[0]]
        picked = every if wish.get("tiles") is None else [t for t in wish["tiles"] if t not in OUTPUT_ONLY]      # [] from an output: none of them
        info(f"Building {'all' if len(picked) == len(every) else len(picked)} of {len(every)} tiles")
        build_tiles.build(cfg, rebuild=bool(wish.get("again")), tiles=list(picked))
        found, problem, _ = self.tiles(ctx)
        by_name = {n: t for t in found for n in (t["label"], t["tag"])}
        bad = [t["label"] for n in dict.fromkeys(picked) if (t := by_name.get(n)) and t["state"] not in ("current", "empty")]
        meshes = build_tiles.mesh_record(cfg)
        ctx.write_json("tiles.json", {"folder": MESHES, "files": [{"tag": t["tag"], "label": t["label"], "state": t["state"], "file": Path(t["file"]).name,
                                                                   "sig": meshes[t["tag"]]["sig"]} for t in found]})
        return problem or (f"{len(bad)} not built: {', '.join(bad)}. See the log" if bad else "")

    def preview(self, ctx):
        """Its tiles, one at a time: ("tiles3d", its file)."""
        return [("tiles3d", ctx.out("tiles.json"))]


OUTPUT_ONLY = (KEYS, LAYOUT)       # an output node's files that Build Tiles doesn't make


def left_of(kind, ctx, name, done_text):
    """What a node that builds tiles has left to do, by its file `name`: "" if nothing."""
    made = json.loads(ctx.out(name).read_text(encoding="utf-8"))["files"]
    folder = ctx.graph.kind(ctx.id).folder(ctx) if ctx.graph else None
    done = [t for t in made if t["state"] == "empty" or t["state"] == "current" and folder and (folder / t["file"]).exists()]
    return "" if len(done) == len(made) else f"{len(done)} of {len(made)} {done_text}" if done else "not built yet"


def graph_config(folder, node_id):
    """The Config a Build Tiles node, or an output node, of a project builds with now."""
    from tiler.core.graph import Graph, GraphError
    graph = Graph.load(folder)
    kind = graph.kind(node_id)
    if not getattr(kind, "builds_tiles", False):
        raise GraphError(f"{node_id} is no Build Tiles node")
    if wrong := graph.problems(node_id):
        raise SystemExit("; ".join(wrong))
    return kind.config(graph.ctx(node_id))
