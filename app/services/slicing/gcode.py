"""How much filament a G-code file spends on purging and on the prime tower (0.49.0, DECISIONS D81).

Streams the file line by line (a plate can be hundreds of MB). Amounts are millimetres of filament, so the ratio does not depend on density.

Markers understood (feature = what the slicer says it is printing now):
  Bambu Studio     ``; FEATURE: Prime tower``  and  ``; FLUSH_START`` ... ``; FLUSH_END``
  OrcaSlicer       ``;TYPE:Prime tower`` / ``; FEATURE: ...`` and ``;WIPE_TOWER_START`` ... ``;WIPE_TOWER_END`` (the Orca spelling is from Orca's
                   documented G-code; the Aussie sample sent on 2026-12-17 held only the first 400 lines, so it has NOT been confirmed against a full Orca file)
Tower = extrusion while the feature name contains "tower" or between the WIPE_TOWER markers. Purge = extrusion between FLUSH_START and FLUSH_END that
is not already counted as tower. Retract / un-retract pairs are netted out (a 1 mm retract followed by a 1 mm un-retract is not new filament).
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

_E = re.compile(r"(?:^|\s)E(-?\d*\.?\d+)")
_T = re.compile(r"T(\d+)\b")


def analyse(path: str | Path) -> dict[str, Any]:
    feature = "start"
    in_flush = in_tower_block = False
    relative = True                     # M83 relative E (both slicers' default); M82 switches to absolute
    last_e = 0.0
    retracted = 0.0
    total = tower = purge_outside = flush_all = 0.0
    tool_changes = 0
    tools: set[int] = set()
    by_feature: dict[str, float] = {}
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if not line:
                continue
            c = line[0]
            if c == ";":
                if line.startswith("; FEATURE:"):
                    feature = line[10:].strip()
                elif line.startswith(";TYPE:"):
                    feature = line[6:].strip()
                elif line.startswith("; FLUSH_START"):
                    in_flush = True
                elif line.startswith("; FLUSH_END"):
                    in_flush = False
                elif line.startswith((";WIPE_TOWER_START", "; WIPE_TOWER_START")):
                    in_tower_block = True
                elif line.startswith((";WIPE_TOWER_END", "; WIPE_TOWER_END")):
                    in_tower_block = False
                continue
            if c == "T" and line[1:2].isdigit():
                m = _T.match(line)
                if m:
                    tool_changes += 1
                    tools.add(int(m.group(1)))
                continue
            if line.startswith("M82"):
                relative = False
                continue
            if line.startswith("M83"):
                relative = True
                continue
            if line.startswith("G92"):
                m = _E.search(line)
                if m:
                    last_e = float(m.group(1))
                continue
            if not (line.startswith("G1") or line.startswith("G0")):
                continue
            m = _E.search(line.split(";", 1)[0])
            if not m:
                continue
            e = float(m.group(1))
            delta = e if relative else e - last_e
            last_e = e
            if delta < 0:
                retracted += -delta
                continue
            if delta == 0:
                continue
            if retracted > 0:                   # the un-retract that undoes an earlier retract is not new filament
                back = min(retracted, delta)
                retracted -= back
                delta -= back
            if delta <= 0:
                continue
            total += delta
            by_feature[feature] = by_feature.get(feature, 0.0) + delta
            is_tower = in_tower_block or "tower" in feature.lower()
            if is_tower:
                tower += delta
            if in_flush:
                flush_all += delta
                if not is_tower:
                    purge_outside += delta
    return {"total_mm": round(total, 2), "tower_mm": round(tower, 2), "purged_mm": round(purge_outside, 2), "flush_mm_all": round(flush_all, 2),
            "tool_changes": tool_changes, "filaments_used": len(tools),
            "features_mm": {k: round(v, 2) for k, v in sorted(by_feature.items(), key=lambda kv: -kv[1])[:20]}}


def analyse_many(paths: list[str | Path]) -> dict[str, Any]:
    """Sum of `analyse` over several G-code files (one per plate)."""
    out: dict[str, Any] = {"total_mm": 0.0, "tower_mm": 0.0, "purged_mm": 0.0, "flush_mm_all": 0.0, "tool_changes": 0, "filaments_used": 0, "files": []}
    for p in paths:
        a = analyse(p)
        for k in ("total_mm", "tower_mm", "purged_mm", "flush_mm_all"):
            out[k] = round(out[k] + a[k], 2)
        out["tool_changes"] += a["tool_changes"]
        for name, mm in a["features_mm"].items():
            out.setdefault("features_mm", {})[name] = round(out.get("features_mm", {}).get(name, 0.0) + mm, 2)
        out["filaments_used"] = max(out["filaments_used"], a["filaments_used"])
        out["files"].append({"file": Path(p).name, **{k: a[k] for k in ("total_mm", "tower_mm", "purged_mm")}})
    return out
