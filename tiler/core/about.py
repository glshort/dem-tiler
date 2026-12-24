"""Citations & Info: what a map is made of and how, in words, for a label, a caption or a web page.

Gathers the facts (place, scale, size, heights, colours, data sources) into a dict (`facts`) and writes them as one Markdown file (`markdown`):
a summary, the colours and what they show, how the model was made, the data with citations, and a few short blurbs to start from.
Boilerplate on purpose: meant to be reworded before it is used, but with every number and credit that matters in it. No Qt in here."""
import datetime
import math
from pathlib import Path

from tiler.core import fetch, filaments, sources
from tiler.core.config import _PROJECT_LAYERS, SLICERS

REPOSITORY = "https://github.com/glshort/dem-tiler"

# What each source setting is used for (key of the settings a node passes on -> words); in this order on the page
PURPOSES = (("DEM", "terrain heights"), ("LAND_SOURCE", "land and coastline"), ("UNMAPPED_SOURCE", "neighbouring land"),
            ("BORDER_NEIGHBOURS", "neighbouring countries (where the sea stops)"), ("FOREST_SOURCE", "forest"), ("ALL_VEG_SOURCE", "other vegetation"),
            ("CROPS_SOURCE", "cropland"), ("ICE_SOURCE", "glaciers"), ("WATER_SOURCE", "lakes and rivers"),
            ("WATER_LINES_SOURCE", "rivers drawn as lines"))
# The tiler's layer each of those stages makes: when the stage is not used, the file named there is a source of its own
BUILT_BY = {"UNMAPPED_SOURCE": "UNMAPPED_PATH", "FOREST_SOURCE": "FOREST_PATH", "ALL_VEG_SOURCE": "ALL_VEG_PATH", "CROPS_SOURCE": "CROPS_PATH",
            "ICE_SOURCE": "SURFACE_ICE_PATH", "WATER_SOURCE": "SURFACE_WATER_PATH"}

# The paints of a tile (the tiler's key, layer it paints or "" = always, slot used when the key is not set, what it shows, the same in a word or two;
# "" = not worth naming in a caption)
# (its layer in a graph is found by its place among the outlines, PaintLayer.cut)
PAINTS = (("BAMBU_SEA_FILAMENT", "", "", "the sea and the solid base under the map", "sea"),
          ("LAND_BASE_FILAMENT", "", "", "land with none of the covers below: bare rock and soil, built-up areas, and the land's steep sides", "bare land"),
          ("CROPS_FILAMENT", "CROPS_PATH", "", "cropland and pasture", "farmland"),
          ("ALL_VEG_FILAMENT", "ALL_VEG_PATH", "", "grassland, shrubs, tundra, wetlands and other vegetation that is not forest", "grass and shrubs"),
          ("FOREST_FILAMENT", "FOREST_PATH", "", "forest", "forest"),
          ("SURFACE_WATER_FILAMENT", "SURFACE_WATER_PATH", "BAMBU_SEA_FILAMENT", "lakes and rivers", "lakes and rivers"),
          ("SURFACE_ICE_FILAMENT", "SURFACE_ICE_PATH", "", "glaciers and ice fields", "glaciers"),
          ("UNMAPPED_FILAMENT", "UNMAPPED_PATH", "LAND_BASE_FILAMENT", "neighbouring land that is not the map's subject (its real terrain, in one plain colour)",
           "neighbouring land"),
          ("MARK_FILAMENT", "MARKS_ENABLED", "", "the tile number and north arrow set into the back", ""))

# A few plain colour names: the nearest one describes a filament colour in words
NAMES = {"white": "#FFFFFF", "off-white": "#F2EEE3", "cream": "#E8DBB7", "sand": "#D2B98B", "beige": "#C8B9A6", "light grey": "#BBBBBB",
         "grey": "#888888", "dark grey": "#4A4A4A", "black": "#111111", "brown": "#7A5230", "tan": "#B08A5A", "red": "#C0302B",
         "orange": "#E8792B", "yellow": "#F2D21B", "olive green": "#68724D", "yellow-green": "#BFDD85", "light green": "#8DC26F", "green": "#3A8F3A",
         "dark green": "#22624F", "teal": "#1F8A8A", "light blue": "#7FB8E6", "blue": "#0078BF", "dark blue": "#0163A6", "navy": "#1B2A5C",
         "purple": "#6B3FA0", "pink": "#E68FB0"}


def colour_name(hex_colour):
    """The nearest plain name for "#RRGGBB" (weighted RGB distance: close enough to say "dark green" rather than "olive")."""
    def rgb(h):
        h = h.lstrip("#")[:6]
        return [int(h[i:i + 2], 16) for i in (0, 2, 4)]
    try:
        r, g, b = rgb(hex_colour)
    except (ValueError, IndexError):
        return ""

    def far(name):
        r2, g2, b2 = rgb(NAMES[name])
        m = (r + r2) / 2
        return (2 + m / 256) * (r - r2) ** 2 + 4 * (g - g2) ** 2 + (2 + (255 - m) / 256) * (b - b2) ** 2
    return min(NAMES, key=far)


# ---------------------------------------------------------------- data sources
def _relative(path, shared):
    """A source path below the shared folder, with /; None if it lies elsewhere."""
    try:
        return Path(path).resolve().relative_to(Path(shared).resolve()).as_posix()
    except ValueError:
        return None


def _dataset_of(rel, datasets):
    """The listed dataset a path below the shared folder belongs to (the most specific heading), or None."""
    found = [ds for ds in datasets if rel in (ds.path, ds.path.rstrip("/")) or (ds.path.endswith("/") and rel.startswith(ds.path)) or rel.startswith(ds.path + "/")
             or any(rel == f.path or rel.startswith(f.path + "/") for f in ds.files)]
    return max(found, key=lambda ds: len(ds.path), default=None)


def _entry(name, info, purpose, path=""):
    return {"name": name, "purposes": [purpose], "what": info.get("what", ""), "cite": info.get("cite", ""), "licence": info.get("licence", ""),
            "url": info.get("url", ""), "page": info.get("page", ""), "downloaded": info.get("downloaded", ""), "path": path}


def data_sources(C, dem_plan=None, cover_plan=None, plan_dates=None, water_plan=None):
    """[dict] one per dataset the map uses, with what it is used for and its citation details, in the order of PURPOSES.
    C: the prep config; the plans: the dicts of the collect stages, when the map uses them; plan_dates: {"dem" / "cover" / "water": date the plan was made}."""
    uses, dates = [], plan_dates or {}
    for key, purpose in PURPOSES:
        if key == "DEM":
            uses.append((purpose, dem_plan, dates.get("dem"), []) if C.get("DEM_FROM_PLAN") else (purpose, None, None, C.get("DEM_SOURCES") or []))
            continue
        value = C.get(key)
        if value is None:                                   # the stage is not used: perhaps the tiler paints a file of your own
            own = C["BUILD"].get(BUILT_BY.get(key, ""))
            uses.append((purpose, None, None, [str((Path(C["BUILD_CONFIG"]).parent / own).resolve())] if own else []))
        elif value == "" and key in ("FOREST_SOURCE", "ALL_VEG_SOURCE", "CROPS_SOURCE"):
            uses.append((purpose, cover_plan, dates.get("cover"), []))
        elif value == "" and key == "WATER_SOURCE" and C.get("WATER_PROVIDER") is not None:
            uses.append((purpose, water_plan, dates.get("water"), []))
        else:
            uses.append((purpose, None, None, value if isinstance(value, list) else [value] if value else []))
    return credits_of(C["_PROJECT"], fetch.read(C["_PROJECT"]) or [], uses)


def credits_of(project, datasets, uses):
    """[dict] one per dataset with what it is used for. datasets: those the project lists (fetch.Dataset); uses: [(purpose, the plan its sources are
    in or None, date of that plan, paths of its sources)]."""
    shared = sources.shared_folder(project)
    out = {}

    def add(key, entry):
        if key in out:
            if entry["purposes"][0] not in out[key]["purposes"]:
                out[key]["purposes"] += entry["purposes"]
        else:
            out[key] = entry

    def from_plan(plan, purpose, when):
        for s in plan.get("sources", []):
            label = s.get("label") or s.get("name")
            if s.get("year") and str(s["year"]) not in label:
                label += f" {s['year']}"
            e = _entry(label, s.get("info", {}), purpose)
            e["downloaded"] = e["downloaded"] or (when or "")
            e["datum"] = s.get("datum", "")
            add("plan:" + s.get("folder", label), e)

    for purpose, plan, when, paths in uses:
        if plan:
            from_plan(plan, purpose, when)
        for p in paths:
            rel = _relative(p, shared)
            ds = rel and _dataset_of(rel, datasets)
            if ds:
                add("listed:" + ds.path, _entry(ds.info.get("what") or ds.path.rstrip("/").split("/")[-1], ds.info, purpose, ds.path))
            else:                                           # a file of your own, or one no list says anything about
                name = Path(p).name or str(p)
                add("own:" + str(p), {**_entry(name, {}, purpose, rel or str(p)), "own": True})
    return list(out.values())


def citation(e):
    """One citation in words: the source's own, if it has one, else made from what is known (title, link, date)."""
    when = e.get("downloaded")
    where = e.get("url") or e.get("page") or ""
    if e.get("cite"):
        cite = e["cite"]
        bare = cite.lower().startswith(("doi:", "http", "10.")) or len(cite) < 30     # a DOI, a link or an agency alone: the title goes in front
        if not cite.lower().startswith("doi:"):
            cite = cite[:1].upper() + cite[1:]
        if bare and e["name"] not in cite:
            cite = f"{(e.get('what') or e['name']).rstrip('.')}. {cite}"
        link = where.split(" ")[0] if where and not any(s in cite.lower() for s in ("http", "doi")) else ""
        return _sentences(cite, link, when and f"Accessed {when}")
    if e.get("own"):
        return f"{e['name']}: no source recorded. Add its origin to SOURCES.md (what, url or page, licence, cite) to have it credited here."
    return _sentences(e.get("what") or e["name"], where.split(" ")[0], when and f"Accessed {when}",
                      "[No citation listed: check the provider's recommended citation]")


def _sentences(*parts):
    """'A. B. C.' from the parts that are there; links keep no full stop of their own after them."""
    parts = [p.strip().rstrip(".") for p in parts if p]
    return " ".join(p if p.endswith("]") else p + "." for p in parts)


# ---------------------------------------------------------------- the facts
def facts(C, cfg, tiles=None, heights=None, template=None, dem_plan=None, cover_plan=None, plan_dates=None, size_mm=None, ground_m=None,
          water_plan=None, credits=None):
    """Everything the text needs, as a dict.
    C: the prep config; cfg: the tiler's config (from the graph, nodes/tiles.py); tiles: number of tiles (None = no grid yet);
    heights: (lowest, highest) land in metres, or None; template: the slicer template's settings (parse_template_settings), or {};
    size_mm: (width, height) of the whole map on the print; ground_m: the same on the ground, in metres (east-west, north-south); credits: the data sources (credits_of), None = worked out from C."""
    template = template or {}
    colours, kinds = template.get("filament_colour") or [], template.get("filament_settings_id") or []
    region = C.get("REGION") or Path(C["_PROJECT"]).name
    shift = 0.0
    if heights and cfg.HEIGHTS_FROM_LOWEST_LAND and heights[0] is not None:
        shift = max(0.0, heights[0] - cfg.MIN_LAND_ELEV_M)
    top_m = heights and heights[1] is not None and max(heights[1] - shift, cfg.MIN_LAND_ELEV_M)
    mm_per_m = 1000.0 / cfg.SCALE

    paints, short = {}, {}
    rows = [(getattr(cfg, key, None) or (getattr(cfg, same_as, None) if same_as else None), key, shows, word) for key, layer, same_as, shows, word in PAINTS
            if not layer or getattr(cfg, layer, None)]      # else the layer isn't painted
    if cfg.PAINT_ORDERED:                                   # a graph's own layers: known ones in the words above, with their name if it was changed
        words = {cut: next((s, w) for k, _, _, s, w in PAINTS if k == filament) for _, _, filament, _, _, cut in _PROJECT_LAYERS}
        for la in cfg.PAINT:
            shows, word = words.get(la.cut, (la.name.lower(), la.name.lower()))
            rows.append((la.filament, la.key, shows, word))
    for slot, key, shows, word in rows:
        if not isinstance(slot, int):
            continue
        if key == "BAMBU_SEA_FILAMENT" and not C.get("HAS_SEA", True):
            shows, word = "the solid base under the map", ""
        paints.setdefault(slot, []).append(shows)
        short.setdefault(slot, [])
        if word:
            short[slot].append(word)
    colour_rows, used = [], filaments.used_slots(cfg)
    number = (lambda slot: slot) if filaments.is_mixed(template) else (lambda slot: used.index(slot) + 1)          # as in the slicer files
    for slot in sorted(set(paints) & set(used)):
        hex_ = str(colours[slot - 1])[:7] if 0 < slot <= len(colours) else ""
        colour_rows.append({"slot": number(slot), "hex": hex_, "name": colour_name(hex_) if hex_ else "", "filament": str(kinds[slot - 1]) if 0 < slot <= len(kinds) else "",
                            "shows": paints[slot], "short": short[slot]})

    return {
        "region": region, "made_from_template": C.get("REGION_TEMPLATE") or "", "date": datetime.date.today().isoformat(),
        "scale": cfg.SCALE, "size_mm": size_mm, "ground_m": ground_m, "tiles": tiles, "projection": C.get("PROJECTION_LABEL", ""),
        "vert_exag": cfg.VERT_EXAG, "from_lowest": bool(cfg.HEIGHTS_FROM_LOWEST_LAND), "height_curve": cfg.HEIGHT_CURVE,
        "lowest_m": heights and heights[0], "highest_m": heights and heights[1],
        "top_mm": top_m and top_m * cfg.VERT_EXAG * mm_per_m, "true_top_mm": top_m and top_m * mm_per_m, "base_mm": cfg.BASE_MM,
        "dem_cell_m": C.get("DEM_RES_M"), "nozzle_mm": C.get("NOZZLE_MM"), "printer": (C["BUILD"].get("TARGET_PRINTER") or template.get("printer_model") or "") if getattr(cfg, "SLICER", "bambu") == "bambu" else
            f"{cfg.BED_W_MM:g} x {cfg.BED_D_MM:g} mm bed ({SLICERS[cfg.SLICER]})",
        "layer_mm": getattr(cfg, "LAYER_HEIGHT_ABOVE_SEA_MM", None), "colours": colour_rows,
        "dem_kind": (dem_plan or {}).get("kind", "") if C.get("DEM_FROM_PLAN") else "",
        "cover": cover_plan and {"label": cover_plan["sources"][0].get("label", ""), "year": cover_plan.get("year")} if cover_plan and cover_plan.get("sources") else None,
        "sources": credits if credits is not None else data_sources(C, dem_plan, cover_plan, plan_dates, water_plan),
        "order": ["bare land", *(la.name.lower() if la.name.istitle() else la.name[:1].lower() + la.name[1:] for la in cfg.PAINT), *(["neighbouring land"] if cfg.UNMAPPED_PATH else [])],
        "slicer": SLICERS[getattr(cfg, "SLICER", None) or "bambu"],
        "connectors": bool(getattr(cfg, "BOWTIES_PATH", None)), "holes": bool(getattr(cfg, "MOUNT_POINTS_PATH", None)),
        "rounded_edge": bool(getattr(cfg, "BULLNOSE_ENABLED", False)), "marks": bool(getattr(cfg, "MARKS_ENABLED", False)),
    }


# ---------------------------------------------------------------- the text
def _n(v, digits=0):
    return f"{v:,.{digits}f}"


def _scale(s):
    """1 : 1,861,616 -> also "1 mm = 1.86 km" """
    per_mm = s / 1000.0
    return f"1 : {_n(s)} (1 mm on the print = {per_mm / 1000:.3g} km)" if per_mm >= 1000 else f"1 : {_n(s)} (1 mm on the print = {per_mm:.3g} m)"


def _distance(m):
    """1,234 km (767 mi); short ones in metres and feet."""
    if m >= 10_000:
        return f"{_n(m / 1000)} km ({_n(m / 1609.344)} mi)"
    if m >= 1000:
        return f"{m / 1000:.1f} km ({m / 1609.344:.1f} mi)"
    return f"{_n(m)} m ({_n(m / 0.3048)} ft)"


def _list(words):
    words = list(words)
    return " and ".join([", ".join(words[:-1]), words[-1]] if len(words) > 1 else words)


def _credits(f):
    """Short credit line: the source names, one each."""
    names = []
    for e in f["sources"]:
        if not e.get("own"):
            names.append(e["name"])
    return "; ".join(dict.fromkeys(names))


def markdown(f):
    """The whole page."""
    L = []
    add = L.append
    size = f["size_mm"]
    size_text = f"{_n(size[0])} x {_n(size[1])} mm" if size else "size not known yet"
    tiles = f["tiles"]
    tile_text = f"{tiles} tile{'s' if tiles != 1 else ''}" if tiles else "tiles not laid out yet"
    exag = f"x {f['vert_exag']:g}"
    ref = "the lowest land on the map" if f["from_lowest"] else "sea level"

    add(f"# {f['region']}: citations and info")
    add("")
    add(f"_Made by Citations & Info on {f['date']}. Boilerplate to reword before use; the numbers and credits are what matter._")
    add("")
    add("## At a glance")
    add("")
    add(f"- Region: {f['region']}" + (f" (from the {f['made_from_template']} template)" if f["made_from_template"] else ""))
    add(f"- Scale: {_scale(f['scale'])}")
    add(f"- Size: {size_text}, printed as {tile_text}")
    if f.get("ground_m"):
        gw, gh = f["ground_m"]
        add(f"- Real-world width (east-west): {_distance(gw)}")
        add(f"- Real-world height (north-south): {_distance(gh)}")
    add(f"- Vertical exaggeration: {exag} (heights are {f['vert_exag']:g} times steeper than the horizontal scale)")
    add(f"- Heights count from {ref}" + (f"; height curve {f['height_curve']:g} (low ground lifted, peaks kept)" if f["height_curve"] < 1
                                         else f"; height curve {f['height_curve']:g} (low ground flattened, peaks kept)" if f["height_curve"] > 1 else ""))
    if f["highest_m"] is not None and f["top_mm"]:
        low = "sea level" if f["lowest_m"] < 1 else f"{_n(f['lowest_m'])} m"
        add(f"- Land from {low} to {_n(f['highest_m'])} m above sea level; the highest point stands {f['top_mm']:.1f} mm above "
            + ("the sea" if not f["from_lowest"] else "the lowest land") + f" on the print ({f['true_top_mm']:.2f} mm without exaggeration)")
    if f["projection"]:
        add(f"- Projection: {f['projection']}")
    add(f"- Terrain detail: {f['dem_cell_m']:,.0f} m cells; printed with a {f['nozzle_mm']:g} mm nozzle" if f["dem_cell_m"] else
        f"- Printed with a {f['nozzle_mm']:g} mm nozzle")
    if f["printer"]:
        add(f"- Printer: {f['printer']}" + (f", {f['layer_mm']:g} mm layers above sea level" if f["layer_mm"] else ""))
    add("")

    add("## Colours")
    add("")
    add("| Filament slot | Colour | What it shows |")
    add("|---|---|---|")
    for c in f["colours"]:
        colour = " ".join(x for x in (c["name"], f"`{c['hex']}`" if c["hex"] else "") if x) or "(not in the slicer template)"
        if c["filament"]:
            colour += f", {c['filament']}"
        add(f"| {c['slot']} | {colour} | {'; '.join(c['shows'])} |")
    add("")
    add(f"Painted in this order, later over earlier: {', '.join(f['order'])}. "
        "Colours follow the land's surface; the sea is flat.")
    add("")

    add("## How it was made")
    add("")
    heights = [e for e in f["sources"] if "terrain heights" in e["purposes"]]
    kind = {"bare ground": "a bare-earth model (the ground itself, without trees or buildings)",
            "surface": "a surface model (the tops of trees and buildings)"}.get(f["dem_kind"], "")
    add(f"The terrain comes from {_list(e['name'] for e in heights) or 'a digital elevation model'}"
        + (f", {kind}" if kind else "") + (f", averaged to cells of {f['dem_cell_m']:,.0f} m" if f["dem_cell_m"] else "")
        + f". It is shown at {_scale(f['scale'])}, with heights exaggerated {exag}"
        + (" and counted from the lowest land on the map rather than from sea level" if f["from_lowest"] else "")
        + (f", and bent by a height curve of {f['height_curve']:g}" if f["height_curve"] != 1 else "") + ". "
        f"The sea is flat, on top of a {f['base_mm']:g} mm solid base.")
    add("")
    covers = [(purpose, [e["name"] for e in f["sources"] if purpose in e["purposes"]])
              for purpose in ("land and coastline", "forest", "other vegetation", "cropland", "glaciers", "lakes and rivers", "rivers drawn as lines")]
    covers = [(p, n) for p, n in covers if n]
    if covers:
        add("The coloured areas were traced from map data and simplified to what can be printed: " +
            "; ".join(f"{p} from {_list(n)}" for p, n in covers) + ". "
            "Patches too small or too narrow to print were left out, and small gaps closed, so the colours are a generalised picture, "
            "not an exact one.")
        add("")
    add(f"The map was cut into {tile_text} that fit the printer's plate"
        + (", joined from behind by bow-tie keys" if f["connectors"] else "")
        + (", with screw holes in the back for mounting" if f["holes"] else "")
        + (", and with a rounded outer edge" if f["rounded_edge"] else "") + ". "
        "Each tile is one solid model with its colours painted on, printed in several filaments in one go"
        + (f" (printer: {f['printer']})" if f["printer"] else "") + f". Made with DEM tiler ({REPOSITORY}) and {f['slicer']}.")
    add("")

    add("## Data and citations")
    add("")
    for i, e in enumerate(f["sources"], 1):
        add(f"{i}. **{e['name']}**, for {_list(e['purposes'])}.  ")
        add(f"   {citation(e)}  ")
        details = [x for x in (e["what"] if e["what"] and e["what"] != e["name"] else "", e.get("datum") and f"Heights relative to {e['datum']}",
                               e["licence"] and f"Licence: {e['licence']}") if x]
        if details:
            add(f"   {'. '.join(d.rstrip('.') for d in details)}.")
        add("")
    if not f["sources"]:
        add("No data sources found yet.")
        add("")
    if any(e.get("own") for e in f["sources"]):
        add("Some files have no source recorded; their citations are missing above.")
        add("")

    add("## Blurbs to start from")
    add("")
    colours = "; ".join(f"{c['name'] or 'slot ' + str(c['slot'])} for {', '.join(c['short'])}" for c in f["colours"] if c["short"])
    credit = _credits(f)
    add(f"- **One line:** {f['region']} in relief, {_scale(f['scale']).split(' (')[0]}, heights {exag}.")
    add(f"- **Caption:** A 3D-printed relief map of {f['region']}, " + (f"{size_text} " if size else "") + f"at {_scale(f['scale']).split(' (')[0]}, "
        f"in {tile_text}. Heights are exaggerated {exag}"
        + (f"; the highest point rises {f['top_mm']:.0f} mm" if f["top_mm"] else "") + (f". Colours: {colours}." if colours else "."))
    add(f"- **Credit line:** Data: {credit or 'see above'}. Printed with DEM tiler.")
    add("")
    return "\n".join(L)
