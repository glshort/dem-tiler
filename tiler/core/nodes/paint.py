"""Paint: which layers colour the land, and which one wins where they overlap."""
import json
from pathlib import Path
from types import SimpleNamespace

from tiler.core.config import UNMAPPED_CUT, PaintLayer, defaults
from tiler.core.nodes.base import In, Node, Out
from tiler.core.prep_tools import content_id, info
from tiler.core.settings import Setting
from tiler.core.tile_preview import MOST_LAYERS, OWN

SLOTS = 18                         # filament slots a slicer can paint with
# place of a layer's outline among those that big triangles are cut along: doesn't show, but the same whatever the order of the colours
CUTS = {"all_vegetation": 1, "forest": 2, "surface_water": 3, "glaciers": 4, "cropland": 6}
OTHER_CUT = 7


def slot(key, label, help, default):
    return Setting(key, label, "slot", help, default=default, minimum=1, maximum=SLOTS)


def load(path, project):
    """(layers as PaintLayers, first painted first; what else is in the Paint node's file) with paths made whole."""
    found = json.loads(Path(path).read_text(encoding="utf-8"))
    whole = lambda p: str((Path(project) / p).resolve())
    layers = tuple(PaintLayer(la["node"], whole(la["file"]), la["filament"], la["name"], la["on_unmapped"], 0.0, OWN + i, la["cut"])
                   for i, la in enumerate(found["layers"]))
    return layers, SimpleNamespace(sea=found["sea_filament"], land=found["land_filament"], unmapped=found["unmapped_filament"],
                                   unmapped_path=found["unmapped"] and whole(found["unmapped"]))


class Paint(Node):
    type, label, menu = "paint", "Paint", "Tiles"
    about = "Colours of the tiles. Later layers go over earlier ones; unmapped land goes over all of them, except layers that are drawn on it too."
    inputs = (In("layers", "layer", many=True, required=False, ordered=True), In("unmapped", "mask", required=False))
    outputs = (Out("paint", "paint", "paint.json"),)
    hands_on = True
    settings = (
        slot("sea_filament", "Sea and base", "All up to sea level, connector keys too", defaults()["BAMBU_SEA_FILAMENT"]),
        slot("land_filament", "Bare land", "Land without a layer", defaults()["LAND_BASE_FILAMENT"]),
        slot("unmapped_filament", "Unmapped land", "Over all layers but those drawn there too", defaults()["LAND_BASE_FILAMENT"]),
    )

    def _layers(self, ctx):
        """[(link, its layer, is it drawn on unmapped land, too)]: it is, if it got the unmapped land among the land it was made for."""
        g = ctx.graph
        unmapped = set(g.feeding(ctx.id, "unmapped"))
        out = []
        for link in g.feeding(ctx.id, "layers"):
            node = link.partition(".")[0]
            masks = [i.name for i in g.kind(node).inputs if i.type == "mask"]
            out.append((node, g.layer(link), any(unmapped & set(g.feeding(node, name)) for name in masks)))
        return out

    def problems(self, ctx):
        n = len(ctx.inputs.get("layers", ()))
        return [f"{n} layers: at most {MOST_LAYERS} can be told apart"] if n > MOST_LAYERS else []

    def params(self, ctx):
        return {"layers": [(node, la.filament, la.name, there) for node, la, there in self._layers(ctx)]}

    def run(self, ctx):
        rel = lambda p: Path(p).resolve().relative_to(ctx.project).as_posix()
        layers, unmapped, s = self._layers(ctx), ctx.inputs.get("unmapped"), ctx.s
        # `content`: another file under the same name is another paint
        ctx.write_json("paint.json", {
            "sea_filament": s.sea_filament, "land_filament": s.land_filament, "unmapped_filament": s.unmapped_filament,
            "unmapped": unmapped and rel(unmapped), "unmapped_content": unmapped and content_id(unmapped),
            "layers": [{"node": node, "file": rel(la.path), "content": content_id(la.path), "filament": la.filament, "name": la.name, "on_unmapped": there,
                        "cut": CUTS.get(ctx.graph.raw(node)["type"], OTHER_CUT)} for node, la, there in layers]})
        info("Paint, later over earlier: " + ", ".join([f"bare land (slot {s.land_filament})", *(f"{la.name} ({la.filament})" for _, la, _ in layers),
                                                        *([f"unmapped land ({s.unmapped_filament})"] if unmapped else [])]))
        if unmapped and (some := [la.name for _, la, there in layers if there]):
            info(f"  drawn on unmapped land, too: {', '.join(some)}")

    def preview(self, ctx):
        """The layers as they lie over each other: ("paint", its file)."""
        return [("paint", ctx.out("paint.json"))]


assert UNMAPPED_CUT not in {*CUTS.values(), OTHER_CUT}
