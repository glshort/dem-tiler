"""Citations & Info: a page about the map (about.py), from all that goes into its tiles."""
import time
from pathlib import Path

import geopandas as gpd

from tiler.core import about, fetch, relief, us_states
from tiler.core.common import crs_label, map_extent_m
from tiler.core.layout import parse_template_settings, read_template_raw
from tiler.core.nodes.base import Node, Out
from tiler.core.nodes.datasets import read_plan
from tiler.core.nodes.region import US_STATES
from tiler.core.prep_tools import content_id, info, step, warn
from tiler.core.settings import Setting

ORDER = [purpose for _, purpose in about.PURPOSES]


class Info(Node):
    type, label, menu = "info", "Citations & Info", "Tiles"
    about = "A page about the map: scale, colours, how it was made, data with citations, short texts to start from. Describes the first Build Tiles node; no noodles needed."
    outputs = (Out("info", "info", "info.md"),)
    whole_graph = pages = True
    settings = (Setting("region", "Name of the map", "text", "Empty = from the region or the project folder", default=""),)

    def problems(self, ctx):
        g = ctx.graph
        node = g.tiles_node() if g else None
        if g and not node:
            return ["there is no Build Tiles node to describe"]
        return [f"{g.label(node)}: {text}" for text in g.problems(node)] if node else []

    def _uses(self, ctx):
        """[(purpose, plan or None, files)] of the nodes that go into the tiles, in the page's order."""
        g = ctx.graph
        found = [u for i in g.ids if i in g.before(g.tiles_node()) for u in g.kind(i).uses(g.ctx(i))]
        return sorted(found, key=lambda u: ORDER.index(u[0]) if u[0] in ORDER else len(ORDER))

    def _region(self, ctx):
        """(name, template) of the map."""
        g, border = ctx.graph, ctx.graph.frames()[0]
        source = g.source_of(border, "outline")
        s = g.settings(source)
        states = s.get("template") == US_STATES
        name = us_states.in_words(g.kind(source).states(g.ctx(source))) if states else Path(ctx.project).name
        return ctx.s.region.strip() or name, "US states" if states else ""

    def params(self, ctx):
        g = ctx.graph
        node = g.tiles_node()
        tiles = g.ctx(node)
        listed = {ds.path: ds.info for ds in fetch.listed_datasets(ctx.project) or []}
        return {"build": g.kind(node).params(tiles), "slots": "as in the files", "crs": crs_label(tiles.crs), "region": self._region(ctx), "border": g.settings(g.frames()[0]),
                "files": {k: content_id(tiles.inputs[k]) for k in ("heights", "grid", "paint")}, "has": sorted(k for k, v in tiles.inputs.items() if v),
                "uses": [(purpose, plan and content_id(plan), [Path(f).name for f in files]) for purpose, plan, files in self._uses(ctx)], "listed": listed}

    def run(self, ctx):
        g = ctx.graph
        node = g.tiles_node()
        tiles, border = g.ctx(node), g.frames()[0]
        cfg, frame, page = g.kind(node).config(tiles), tiles.frame, tiles.frame.page
        uses = self._uses(ctx)
        plan_of = lambda purposes: next((read_plan(p) for u, p, _ in uses if u in purposes and p), None)
        dem = plan_of(["terrain heights"])
        dem = dem if dem and dem["sources"] else None
        cover = plan_of(["forest", "other vegetation", "cropland"])
        date = lambda p: time.strftime("%Y-%m-%d", time.localtime(Path(p).stat().st_mtime))
        with step("Gathering the facts"):
            credits = about.credits_of(ctx.project, fetch.listed_datasets(ctx.project) or [],
                                       [(purpose, plan and read_plan(plan), plan and date(plan), files) for purpose, plan, files in uses])
            heights = tuple(f(cfg.DEM_PATH, cfg.SEA_THRESHOLD_M) for f in (relief.lowest_land, relief.highest_land))
            ground = map_extent_m(str(frame.path), frame.crs)
            template = parse_template_settings(read_template_raw(cfg.BAMBU_TEMPLATE_3MF)) if cfg.BAMBU_TEMPLATE_3MF else {}
            name, made_from = self._region(ctx)
            C = {"_PROJECT": ctx.project, "REGION": name, "REGION_TEMPLATE": made_from, "PROJECTION_LABEL": crs_label(frame.crs), "DEM_RES_M": frame.cell_m,
                 "NOZZLE_MM": page.nozzle_mm, "BUILD": {"TARGET_PRINTER": page.printer}, "DEM_FROM_PLAN": bool(dem),
                 "HAS_SEA": g.kind(border).has_sea(g.ctx(border), [p for p in (cfg.LAND_MASK_PATH, cfg.UNMAPPED_PATH) if p])}
            found = about.facts(C, cfg, len(gpd.read_file(tiles.inputs["grid"])), heights, template, dem, cover,
                                size_mm=tuple(v * 1000.0 / frame.scale for v in ground), ground_m=ground, credits=credits)
        out = ctx.out("info.md")
        tmp = out.with_name(out.name + ".part")
        tmp.write_text(about.markdown(found), encoding="utf-8", newline="\n")
        ctx.put(tmp, out)
        own = [e["name"] for e in credits if e.get("own")]
        info(f"Citations & Info: {len(credits)} data sources, {len(found['colours'])} colours -> {out.name}")
        if own:
            warn(f"no source recorded for {', '.join(own)}: add {'them' if len(own) > 1 else 'it'} to {fetch.LIST} to have {'them' if len(own) > 1 else 'it'} cited")

    def preview(self, ctx):
        return [("text", ctx.out("info.md"))]