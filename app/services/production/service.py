"""Cost records, product production summaries, analytics and export (Phase 5)."""
from __future__ import annotations

import csv
import io
from collections import defaultdict
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import ProductionConfig
from app.core.database import utcnow
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.asset import Asset
from app.models.audit_log import record_audit
from app.models.matching import ProductAsset
from app.models.product import Product, Variant
from app.models.slicing import SliceJob
from app.models.production import Filament, FilamentSpool, PrintStatistics, Printer, ProductionCost, ProductRecommendation, SpoolType
from app.services.parts.service import product_parts_cost
from app.services.production.costs import CALCULATION_VERSION, COMPONENTS, calculate_cost, price_per_gram


def printer_dict(p: Printer) -> dict[str, Any]:
    return {c: getattr(p, c) for c in ("id", "name", "manufacturer", "model", "variant", "nozzle_diameter_mm", "build_volume_x",
            "build_volume_y", "build_volume_z", "slicer_backend", "slicer_profile_id", "average_power_w", "purchase_price",
            "lifetime_operating_hours", "maintenance_per_hour", "currency", "notes",
            "connection_type", "connection_url", "connection_config_json", "total_print_seconds",
            "telemetry_last_synced_at", "telemetry_last_error",
            "is_active", "created_at", "updated_at")}


FILAMENT_FIELDS = ("id", "name", "manufacturer", "brand", "material_type", "material_variant", "colour_name", "colour_hex",
                   "diameter_mm", "density_g_cm3", "spool_weight_g", "remaining_weight_g", "spool_price", "currency",
                   "slicer_profile_id", "url", "spool_count", "transmission_distance_mm", "reflectivity", "roughness", "finish",
                   "is_placeholder", "notes", "is_active", "created_at", "updated_at")


def filament_dict(f: Filament, detail: bool = False) -> dict[str, Any]:
    d = {c: getattr(f, c) for c in FILAMENT_FIELDS}
    d["property_origins"] = f.property_origins_json or {}
    d["has_material"] = bool(f.material_json)
    ppg = price_per_gram(f.spool_price, f.spool_weight_g)
    d["price_per_gram"] = None if ppg is None else ppg.quantize(Decimal("0.000001"))
    if detail:
        d["material"] = f.material_json
    return d


SPOOL_TYPE_FIELDS = ("id", "name", "manufacturer", "material", "empty_weight_g", "notes", "is_active", "created_at", "updated_at")
SPOOL_FIELDS = ("id", "filament_id", "spool_type_id", "barcode", "label", "gross_weight_g", "tare_weight_g",
                "net_weight_g", "initial_net_weight_g", "status", "location", "notes", "last_weighed_at",
                "opened_at", "is_active", "created_at", "updated_at")


def spool_type_dict(t: SpoolType) -> dict[str, Any]:
    return {c: getattr(t, c) for c in SPOOL_TYPE_FIELDS}


def spool_dict(s: FilamentSpool, *, filament: Filament | None = None, spool_type: SpoolType | None = None) -> dict[str, Any]:
    d = {c: getattr(s, c) for c in SPOOL_FIELDS}
    if filament is not None:
        d["filament_name"] = filament.name
        d["filament_colour_hex"] = filament.colour_hex
        d["filament_material_type"] = filament.material_type
    if spool_type is not None:
        d["spool_type_name"] = spool_type.name
        d["spool_type_empty_weight_g"] = spool_type.empty_weight_g
    return d


def resolve_spool_weights(*, gross_weight_g: float | None, tare_weight_g: float | None, spool_type: SpoolType | None,
                          net_weight_g: float | None, initial_net_weight_g: float | None) -> dict[str, float | None]:
    """Compute tare/net consistently. Explicit tare overrides spool type. Net can be given directly or derived from gross-tare."""
    tare = tare_weight_g
    if tare is None and spool_type is not None:
        tare = spool_type.empty_weight_g
    net = net_weight_g
    if gross_weight_g is not None and tare is not None:
        net = round(gross_weight_g - tare, 3)
    # clamp tiny negative from measurement noise
    if net is not None and net < 0 and net > -5:
        net = 0.0
    return {"tare_weight_g": tare, "net_weight_g": net, "initial_net_weight_g": initial_net_weight_g}


def apply_spool_weight_update(spool: FilamentSpool, *, gross_weight_g: float | None = ..., tare_weight_g: float | None = ...,
                              net_weight_g: float | None = ..., spool_type: SpoolType | None = None) -> None:
    if gross_weight_g is not ...:
        spool.gross_weight_g = gross_weight_g
    if tare_weight_g is not ...:
        spool.tare_weight_g = tare_weight_g
    if net_weight_g is not ...:
        spool.net_weight_g = net_weight_g
    resolved = resolve_spool_weights(
        gross_weight_g=spool.gross_weight_g,
        tare_weight_g=spool.tare_weight_g,
        spool_type=spool_type,
        net_weight_g=spool.net_weight_g,
        initial_net_weight_g=spool.initial_net_weight_g,
    )
    spool.tare_weight_g = resolved["tare_weight_g"]
    spool.net_weight_g = resolved["net_weight_g"]
    spool.last_weighed_at = utcnow()
    if spool.initial_net_weight_g is None and spool.net_weight_g is not None:
        spool.initial_net_weight_g = spool.net_weight_g
    # auto status hints
    if spool.net_weight_g is not None and spool.net_weight_g <= 0 and spool.status not in ("retired", "lost"):
        spool.status = "empty"


def cost_dict(c: ProductionCost | None, detail: bool = False) -> dict[str, Any] | None:
    if c is None:
        return None
    d = {"id": c.id, "statistics_id": c.statistics_id, "slice_job_id": c.slice_job_id, "currency": c.currency, "units": c.units,
         **{f"{k}_cost": getattr(c, f"{k}_cost") for k in COMPONENTS}, "total_cost": c.total_cost,
         "unit_cost": None if c.total_cost is None else (c.total_cost / c.units).quantize(Decimal("0.0001")),
         "is_complete": c.is_complete, "calculation_version": c.calculation_version, "created_at": c.created_at,
         "label": "estimated: filament from slicer weight x your spool price, electricity from configured power, not measured"}
    inputs = c.calculation_inputs_json or {}
    d["missing"], d["not_configured"], d["notes"] = inputs.get("missing", []), inputs.get("not_configured", []), inputs.get("notes", [])
    d["defaults_used"] = inputs.get("defaults_used", [])
    if detail:
        d["inputs"] = inputs
    return d


def latest_cost(s: Session, statistics_id: int, product_id: int | None = None) -> ProductionCost | None:
    """Newest cost for a statistics record. Plate-share costs of *other* products that shared the plate are never returned for
    the job's own product; pass product_id to get the cost of a specific product on a shared plate."""
    st = s.get(PrintStatistics, statistics_id)
    own = st.product_id if st is not None else None
    q = select(ProductionCost).where(ProductionCost.statistics_id == statistics_id)
    if product_id is not None and product_id != own:
        q = q.where(ProductionCost.product_id == product_id)
    else:
        q = q.where(ProductionCost.product_id.is_(None) | (ProductionCost.product_id == own))
    return s.scalar(q.order_by(ProductionCost.id.desc()).limit(1))


def stats_dict(st: PrintStatistics, cost: ProductionCost | None = None, detail: bool = False) -> dict[str, Any]:
    d = {"id": st.id, "slice_job_id": st.slice_job_id, "product_id": st.product_id, "asset_id": st.asset_id,
         "printer_id": st.printer_id, "schema_version": st.schema_version,
         "estimated_time_seconds": st.estimated_time_seconds, "layer_count": st.layer_count, "plate_count": st.plate_count,
         "total_filament_weight_g": st.total_filament_weight_g, "total_filament_length_mm": st.total_filament_length_mm,
         "total_filament_volume_cm3": st.total_filament_volume_cm3, "filament_usage": st.filament_usage_json,
         "provenance": st.provenance_json, "validation": st.validation_json, "layer_heights": st.layer_heights_json,
         "created_at": st.created_at,
         "latest_cost": cost_dict(cost)}
    if detail:
        d.update(configuration=st.configuration_json, raw_statistics=st.raw_statistics_json)
    return d


def calculate_for_statistics(s: Session, cfg: ProductionConfig, statistics_id: int, *, units: int = 1,
                             printer_id: int | None = None, labour_minutes: float | None = None,
                             actor: str = "local", plate_share: float = 1.0, share_note: str | None = None,
                             product_id: int | None = None, slot_filaments: dict[str, int | None] | None = None,
                             extra_inputs: dict[str, Any] | None = None, extra_notes: list[str] | None = None) -> ProductionCost:
    """slot_filaments: slot -> filament id (None = no filament known for that slot), for a colour variant that reuses this slice with
    different filaments. extra_inputs / extra_notes are recorded on the cost record (e.g. which variant, which slots were unfilled)."""
    st = s.get(PrintStatistics, statistics_id)
    if st is None:
        raise NotFoundError("statistics record not found")
    if units < 1:
        raise InvalidOperationError("units must be at least 1")
    if not 0 < plate_share <= 1:
        raise InvalidOperationError("plate_share must be between 0 (exclusive) and 1")
    pid = printer_id if printer_id is not None else st.printer_id
    printer = s.get(Printer, pid) if pid else None
    if pid and printer is None:
        raise NotFoundError("printer not found")
    fils: dict[str, dict[str, Any] | None] = {}
    usage = []
    for u in st.filament_usage_json or []:
        w = u.get("weight_g")
        slot = str(u["slot"])
        fid = (slot_filaments or {}).get(slot, u.get("filament_id"))
        f = s.get(Filament, fid) if fid else None
        entry = {"slot": u["slot"], "weight_g": None if w is None else w * plate_share}
        if slot_filaments and slot in slot_filaments and slot_filaments[slot] != u.get("filament_id"):
            sliced = s.get(Filament, u["filament_id"]) if u.get("filament_id") else None
            entry.update(substituted=True, sliced_density_g_cm3=None if sliced is None else sliced.density_g_cm3)
        usage.append(entry)
        fils[slot] = None if f is None else {"id": f.id, "name": f.name, "spool_price": f.spool_price, "spool_weight_g": f.spool_weight_g,
                                             "currency": f.currency, "density_g_cm3": f.density_g_cm3}
    parts_pid = product_id if product_id is not None else st.product_id
    res = calculate_cost(
        statistics={"statistics_id": st.id, "time_s": None if st.estimated_time_seconds is None else st.estimated_time_seconds * plate_share,
                    "usage": usage,
                    "time_source": (st.provenance_json or {}).get("estimated_time_seconds")},
        printer=None if printer is None else {"id": printer.id, "name": printer.name, "average_power_w": printer.average_power_w,
                                              "purchase_price": printer.purchase_price,
                                              "lifetime_operating_hours": printer.lifetime_operating_hours,
                                              "maintenance_per_hour": printer.maintenance_per_hour, "currency": printer.currency},
        filaments=fils, cfg=cfg, units=units, labour_minutes=labour_minutes,
        slicer=(s.get(SliceJob, st.slice_job_id).slicer if st.slice_job_id else None),
        parts=product_parts_cost(s, parts_pid, cfg.currency) if parts_pid else None)
    if extra_notes:
        res.notes.extend(extra_notes)
    res.inputs.update(missing=res.missing, not_configured=res.not_configured, notes=res.notes)
    if extra_inputs:
        res.inputs.update(extra_inputs)
    if plate_share != 1.0:
        res.inputs.update(plate_share=plate_share, plate_share_note=share_note or "this product's share of the plate (calculated)")
    row = ProductionCost(statistics_id=st.id, slice_job_id=st.slice_job_id, product_id=product_id, currency=res.currency, units=units,
                         filament_cost=res.components["filament"], electricity_cost=res.components["electricity"],
                         machine_cost=res.components["machine"], labour_cost=res.components["labour"],
                         consumables_cost=res.components["consumables"], packaging_cost=res.components["packaging"], parts_cost=res.components["parts"],
                         waste_cost=res.components["waste"], total_cost=res.total, is_complete=res.is_complete,
                         calculation_inputs_json=jsonable(res.inputs), calculation_version=CALCULATION_VERSION)
    s.add(row)
    s.flush()
    record_audit(s, actor_type="user", actor_id=actor, action="production.calculate_cost", resource_type="production_cost",
                 resource_id=row.id, operation={"statistics_id": st.id, "units": units},
                 result={"total": str(row.total_cost), "complete": row.is_complete})
    return row


def jsonable(o: Any) -> Any:
    if isinstance(o, Decimal):
        return str(o)
    if isinstance(o, dict):
        return {k: jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [jsonable(v) for v in o]
    return o


def set_recommendation(s: Session, product_id: int, statistics_id: int, note: str | None, actor: str = "local") -> ProductRecommendation:
    st = s.get(PrintStatistics, statistics_id)
    if st is None:
        raise NotFoundError("statistics record not found")
    if s.get(Product, product_id) is None:
        raise NotFoundError("product not found")
    if st.product_id != product_id:
        raise InvalidOperationError("that slice result belongs to a different product")
    rec = s.get(ProductRecommendation, product_id)
    if rec is None:
        rec = ProductRecommendation(product_id=product_id, statistics_id=statistics_id, note=note)
        s.add(rec)
    else:
        rec.statistics_id, rec.note = statistics_id, note
    record_audit(s, actor_type="user", actor_id=actor, action="production.recommend", resource_type="product",
                 resource_id=product_id, operation={"statistics_id": statistics_id})
    return rec


def product_summary(s: Session, product_id: int) -> dict[str, Any]:
    p = s.get(Product, product_id)
    if p is None:
        raise NotFoundError("product not found")
    rows = s.scalars(select(PrintStatistics).where(PrintStatistics.product_id == product_id)
                     .order_by(PrintStatistics.id.desc())).all()
    rec = s.get(ProductRecommendation, product_id)
    history = [stats_dict(r, latest_cost(s, r.id)) for r in rows]
    ref = next((h for h in history if rec and h["id"] == rec.statistics_id), history[0] if history else None)
    prices = [(v.price, v.currency) for v in s.scalars(select(Variant).where(Variant.product_id == product_id,
              Variant.remote_state == "present")) if v.price is not None]
    out: dict[str, Any] = {"product_id": p.id, "title": p.title, "recommended_statistics_id": rec.statistics_id if rec else None,
                           "recommendation_note": rec.note if rec else None,
                           "reference_is_recommended": bool(rec), "reference": ref, "history": history,
                           "retail": None, "cost_to_price": None}
    if prices:
        lo, hi = min(prices), max(prices)
        out["retail"] = {"min": lo[0], "max": hi[0], "currency": lo[1]}
        c = ref and ref["latest_cost"]
        if c and c["unit_cost"] is not None and lo[1] == c["currency"] and lo[0] > 0 and hi[0] > 0:
            out["cost_to_price"] = {"vs_lowest_price": (c["unit_cost"] / lo[0]).quantize(Decimal("0.001")),
                                    "vs_highest_price": (c["unit_cost"] / hi[0]).quantize(Decimal("0.001")),
                                    "complete_cost": c["is_complete"],
                                    "note": "unit cost / variant price; Shopify prices are never changed by Forge"}
        elif c and c["unit_cost"] is not None:
            out["cost_to_price_note"] = "retail price currency differs from the cost currency; no ratio shown"
    return out


def list_statistics(s: Session, product_id: int | None, page: int, page_size: int) -> dict[str, Any]:
    q = select(PrintStatistics)
    if product_id:
        q = q.where(PrintStatistics.product_id == product_id)
    total = s.scalar(select(func.count()).select_from(q.subquery()))
    rows = s.scalars(q.order_by(PrintStatistics.id.desc()).offset((max(page, 1) - 1) * page_size).limit(min(page_size, 200))).all()
    names = {a.id: a.filename for a in s.scalars(select(Asset).where(Asset.id.in_([r.asset_id for r in rows if r.asset_id])))}
    titles = {p.id: p.title for p in s.scalars(select(Product).where(Product.id.in_([r.product_id for r in rows if r.product_id])))}
    items = []
    for r in rows:
        d = stats_dict(r, latest_cost(s, r.id))
        d["asset_name"], d["product_title"] = names.get(r.asset_id), titles.get(r.product_id)
        items.append(d)
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def analytics(s: Session) -> dict[str, Any]:
    rows = s.scalars(select(PrintStatistics)).all()
    by_product: dict[int, list[PrintStatistics]] = defaultdict(list)
    for r in rows:
        if r.product_id:
            by_product[r.product_id].append(r)
    mats: dict[str, float] = defaultdict(float)
    for r in rows:
        for u in r.filament_usage_json or []:
            if u.get("weight_g") is not None:
                mats[f"{u.get('material') or 'unknown'} / {u.get('colour') or u.get('colour_hex') or 'unknown'}"] += u["weight_g"]
    times = [r.estimated_time_seconds for r in rows if r.estimated_time_seconds is not None]
    costs = []
    for pid, sts in by_product.items():
        rec = s.get(ProductRecommendation, pid)
        st = next((x for x in sts if rec and x.id == rec.statistics_id), max(sts, key=lambda x: x.id))
        c = latest_cost(s, st.id)
        if c and c.total_cost is not None:
            costs.append({"product_id": pid, "title": s.get(Product, pid).title, "unit_cost": (c.total_cost / c.units).quantize(Decimal("0.01")),
                          "currency": c.currency, "complete": c.is_complete})
    costs.sort(key=lambda x: x["unit_cost"], reverse=True)
    linked = set(s.scalars(select(ProductAsset.product_id).where(ProductAsset.status == "confirmed")))
    return {
        "label": "All figures are slicer estimates and calculated costs; nothing here is measured from a printer.",
        "statistics_records": len(rows), "products_with_statistics": len(by_product),
        "average_estimated_time_seconds": round(sum(times) / len(times), 1) if times else None,
        "total_estimated_filament_g": round(sum(r.total_filament_weight_g or 0 for r in rows), 2) if rows else None,
        "material_consumption_g": {k: round(v, 2) for k, v in sorted(mats.items(), key=lambda kv: -kv[1])},
        "most_expensive_products": costs[:10],
        "products_with_model_but_no_print_data": s.scalar(select(func.count(Product.id)).where(
            Product.id.in_(linked), Product.id.not_in(list(by_product) or [-1]))) if linked else 0,
    }


EXPORT_COLUMNS = ["statistics_id", "created_at", "product_id", "product_title", "asset", "slicer", "printer",
                  "estimated_time_seconds", "time_source", "filament_weight_g", "weight_source", "statistics_verified",
                  "currency", "units", "filament_cost", "electricity_cost", "machine_cost", "labour_cost",
                  "consumables_cost", "packaging_cost", "parts_cost", "waste_cost", "total_cost", "unit_cost", "cost_complete",
                  "cost_calculation_version", "cost_calculated_at"]


def export_rows(s: Session, product_id: int | None = None) -> list[dict[str, Any]]:
    out = []
    q = select(PrintStatistics).order_by(PrintStatistics.id)
    if product_id:
        q = q.where(PrintStatistics.product_id == product_id)
    for r in s.scalars(q):
        c = latest_cost(s, r.id)
        cd = cost_dict(c) or {}
        prov, val = r.provenance_json or {}, r.validation_json or {}
        pr = s.get(Printer, r.printer_id) if r.printer_id else None
        pt = s.get(Product, r.product_id) if r.product_id else None
        a = s.get(Asset, r.asset_id) if r.asset_id else None
        out.append({"statistics_id": r.id, "created_at": r.created_at, "product_id": r.product_id,
                    "product_title": pt.title if pt else None, "asset": a.filename if a else None,
                    "slicer": (r.configuration_json or {}).get("source", {}).get("slicer"), "printer": pr.name if pr else None,
                    "estimated_time_seconds": r.estimated_time_seconds, "time_source": prov.get("estimated_time_seconds"),
                    "filament_weight_g": r.total_filament_weight_g, "weight_source": prov.get("total_filament_weight_g"),
                    "statistics_verified": val.get("statistics_verified"), "currency": cd.get("currency"),
                    "units": cd.get("units"), **{f"{k}_cost": cd.get(f"{k}_cost") for k in COMPONENTS},
                    "total_cost": cd.get("total_cost"), "unit_cost": cd.get("unit_cost"), "cost_complete": cd.get("is_complete"),
                    "cost_calculation_version": cd.get("calculation_version"), "cost_calculated_at": cd.get("created_at")})
    return out


def export_csv(rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=EXPORT_COLUMNS, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        # spreadsheet formula injection: never let text from filenames/titles start a formula
        w.writerow({k: ("'" + v if isinstance(v, str) and v[:1] in "=+-@\t\r" else v) for k, v in r.items()})
    return buf.getvalue()
