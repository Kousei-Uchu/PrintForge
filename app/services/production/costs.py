"""Production cost calculation (spec 11). Pure and deterministic: all inputs are passed in and snapshotted.

Money is `Decimal` end to end. A component whose inputs are not configured is None (never zero) and is listed in
`missing`. The total is complete only when filament, electricity and machine cost are all known.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.core.config import ProductionConfig

CALCULATION_VERSION = 2
CENT4 = Decimal("0.0001")
COMPONENTS = ("filament", "electricity", "machine", "labour", "consumables", "packaging", "parts", "waste")
CORE = ("filament", "electricity", "machine")


def D(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def q(value: Decimal | None) -> Decimal | None:
    return None if value is None else value.quantize(CENT4, rounding=ROUND_HALF_UP)


def price_per_gram(spool_price: Any, usable_weight_g: Any) -> Decimal | None:
    """spool_purchase_price / usable_spool_weight_g (spec 11.2)."""
    p, w = D(spool_price), D(usable_weight_g)
    if p is None or w is None or w <= 0 or p < 0:
        return None
    return p / w


def power_group(slicer: str | None) -> str | None:
    """Bambu Studio jobs use the Bambu printers' numbers, OrcaSlicer jobs use the U1's (owner's rule)."""
    return {"bambu_studio": "bambu", "orcaslicer": "orca"}.get(slicer or "")


def resolve_power(cfg: ProductionConfig, printer: dict[str, Any] | None, slicer: str | None) -> dict[str, Any]:
    """Watts to cost a print at, and where the number came from. A printer's own average_power_w wins (you measured or set it for
    that machine). Otherwise: the highest average and highest maximum of the slicer's group in the power table, and a point
    between them chosen by the slider (percent) or a hard watt value kept between the two."""
    own = (printer or {}).get("average_power_w")
    group = power_group(slicer)
    rows = [e for e in cfg.power_table if e.group == group] if group else []
    avg = max((e.average_w for e in rows if e.average_w is not None), default=None)
    mx = max((e.max_w for e in rows if e.max_w is not None), default=None)
    out: dict[str, Any] = {"group": group, "table_average_w": avg, "table_max_w": mx, "mode": cfg.power_mode, "watts": None, "basis": None}
    if own:
        out.update(watts=float(own), basis="the printer's own average_power_w")
        return out
    if avg is not None and mx is not None and mx >= avg:
        if cfg.power_mode == "percent":
            w = avg + cfg.power_percent * (mx - avg)
            out.update(watts=round(w, 2), basis=f"{cfg.power_percent:.0%} of the way from average ({avg:g} W) to maximum ({mx:g} W), {group} printers")
        else:
            w = min(max(cfg.power_hard_w, avg), mx)
            clamp = "" if w == cfg.power_hard_w else f" (your {cfg.power_hard_w:g} W was outside {avg:g}-{mx:g} W, so it was held to the range)"
            out.update(watts=w, basis=f"hard value {w:g} W between average ({avg:g}) and maximum ({mx:g}), {group} printers{clamp}")
        out["percent_equivalent"] = None if mx == avg else round((w - avg) / (mx - avg), 4)
    elif cfg.power_mode == "watts":
        out.update(watts=cfg.power_hard_w, basis="hard value (the power table has no average and maximum for this slicer)")
    elif cfg.default_power_w is not None:
        out.update(watts=cfg.default_power_w, basis="production.default_power_w")
    return out


@dataclass
class CostResult:
    currency: str
    units: int
    components: dict[str, Decimal | None]
    total: Decimal | None
    is_complete: bool
    missing: list[str] = field(default_factory=list)
    not_configured: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    inputs: dict[str, Any] = field(default_factory=dict)


def calculate_cost(*, statistics: dict[str, Any], printer: dict[str, Any] | None, filaments: dict[str, dict[str, Any] | None],
                   cfg: ProductionConfig, units: int = 1, labour_minutes: float | None = None, slicer: str | None = None,
                   parts: dict[str, Any] | None = None) -> CostResult:
    """`statistics`: {time_s, usage: [{slot, weight_g}]}. `filaments`: slot -> inventory dict (spool_price,
    spool_weight_g, currency, name) or None when the slot is not mapped to a known filament."""
    if units < 1:
        raise ValueError("units must be >= 1")
    cur = cfg.currency.upper()
    missing: list[str] = []
    notes: list[str] = []
    not_configured: list[str] = []
    defaults_used: list[str] = []
    snapshot: dict[str, Any] = {"calculation_version": CALCULATION_VERSION, "currency": cur, "units": units,
                                "statistics": statistics, "printer": printer, "slicer": slicer, "defaults_used": defaults_used,
                                "config": cfg.model_dump(mode="json")}
    comp: dict[str, Decimal | None] = {k: None for k in COMPONENTS}
    time_s = statistics.get("time_s")
    hours = None if time_s is None else Decimal(str(time_s)) / Decimal(3600)

    # --- filament (11.2): each slot separately, then summed. Any unknown slot makes the whole component unknown.
    usage = statistics.get("usage") or []
    used: list[dict[str, Any]] = []
    total_f: Decimal | None = Decimal(0) if usage else None
    fb_price, fb_weight = D(cfg.fallback_spool_price), D(cfg.fallback_spool_weight_g)
    for u in usage:
        slot = str(u.get("slot"))
        fil = filaments.get(slot)
        w = D(u.get("weight_g"))
        ppg = None
        basis = None
        # A colour variant that reuses another variant's slice: the slicer's grams were computed with the sliced filament's density, so
        # rescale by the density ratio when the materials differ, and say so (the result is an estimate, not a new slice).
        if u.get("substituted") and w is not None and fil is not None:
            sd, fd = u.get("sliced_density_g_cm3"), fil.get("density_g_cm3")
            if sd and fd:
                if abs(fd - sd) / sd > 0.005:
                    w = w * D(fd) / D(sd)
                    notes.append(f"slot {slot}: grams rescaled by density {fd:g}/{sd:g} g/cm3 because this variant uses a different "
                                 f"filament than the slice (estimate, not re-sliced)")
            else:
                notes.append(f"slot {slot}: this variant uses a different filament than the slice but a density is missing, so the sliced "
                             f"grams were NOT rescaled")
        if fil is not None and (fil.get("currency") or cur).upper() != cur:
            missing.append(f"filament '{fil.get('name')}' is priced in {fil.get('currency')}, costs are in {cur} (no conversion is done)")
        else:
            price = D(fil.get("spool_price")) if fil is not None else None
            weight = D(fil.get("spool_weight_g")) if fil is not None else None
            label = f"'{fil.get('name')}'" if fil is not None else f"slot {slot} (not linked to a filament in your inventory)"
            if price is None and fb_price is not None:
                price = fb_price
                defaults_used.append(f"{label}: no spool price, default {fb_price} {cur} used")
            if weight is None and fb_weight is not None:
                weight = fb_weight
                defaults_used.append(f"{label}: no spool weight, default {fb_weight} g used")
            ppg = price_per_gram(price, weight)
            if ppg is None:
                missing.append(f"filament {label}: spool price or net spool weight missing, and no default is configured")
            else:
                basis = "default" if any(d.startswith(label) for d in defaults_used) else "filament entry"
        if w is None:
            missing.append(f"filament slot {slot}: the slicer did not report a weight")
        if ppg is None or w is None:
            total_f = None
            continue
        c = w * ppg
        used.append({"slot": slot, "filament": fil.get("name") if fil else None, "weight_g": str(w), "price_per_gram": str(ppg),
                     "cost": str(q(c)), "price_basis": basis})
        if total_f is not None:
            total_f += c
    if not usage:
        missing.append("no filament usage was reported by the slicer")
    comp["filament"] = total_f
    snapshot["filament_prices_used"] = used

    # --- electricity (11.3): estimated, from the chosen power figure and the slicer's estimated time
    pw = resolve_power(cfg, printer, slicer)
    power = pw["watts"] if pw["watts"] is not None else cfg.default_power_w
    tariff = D(cfg.electricity_tariff_per_kwh)
    snapshot["electricity"] = {"average_power_w": power, "power_basis": pw["basis"], "power_detail": pw,
                               "tariff_per_kwh": None if tariff is None else str(tariff), "label": "estimated (not measured)"}
    if hours is None:
        missing.append("electricity and machine cost: the slicer reported no print time")
    elif power is None:
        missing.append("electricity: no power figure (set the power table, the printer's average power, or production.default_power_w)")
    elif tariff is None:
        missing.append("electricity: set production.electricity_tariff_per_kwh")
    else:
        kwh = Decimal(str(power)) / 1000 * hours
        snapshot["electricity"]["kwh"] = str(kwh.quantize(Decimal("0.0001")))
        comp["electricity"] = kwh * tariff

    # --- machine (11.4): depreciation + maintenance allowance per hour
    if hours is not None:
        pp, life = D((printer or {}).get("purchase_price")), (printer or {}).get("lifetime_operating_hours")
        base = None
        if pp is not None and life and life > 0:
            if (printer or {}).get("currency", cur).upper() != cur:
                missing.append(f"machine: printer is priced in {printer.get('currency')}, costs are in {cur}")
            else:
                base = pp / Decimal(str(life))
        elif cfg.default_machine_cost_per_hour is not None:
            base = D(cfg.default_machine_cost_per_hour)
            notes.append("machine cost uses production.default_machine_cost_per_hour (the printer has no purchase price + lifetime)")
        else:
            missing.append("machine: set the printer's purchase price and lifetime hours (or production.default_machine_cost_per_hour)")
        maint = D((printer or {}).get("maintenance_per_hour"))
        if base is not None:
            if maint is None:
                notes.append("no maintenance/replacement-part allowance configured; purchase price alone understates machine cost")
            per_hour = base + (maint or Decimal(0))
            snapshot["machine"] = {"cost_per_hour": str(per_hour), "depreciation_per_hour": str(base),
                                   "maintenance_per_hour": None if maint is None else str(maint)}
            comp["machine"] = per_hour * hours

    # --- other costs (11.5): optional; unconfigured means excluded and reported, not zero
    lm = labour_minutes if labour_minutes is not None else cfg.labour_minutes_per_print
    if cfg.labour_rate_per_hour is not None and lm is not None:
        comp["labour"] = D(cfg.labour_rate_per_hour) * Decimal(str(lm)) / 60
    else:
        not_configured.append("labour")
    if cfg.consumables_per_hour is not None or cfg.consumables_per_print is not None:
        parts_c: list[Decimal] = []
        ok_c = True
        if cfg.consumables_per_hour is not None:
            if hours is None:
                ok_c = False
                missing.append("consumables: the slicer reported no print time for the per-hour rate")
            else:
                parts_c.append(D(cfg.consumables_per_hour) * hours)
        if cfg.consumables_per_print is not None:
            parts_c.append(D(cfg.consumables_per_print))
        if ok_c:
            comp["consumables"] = sum(parts_c, Decimal(0))
    else:
        not_configured.append("consumables")
    if cfg.packaging_per_unit is not None:
        comp["packaging"] = D(cfg.packaging_per_unit) * units
    else:
        not_configured.append("packaging")

    parts_unknown = False
    # --- additional parts (milestone 2): per product, so times the units made. Only when the product has part slots.
    if parts and parts.get("has_slots"):
        snapshot["parts"] = {"slots": [{"name": r["name"], "quantity": r["quantity"], "priced_by": r["priced_by"], "unit_cost": r["unit_cost"],
                                        "cost": r["cost"]} for r in parts["slots"]]}
        if parts["total"] is None:
            parts_unknown = True
            missing.extend(parts["missing"] or ["parts cost unknown"])
        else:
            comp["parts"] = parts["total"] * units

    # --- allowances ("waste" column): filament error margin + energy error margin (+ the optional failed-print allowance)
    fil_margin = cfg.waste_allowance_fraction if cfg.waste_allowance_fraction is not None else cfg.filament_error_margin
    allow: dict[str, str | None] = {}
    parts: list[Decimal] = []
    ok = True
    if fil_margin:
        if comp["filament"] is None:
            ok = False
        else:
            v = comp["filament"] * D(fil_margin)
            parts.append(v)
            allow["filament"] = str(q(v))
    if cfg.energy_error_margin:
        if comp["electricity"] is None:
            ok = False
        else:
            v = comp["electricity"] * D(cfg.energy_error_margin)
            parts.append(v)
            allow["energy"] = str(q(v))
    if cfg.failed_print_allowance_fraction:
        base_parts = [comp["filament"], comp["electricity"], comp["machine"]]
        if any(b is None for b in base_parts):
            ok = False
        else:
            v = sum(base_parts) * D(cfg.failed_print_allowance_fraction)  # type: ignore[arg-type]
            parts.append(v)
            allow["failed_print"] = str(q(v))
    if not fil_margin and not cfg.energy_error_margin and not cfg.failed_print_allowance_fraction:
        not_configured.append("waste")
    elif ok:
        comp["waste"] = sum(parts, Decimal(0))
    else:
        missing.append("allowances: need filament and electricity cost first")
    snapshot["allowances"] = {"filament_margin": fil_margin, "energy_margin": cfg.energy_error_margin, "amounts": allow}

    comp = {k: q(v) for k, v in comp.items()}
    known = [v for v in comp.values() if v is not None]
    is_complete = all(comp[k] is not None for k in CORE) and not parts_unknown
    total = q(sum(known, Decimal(0))) if known else None
    if not is_complete:
        notes.append("PARTIAL TOTAL: it only adds the components that could be calculated; see 'missing'")
    snapshot["labour_minutes"] = lm
    if defaults_used:
        notes.append("DEFAULTS USED: " + "; ".join(defaults_used))
    return CostResult(currency=cur, units=units, components=comp, total=total, is_complete=is_complete,
                      missing=missing, not_configured=not_configured, notes=notes, inputs=snapshot)
