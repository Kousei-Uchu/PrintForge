"""Combine several Bambu Studio / OrcaSlicer projects into one, keeping plates, per-object settings, paint and filaments.

The file with the most plates, then objects, is the main one: its printer and process settings stay. The others' plates are
added after its plates, their new filaments after its filaments. Object ids are renumbered so nothing collides."""
from __future__ import annotations

import json
import math
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from app.core.exceptions import InvalidOperationError

MODEL, CONFIG, PROJECT, RELS = "3D/3dmodel.model", "Metadata/model_settings.config", "Metadata/project_settings.config", "3D/_rels/3dmodel.model.rels"
# process settings the slicers also accept on a single object
PER_OBJECT = ("layer_height", "wall_loops", "sparse_infill_density", "sparse_infill_pattern", "top_shell_layers", "bottom_shell_layers",
              "brim_type", "brim_width", "enable_support", "support_type", "support_threshold_angle", "seam_position")
FILAMENT_KEYS = re.compile(r"^(filament_|default_filament_colour|nozzle_temperature|required_nozzle_HRC|.*_plate_temp|fan_|overhang_fan|"
                           r"slow_down|close_|first_x_layer|full_fan|reduce_fan|additional_|optional_|activate_air|during_print|complete_print|"
                           r"temperature_vitrification|enable_pressure|pressure_advance|enable_overhang_bridge|pre_start_fan|ironing_fan|"
                           r"long_retractions_when_ec|retraction_distances_when_ec|circle_compensation|counter_|hole_|diameter_limit|"
                           r"impact_strength|volumetric_speed|no_slow_down|cooling_|supertack|chamber_temp|override_process)")
FILAMENT_METADATA = ("extruder", "support_filament", "support_interface_filament", "wall_filament", "sparse_infill_filament", "solid_infill_filament")


def plate_origin(index: int, count: int, bed: tuple[float, float]) -> tuple[float, float]:
    """Where the slicer puts plate `index` (0-based) when the project has `count` plates."""
    value = math.sqrt(count)
    cols = int(value + 0.5)
    if value > cols:
        cols += 1
    return (index % cols) * bed[0] * 1.2, -(index // cols) * bed[1] * 1.2


def remap_paint(code: str, to: dict[int, int]) -> str:
    """Renumber the filaments in one paint_color code. Nibbles are read right to left, parents before children."""
    nib, out, pos = [int(c, 16) for c in reversed(code)], [], 0
    while pos < len(nib):
        n = nib[pos]
        pos += 1
        if n & 3:                                   # a split triangle: keep as it is, its children follow
            out.append(n)
            continue
        state = n >> 2
        if state == 3 and pos < len(nib):
            g = nib[pos]
            pos += 1
            while g == 0xF and pos < len(nib):
                state, g, pos = state + 15, nib[pos], pos + 1
            state += g
        state = to.get(state, state)
        if state < 3:
            out.append(state << 2)
        else:
            rest = state - 3
            out.append(0xC)
            while rest >= 15:
                out.append(0xF)
                rest -= 15
            out.append(rest)
    return "".join("0123456789ABCDEF"[n] for n in reversed(out))


class _Project:
    def __init__(self, path: Path):
        self.path = path
        try:
            with zipfile.ZipFile(path) as z:
                self.files = {i.filename: z.read(i.filename) for i in z.infolist()}
            self.config = ET.fromstring(self.files[CONFIG])
            self.settings = json.loads(self.files[PROJECT])
            self.model = self.files[MODEL].decode("utf-8")
            xs, ys = zip(*(tuple(map(float, p.split("x"))) for p in self.settings["printable_area"]))
        except (zipfile.BadZipFile, KeyError, ValueError, ET.ParseError) as exc:
            raise InvalidOperationError(f"{path.name} is not a Bambu Studio or OrcaSlicer project 3MF ({exc}). Open it in your slicer, "
                                        "save it as a project, and use that file.") from exc
        self.bed = (max(xs) - min(xs), max(ys) - min(ys))
        self.plates = self.config.findall("plate")
        self.objects = self.config.findall("object")
        self.colours: list[str] = self.settings.get("filament_colour") or ["#FFFFFF"]

    def filament(self, i: int) -> tuple[str, ...]:
        def at(key: str) -> str:
            v = self.settings.get(key) or []
            return str(v[i]).upper() if i < len(v) else ""
        return at("filament_colour"), at("filament_type"), at("filament_settings_id")

    def parts(self) -> list[str]:
        return [n for n in self.files if n.startswith("3D/") and n.endswith(".model")]

    def used_filaments(self) -> set[int]:
        used = set()
        for o in self.objects:
            own = _meta(o).get("extruder") or "1"
            used.add(int(own))
            for el in [o, *o.findall("part")]:
                used.update(int(v) for k, v in _meta(el).items() if k in FILAMENT_METADATA and v and v.isdigit())
        for name in self.parts():
            for code in set(re.findall(rb'paint_color="([0-9A-Fa-f]+)"', self.files[name])):
                seen: dict[int, int] = {}
                remap_paint(code.decode(), _Spy(seen))
                used.update(seen)
        return {n for n in used if 0 < n <= len(self.colours)}


class _Spy(dict):
    def __init__(self, seen: dict[int, int]):
        super().__init__()
        self.seen = seen

    def get(self, key: int, default: Any = None) -> Any:
        self.seen[key] = 1
        return default


def _meta(el: ET.Element) -> dict[str, str]:
    return {m.get("key"): m.get("value") for m in el.findall("metadata") if m.get("key")}


def _set_meta(el: ET.Element, key: str, value: str) -> None:
    for m in el.findall("metadata"):
        if m.get("key") == key:
            m.set("value", value)
            return
    el.insert(0, ET.Element("metadata", key=key, value=value))


def _add_filament(main: _Project, other: _Project, j: int) -> None:
    """Append filament j (0-based) of `other` to the settings of `main`, including its per-nozzle-variant rows."""
    n = len(main.colours)

    def rows(p: _Project) -> list[int]:
        return [int(x) for x in p.settings.get("filament_self_index") or range(1, len(p.colours) + 1)]
    mine, theirs = rows(main), rows(other)
    take = [r for r, f in enumerate(theirs) if f == j + 1] or [j]
    for key, value in main.settings.items():
        if not isinstance(value, list) or not FILAMENT_KEYS.match(key) or key == "filament_self_index":
            continue
        src = other.settings.get(key)
        if len(value) == n:
            value.append(src[j] if isinstance(src, list) and j < len(src) else value[0])
        elif len(value) == len(mine):
            value.extend(src[r] if isinstance(src, list) and r < len(src) else value[0] for r in take)
    if "filament_self_index" in main.settings:
        main.settings["filament_self_index"] = [str(x) for x in mine] + [str(n + 1)] * len(take)
    for key in ("different_settings_to_system", "inherits_group"):     # [process, one per filament..., printer]
        v = main.settings.get(key)
        if isinstance(v, list) and len(v) == n + 2:
            src = other.settings.get(key) or []
            v.insert(n + 1, src[j + 1] if j + 1 < len(src) else "")
    flush = main.settings.get("flush_volumes_matrix")
    if isinstance(flush, list) and n and len(flush) % (n * n) == 0:
        grown: list[str] = []
        for h in range(len(flush) // (n * n)):
            block = flush[h * n * n:(h + 1) * n * n]
            for r in range(n):
                grown += block[r * n:(r + 1) * n] + [block[r * n + (r - 1) % n] if n > 1 else "280"]
            grown += ["280"] * n + ["0"]
        main.settings["flush_volumes_matrix"] = grown
    vector = main.settings.get("flush_volumes_vector")
    if isinstance(vector, list) and len(vector) == 2 * n:
        vector.extend(vector[:2])


def _move(transform: str | None, dx: float, dy: float) -> str:
    v = (transform or "1 0 0 0 1 0 0 0 1 0 0 0").split()
    v[9], v[10] = f"{float(v[9]) + dx:.9g}", f"{float(v[10]) + dy:.9g}"
    return " ".join(v)


def _items(model: str) -> list[str]:
    return re.findall(r"<item\b[^>]*/>", model)


def _placed(p: _Project) -> list[tuple[str, int]]:
    """For each build item, in order: the object id and which copy of it this is."""
    seen: dict[str, int] = {}
    out = []
    for item in _items(p.model):
        oid = re.search(r'objectid="(\d+)"', item).group(1)
        out.append((oid, seen.get(oid, 0)))
        seen[oid] = seen.get(oid, 0) + 1
    return out


def _plate_of(p: _Project) -> dict[tuple[str, int], int]:
    return {(_meta(i).get("object_id"), int(_meta(i).get("instance_id") or 0)): k
            for k, plate in enumerate(p.plates) for i in plate.findall("model_instance")}


def _relayout(p: _Project, items: list[str], shift: dict[int, tuple[float, float]], warnings: list[str]) -> list[str]:
    where, out = _plate_of(p), []
    for item, key in zip(items, _placed(p)):
        dx, dy = shift[where.get(key, 0)]
        old = re.search(r'transform="([^"]*)"', item)
        k = where.get(key)
        if old and k is not None:        # a part centred off its plate would be taken over by the neighbouring plate
            v, origin = old.group(1).split(), plate_origin(k, len(p.plates), p.bed)
            local = [float(v[9 + a]) - origin[a] for a in (0, 1)]
            if not all(0 <= local[a] <= p.bed[a] for a in (0, 1)):      # well inside, so its edges clear the neighbour too
                fix = [min(max(local[a], p.bed[a] * .25), p.bed[a] * .75) - local[a] for a in (0, 1)]
                dx, dy = dx + fix[0], dy + fix[1]
                warnings.append(f"{p.path.name}: a part hung off plate {k + 1} and was moved back onto it; check its place")
        out.append(item.replace(old.group(0), f'transform="{_move(old.group(1), dx, dy)}"') if old else item)
    return out


def merge(paths: list[Path], out: Path) -> dict[str, Any]:
    if not paths:
        raise InvalidOperationError("choose at least one file")
    projects = [_Project(p) for p in paths]
    main = max(projects, key=lambda p: (len(p.plates), len(p.objects)))
    others = [p for p in projects if p is not main]
    total = sum(len(p.plates) for p in projects)
    if total > 36:
        raise InvalidOperationError(f"that makes {total} plates; the slicers allow 36")
    warnings: list[str] = []

    def target(index: int, src: _Project, local: int) -> tuple[float, float]:
        was = plate_origin(local, len(src.plates), src.bed)
        now = plate_origin(index, total, main.bed)
        return (now[0] - was[0] + (main.bed[0] - src.bed[0]) / 2, now[1] - was[1] + (main.bed[1] - src.bed[1]) / 2)

    items = _relayout(main, _items(main.model), {k: target(k, main, k) for k in range(len(main.plates))}, warnings)
    files = dict(main.files)
    objects_xml, rels_xml = [], []
    plates = len(main.plates)
    assemble = main.config.find("assemble")
    top = max(int(x) for n in main.parts() for x in re.findall(rb'<object id="(\d+)"', main.files[n]))
    identify = max([int(_meta(i).get("identify_id") or 0) for pl in main.plates for i in pl.findall("model_instance")] + [0])

    for number, other in enumerate(others, 1):
        offset = top
        top += max(int(x) for n in other.parts() for x in re.findall(rb'<object id="(\d+)"', other.files[n]))
        to: dict[int, int] = {}
        have = {main.filament(i): i + 1 for i in range(len(main.colours))}
        for n in sorted(other.used_filaments()):
            key = other.filament(n - 1)
            if key not in have:
                _add_filament(main, other, n - 1)
                have[key] = len(main.colours)
            to[n] = have[key]
        rename = {name: f"3D/Objects/m{number}_{Path(name).name}" for name in other.parts() if name != MODEL}

        def renumber(data: str) -> str:
            data = re.sub(r'(<object id=|\bobjectid=)"(\d+)"', lambda m: f'{m[1]}"{int(m[2]) + offset}"', data)
            for old, new in rename.items():
                data = data.replace(f'"/{old}"', f'"/{new}"')
            data = re.sub(r'(p:UUID=")[0-9a-fA-F]{2}', lambda m: f"{m[1]}{0xA0 + number:02x}", data)
            return re.sub(r'paint_color="([0-9A-Fa-f]+)"', lambda m: f'paint_color="{remap_paint(m[1], to)}"', data)

        for old, new in rename.items():
            files[new] = renumber(other.files[old].decode("utf-8")).encode("utf-8")
            rels_xml.append(f'<Relationship Target="/{new}" Id="rel-m{number}-{len(rels_xml)}" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>')
        objects_xml += re.findall(r"<object\b.*?</object>", renumber(other.model), flags=re.S)
        items += [renumber(i) for i in _relayout(other, _items(other.model), {k: target(plates + k, other, k) for k in range(len(other.plates))}, warnings)]

        differ = {k: other.settings[k] for k in PER_OBJECT if k in other.settings and k in main.settings and other.settings[k] != main.settings[k]}
        for obj in other.objects:
            obj.set("id", str(int(obj.get("id")) + offset))
            own = _meta(obj)
            _set_meta(obj, "extruder", str(to.get(int(own.get("extruder") or 1), 1)))
            for k, v in differ.items():
                if k not in own and isinstance(v, str):
                    _set_meta(obj, k, v)
            for part in obj.findall("part"):
                part.set("id", str(int(part.get("id")) + offset))
            for el in [obj, *obj.findall("part")]:
                for m in el.findall("metadata"):
                    if m.get("key") in FILAMENT_METADATA and el is not obj and (m.get("value") or "").isdigit() and int(m.get("value")):
                        m.set("value", str(to.get(int(m.get("value")), 1)))
                    elif m.get("key") in FILAMENT_METADATA[1:] and el is obj and (m.get("value") or "").isdigit() and int(m.get("value")):
                        m.set("value", str(to.get(int(m.get("value")), 1)))
            main.config.insert(len(main.config.findall("object")), obj)
        if differ:
            warnings.append(f"{other.path.name}: {', '.join(sorted(differ))} differ from the main file and were set on its objects; "
                            "its other print settings were replaced by the main file's")
        if other.settings.get("printer_model") != main.settings.get("printer_model"):
            warnings.append(f"{other.path.name} was made for {other.settings.get('printer_model')}; the project uses {main.settings.get('printer_model')}, "
                            "so check its plates fit")
        for plate in other.plates:
            plates += 1
            for m in list(plate.findall("metadata")):
                if m.get("key", "").endswith("_file") or m.get("key") == "filament_maps":   # pictures and maps belong to the old file
                    plate.remove(m)
            _set_meta(plate, "plater_id", str(plates))
            for inst in plate.findall("model_instance"):
                identify += 1
                _set_meta(inst, "object_id", str(int(_meta(inst)["object_id"]) + offset))
                _set_meta(inst, "identify_id", str(identify))
            position = list(main.config).index(main.config.findall("plate")[-1]) + 1 if main.config.findall("plate") else len(main.config)
            main.config.insert(position, plate)
        theirs = other.config.find("assemble")
        if theirs is not None:
            if assemble is None:
                assemble = ET.SubElement(main.config, "assemble")
            for a in theirs:
                a.set("object_id", str(int(a.get("object_id")) + offset))
                assemble.append(a)
        for name, what in (("Metadata/layer_heights_profile.txt", "variable layer heights"), ("Metadata/brim_ear_points.txt", "brim ears"),
                           ("Metadata/custom_gcode_per_layer.xml", "pauses or colour changes at a height"),
                           ("Metadata/cut_information.xml", "cut connector information")):
            data = other.files.get(name, b"")
            if data and (b"connector" in data if "cut_" in name else b"<layer" in data if "gcode" in name else True):
                warnings.append(f"{other.path.name}: its {what} could not be carried over; check them in the slicer")

    for plate in main.config.findall("plate"):
        maps = _meta(plate).get("filament_maps")
        if maps:
            v = maps.split()
            _set_meta(plate, "filament_maps", " ".join(v + ["1"] * (len(main.colours) - len(v))))
    for key in ("wipe_tower_x", "wipe_tower_y"):
        v = main.settings.get(key)
        if isinstance(v, list) and v:
            v.extend([v[0]] * (total - len(v)))
    if len(main.colours) > 16:
        warnings.append(f"the project now has {len(main.colours)} filaments; more than one AMS set may be needed")

    model = main.model.replace("</resources>", "".join(objects_xml) + "</resources>")
    model = re.sub(r"(<build\b[^>]*>).*?(</build>)", lambda m: m[1] + "".join(items) + m[2], model, flags=re.S)
    files[MODEL] = model.encode("utf-8")
    files[CONFIG] = ET.tostring(main.config, encoding="utf-8", xml_declaration=True)
    files[PROJECT] = json.dumps(main.settings, indent=4).encode("utf-8")
    if rels_xml:
        rels = files.get(RELS, b'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"></Relationships>')
        files[RELS] = rels.replace(b"</Relationships>", "".join(rels_xml).encode() + b"</Relationships>")
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_suffix(".part")
    with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        for name, data in files.items():
            z.writestr(name, data)
    part.replace(out)
    return {"main": main.path.name, "plates": plates, "objects": len(main.config.findall("object")), "filaments": len(main.colours), "warnings": warnings}
