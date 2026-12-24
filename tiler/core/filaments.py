"""The filaments an output node's files have: only those the map uses, moved up into slots 1, 2, 3, ... In the graph a slot is one of the slicer template's;
meshes keep those numbers, the files get the new ones. The same for all tiles of a map, so they print with the same filaments loaded."""
import re
from functools import lru_cache
from pathlib import Path

# settings of a Bambu Studio project with a value (or several) per filament, beside all that start with filament_
PER_FILAMENT = frozenset("""
activate_air_filtration additional_cooling_fan_speed additional_fan_full_speed_layer chamber_temperatures circle_compensation_speed
close_additional_fan_first_x_layers close_fan_the_first_x_layers close_optional_fan_first_x_layers complete_print_exhaust_fan_speed cool_plate_temp
cool_plate_temp_initial_layer cooling_perimeter_transition_distance cooling_slowdown_logic counter_coef_1 counter_coef_2 counter_coef_3 counter_limit_max
counter_limit_min default_filament_colour diameter_limit during_print_exhaust_fan_speed effect_plate_temp effect_plate_temp_initial_layer
enable_overhang_bridge_fan enable_pressure_advance eng_plate_temp eng_plate_temp_initial_layer fan_cooling_layer_time fan_max_speed fan_min_speed
fins_extrude_safe_temp first_x_layer_fan_speed first_x_layer_optional_fan_speed first_x_layer_part_fan_speed flush_volumes_vector full_fan_speed_layer
hole_coef_1 hole_coef_2 hole_coef_3 hole_limit_max hole_limit_min hot_plate_temp hot_plate_temp_initial_layer impact_strength_z ironing_fan_speed
long_retractions_when_ec min_temperature_when_ec no_slow_down_for_cooling_on_outwalls nozzle_temperature nozzle_temperature_initial_layer
nozzle_temperature_range_high nozzle_temperature_range_low optional_cooling_fan_speed optional_fan_full_speed_layer overhang_fan_speed
overhang_fan_threshold overhang_threshold_participating_cooling override_process_overhang_speed pre_start_fan_time pressure_advance
reduce_fan_stop_start_freq required_nozzle_HRC retraction_distances_when_ec slow_down_for_layer_cooling slow_down_layer_time slow_down_min_speed
supertack_plate_temp supertack_plate_temp_initial_layer temperature_vitrification textured_plate_temp textured_plate_temp_initial_layer
volumetric_speed_coefficients""".split())
ONE_SLOT = "support_filament", "support_interface_filament", "wall_filament", "sparse_infill_filament", "solid_infill_filament"      # "0" = the object's own


@lru_cache(256)
def _is_empty(path, changed):
    import pyogrio
    return pyogrio.read_info(path, force_feature_count=True)["features"] == 0


def is_empty(path):
    """Whether a layer has nothing in it (glaciers in Hawaii); False if that can't be told."""
    try:
        return _is_empty(str(path), Path(path).stat().st_mtime_ns)
    except Exception:
        return False


def used_slots(cfg):
    """The slots a map's tiles print with, in order: base and sea, bare land, layers and unmapped land that aren't empty, marks on the back."""
    used = {cfg.BAMBU_SEA_FILAMENT, cfg.LAND_BASE_FILAMENT, *(la.filament for la in cfg.PAINT if not is_empty(la.path))}
    if cfg.UNMAPPED_PATH and not is_empty(cfg.UNMAPPED_PATH):
        used.add(cfg.UNMAPPED_FILAMENT)
    if cfg.MARKS_ENABLED:
        used.add(cfg.MARK_FILAMENT)
    return tuple(sorted(used))


def in_words(used):
    """What moved, for the log; "" if nothing did."""
    return ", ".join(f"slot {old} -> {new}" for new, old in enumerate(used, 1) if new != old)


def recode(paint, used):
    """paint_color strings (build_tiles.paint_tree_code) with the slots' new numbers. Read from the end, a leaf is one digit (0, 4, 8: slots 0 to 2) or C and
    the digit after it (slot - 3); every other digit is a split."""
    from tiler.core.build_tiles import paint_code
    to = {paint_code(old)[::-1]: paint_code(new)[::-1] for new, old in enumerate(used, 1)}
    if all(a == b for a, b in to.items()):
        return paint
    return re.sub("C.|[48]", lambda m: to[m[0]], "\n".join(map(str, paint))[::-1])[::-1].split("\n")


def is_mixed(tpl):
    """Whether a project has filaments mixed from others, by their slots: those are left as they are."""
    return any(str(v) == "1" for v in tpl.get("filament_is_mixed") or ())


def _kept(tpl, used):
    """(number of filaments of a project, those of them that are used; None: nothing to leave out)."""
    n = len(tpl["filament_colour"]) if isinstance(tpl.get("filament_colour"), list) else 0
    keep = [s for s in used if s <= n]
    return n, keep if keep and len(keep) < n else None


def compact(tpl, used):
    """The settings of a Bambu Studio project (parsed) with only these filaments, in slots 1, 2, 3, ...; the same object if it has no others."""
    n, keep = _kept(tpl, used)
    if keep is None:
        return tpl
    index = tpl.get("filament_self_index") or []                    # settings with a value per kind of nozzle: which filament each belongs to
    counts = {k: list(map(int, v.split(","))) for k, _, v in (str(x).partition(":") for x in tpl.get("filament_dev_value_count") or ())}

    def pick(key, v):
        if len(v) == n:
            return [v[s - 1] for s in keep]
        if len(counts.get(key, ())) == n and sum(counts[key]) == len(v):
            starts = [sum(counts[key][:i]) for i in range(n + 1)]
            return [x for s in keep for x in v[starts[s - 1]:starts[s]]]
        if len(v) == len(index):
            return [x for s in keep for x, i in zip(v, index) if int(i) == s]
        each = len(v) // n
        return [x for s in keep for x in v[(s - 1) * each:s * each]] if len(v) % n == 0 else v

    out = {}
    for key, v in tpl.items():
        if key in ONE_SLOT:
            v = str(keep.index(int(v)) + 1) if str(v).isdigit() and int(v) in keep else "0"
        elif not isinstance(v, list):
            pass
        elif key == "flush_volumes_matrix":                          # from x to, for each nozzle
            if len(v) % (n * n) == 0:
                v = [v[at + (a - 1) * n + b - 1] for at in range(0, len(v), n * n) for a in keep for b in keep]
        elif key in ("different_settings_to_system", "inherits_group"):                 # print, each filament, printer
            if len(v) == n + 2:
                v = [v[0], *(v[s] for s in keep), v[-1]]
        elif key == "filament_self_index":
            v = [str(keep.index(int(i)) + 1) for s in keep for i in v if int(i) == s]
        elif key == "filament_dev_value_count":
            v = [f"{k}:{','.join(str(c[s - 1]) for s in keep)}" if len(c) == n else f"{k}:{','.join(map(str, c))}" for k, c in counts.items()]
        elif key in ("first_layer_print_sequence", "other_layers_print_sequence"):      # an order picked by hand: Studio's own again
            v = ["0"]
        elif key in PER_FILAMENT or key.startswith("filament_"):
            v = pick(key, v)
        out[key] = v
    if "other_layers_print_sequence_nums" in out:
        out["other_layers_print_sequence_nums"] = "0"
    return out


def compact_plate(meta, tpl, used):
    """[(key, value)] of a plate (build_tiles.read_template_plate_meta), as compact(): which nozzle each filament is on."""
    n, keep = _kept(tpl, used)
    if keep is None:
        return meta
    return [(k, " ".join(parts[s - 1] for s in keep) if k != "filament_map_mode" and len(parts := v.split()) == n else v) for k, v in meta]
