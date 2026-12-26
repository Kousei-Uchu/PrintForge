"""Normalise a finished slice into the slicer-independent statistics schema (spec 10.3, 10.4)."""
from __future__ import annotations

import hashlib
import json
import logging
import math
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import ProductionConfig
from app.models.asset import Asset
from app.models.production import Filament, PrintStatistics, Printer
from app.models.slicing import SliceJob

log = logging.getLogger("forge.production")
SCHEMA_VERSION = 1
SOURCE = {"slicer_reported": "slicer_reported", "calculated": "calculated", "unknown": "unknown"}


def _slot_key(slot: Any) -> str:
    return str(slot)


def _sort_slots(slots: list[str]) -> list[str]:
    return sorted(slots, key=lambda x: (0, int(x)) if str(x).isdigit() else (1, str(x)))


def build_statistics(s: Session, job: SliceJob, cfg: ProductionConfig, slicer_banner: str | None = None) -> PrintStatistics | None:
    """Create the immutable statistics row for a completed job. Idempotent. Returns None if there is nothing to record."""
    existing = s.scalar(select(PrintStatistics).where(PrintStatistics.slice_job_id == job.id))
    if existing is not None:
        return existing
    if job.status != "completed" or not job.result_json or not job.result_json.get("plates"):
        return None
    res = job.result_json
    inputs = job.inputs_json or {}
    prod = inputs.get("production") or {}
    printer = s.get(Printer, prod["printer_id"]) if prod.get("printer_id") else None
    inv_ids: list[int] = list(prod.get("filament_ids") or [])
    inv = [s.get(Filament, i) for i in inv_ids]
    warnings: list[str] = list(res.get("warnings", []))

    # aggregate filament use per slot across plates
    slots: dict[str, dict[str, Any]] = {}
    for plate in res["plates"]:
        for f in plate.get("filaments", []):
            k = _slot_key(f.get("id"))
            e = slots.setdefault(k, {"slot": k, "material": f.get("type"), "colour_hex": f.get("color"),
                                     "weight_g": 0.0, "length_mm": 0.0, "_w_ok": True, "_l_ok": True})
            if f.get("used_g") is None:
                e["_w_ok"] = False
            else:
                e["weight_g"] += f["used_g"]
            if f.get("used_m") is None:
                e["_l_ok"] = False
            else:
                e["length_mm"] += f["used_m"] * 1000.0
    order = _sort_slots(list(slots))
    mapped: dict[str, Filament | None] = {k: None for k in order}
    # An assisted slice records exactly which colour slot and filament each extruder number stands for, so slots are mapped one by one
    # (an unfilled slot stays unmapped instead of voiding the others).
    plan_slots = {str(r["slot"]): r for r in (prod.get("slots") or [])}
    if plan_slots:
        for k in order:
            r = plan_slots.get(k)
            if r is None:
                warnings.append(f"the slicer reported filament slot {k}, which the assisted plan did not have")
            elif r.get("filament_id"):
                mapped[k] = s.get(Filament, r["filament_id"])
        absent = [f"{r['slot']} ({r.get('name')})" for r in plan_slots.values() if str(r["slot"]) not in slots]
        if absent:
            warnings.append(f"the plan had colour slot(s) {', '.join(absent)} but the slicer reported no filament use for them. Either "
                            f"nothing was printed in that colour or the slicer ignored the colour assignment in the generated plate "
                            f"(its file format is unverified, DECISIONS D37); open the sliced 3MF in the slicer to check")
    elif inv and len(inv) == len(order) and all(inv):
        mapped = dict(zip(order, inv))
    elif inv:
        warnings.append(f"{len(inv)} filament(s) were chosen but the slicer reported {len(order)} slot(s); "
                        "filaments were not linked to slots, so no filament cost can be calculated")

    usage: list[dict[str, Any]] = []
    prov_len = prov_vol = False
    total_w: float | None = 0.0
    total_l: float | None = 0.0
    total_v: float | None = 0.0
    for k in order:
        e, fil = slots[k], mapped[k]
        weight = round(e["weight_g"], 4) if e["_w_ok"] else None
        length = round(e["length_mm"], 3) if e["_l_ok"] else None
        volume = None
        if length is not None and fil is not None and fil.diameter_mm:
            volume = round(math.pi * (fil.diameter_mm / 2) ** 2 * length / 1000.0, 4)  # mm^3 -> cm^3
        if weight is not None and length is not None and fil and fil.diameter_mm and fil.density_g_cm3 and volume:
            expected = volume * fil.density_g_cm3
            if weight > 0 and abs(expected - weight) / weight > 0.2:
                warnings.append(f"slot {k}: length x diameter x density gives {expected:.1f} g but the slicer reported "
                                f"{weight:.1f} g; check the filament's diameter/density or the slicer-field mapping")
        total_w = None if (weight is None or total_w is None) else total_w + weight
        total_l = None if (length is None or total_l is None) else total_l + length
        total_v = None if (volume is None or total_v is None) else total_v + volume
        pr = plan_slots.get(k) or {}
        usage.append({"slot": k, "profile_id": None, "colour_slot_id": pr.get("colour_slot_id"), "colour_slot_name": pr.get("name"), "paint_filament": pr.get("paint_filament"),
                      "filament_source": pr.get("filament_source"), "filament_id": fil.id if fil else None,
                      "filament_name": fil.name if fil else None, "material": e["material"] or (fil.material_type if fil else None),
                      "colour": fil.colour_name if fil else None, "colour_hex": e["colour_hex"],
                      "weight_g": weight, "length_mm": length, "volume_cm3": volume})
    # the slicer's own total (plate weights) is preferred for the headline number; cross-check against the slot sum
    plate_total = (res.get("totals") or {}).get("filament_grams")
    headline_w = plate_total if plate_total is not None else (total_w if usage else None)
    if plate_total is not None and total_w not in (None, 0) and abs(plate_total - total_w) / plate_total > 0.02:
        warnings.append(f"plate weights total {plate_total} g but per-filament weights total {total_w:.2f} g")
    time_s = (res.get("totals") or {}).get("print_time_seconds")

    fp_src = json.dumps({"input": inputs.get("input_sha256"), "exe": inputs.get("executable"),
                         "profiles": sorted(p["sha256"] for p in inputs.get("profiles", [])), "plate": job.plate}, sort_keys=True)
    conf = {
        "printer_id": printer.id if printer else None,
        "printer_name": printer.name if printer else None,
        "machine_profile_ids": [p["id"] for p in inputs.get("profiles", []) if p["kind"] == "machine"],
        "process_profile_ids": [p["id"] for p in inputs.get("profiles", []) if p["kind"] == "process"],
        "filament_profile_ids": [p["id"] for p in inputs.get("profiles", []) if p["kind"] == "filament"],
        "filament_inventory_ids": inv_ids,
        "nozzle_diameter_mm": printer.nozzle_diameter_mm if printer else None,
        "layer_height_mm": None,
        "plate": job.plate,
        "assisted": prod.get("assisted"),
        "fingerprint": hashlib.sha256(fp_src.encode()).hexdigest(),
    }
    layers = res.get("layer_heights") or {}
    layer_count = sum(v["layers"] for v in layers.values()) or None
    confirmed = cfg.slicer_mapping_confirmed
    if not confirmed:
        warnings.append("slicer field mapping not yet confirmed against a real install (production.slicer_mapping_confirmed); "
                        "treat these numbers as unverified")
    prov = {
        "estimated_time_seconds": "slicer_reported" if time_s is not None else "unknown",
        "total_filament_weight_g": "slicer_reported" if headline_w is not None else "unknown",
        "total_filament_length_mm": "slicer_reported" if total_l not in (None,) and usage else "unknown",
        "total_filament_volume_cm3": "calculated" if total_v not in (None,) and usage else "unknown",
        "layer_count": "slicer_reported" if layer_count else "unknown", "plate_count": "slicer_reported",
        "layer_heights": "slicer_reported" if layer_count else "unknown",
        "actual_print_duration": "unknown",  # never inferred from the estimate (spec 10.4)
    }
    validation = {"slice_successful": True, "statistics_verified": bool(confirmed), "warnings": warnings}
    row = PrintStatistics(
        slice_job_id=job.id, product_id=job.product_id, asset_id=job.asset_id, printer_id=printer.id if printer else None,
        schema_version=SCHEMA_VERSION, estimated_time_seconds=time_s, layer_count=layer_count, plate_count=len(res["plates"]),
        total_filament_weight_g=headline_w,
        total_filament_length_mm=total_l if usage else None, total_filament_volume_cm3=total_v if usage else None,
        filament_usage_json=usage, raw_statistics_json={k: v for k, v in res.items() if k != "layer_heights"},
        layer_heights_json=layers or None,
        configuration_json={**conf, "source": {"slicer": job.slicer, "slicer_version": None, "slicer_banner": slicer_banner,
                                               "executable": inputs.get("executable"), "generated_at": str(job.finished_at)},
                            "input": {"asset_id": job.asset_id, "sha256": inputs.get("input_sha256")}},
        provenance_json=prov, validation_json=validation)
    s.add(row)
    s.flush()
    return row


def backfill(s: Session, cfg: ProductionConfig) -> int:
    """Create statistics for completed jobs that lack them (e.g. jobs finished before Phase 5)."""
    ids = s.scalars(select(SliceJob.id).where(SliceJob.status == "completed")).all()
    done = set(s.scalars(select(PrintStatistics.slice_job_id)))
    n = 0
    for jid in ids:
        if jid not in done and build_statistics(s, s.get(SliceJob, jid), cfg) is not None:
            n += 1
    return n
