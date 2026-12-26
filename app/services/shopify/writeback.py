"""Shopify metafield write-back (spec 7.5, 17.4, Phase 8).

Guarantees, in the order they are enforced:
1. Disabled by default. Writing needs BOTH `shopify.write_back_enabled: true` in config.yaml (the operator's switch) AND a
   person's recorded approval in the UI. The agent cannot give either.
2. Plan first, apply second. A plan is computed from local data only (nothing is sent to Shopify), shows every value, and is
   frozen. Applying writes exactly the plan; a plan older than `writeback_plan_ttl_hours` must be re-made.
3. Only the `forge` namespace and only the seven keys below are ever written. Nothing else is read for writing or touched.
4. Before writing a field the live metafield is read. A value that differs from what Forge last wrote (someone edited it in
   Shopify) or that Forge never wrote is a CONFLICT and is left alone. Writes use compareDigest, so a change made between the
   read and the write also fails instead of overwriting.
5. Unknown is never sent as zero: fields without a value are skipped. Costs that are incomplete are not sent as the unit cost.
6. Slicer-derived numbers are blocked until `production.slicer_mapping_confirmed` is true (DECISIONS D18).
7. Every plan, approval, definition creation and write is audited, with the origin (user, AI tool call, background worker).
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import AppConfig
from app.core.database import utcnow
from app.core.exceptions import ForgeError, InvalidOperationError, NotFoundError
from app.models.agent import AgentJob, AgentMemory
from app.models.audit_log import record_audit
from app.models.product import Product
from app.models.production import PrintStatistics, Printer, ProductRecommendation
from app.models.writeback import ShopifyMetafieldState, ShopifyWritebackRun
from app.services.production import service as prod
from app.services.shopify.client import (
    ShopifyAuthError, ShopifyClient, ShopifyError, ShopifyQueryError, ShopifyThrottled, ShopifyTransportError,
)
from app.services.shopify.queries import (
    METAFIELD_DEFINITION_CREATE, METAFIELD_DEFINITIONS, METAFIELDS_SET, PRODUCT_METAFIELDS, SHOP_QUERY,
)

log = logging.getLogger("forge.writeback")

NAMESPACE = "forge"
APPROVAL_KEY = "shopify.writeback.approval"
CONFIRM_PHRASE = "ENABLE SHOPIFY WRITES"
MAX_PER_CALL = 25                      # Shopify's documented limit for metafieldsSet


class WritebackError(ForgeError):
    code = "writeback_error"


class WritebackDisabled(ForgeError):
    code = "writeback_disabled"


@dataclass(frozen=True)
class FieldDef:
    key: str
    name: str
    type: str
    description: str
    derived_from_slicer: bool = True


FIELDS: tuple[FieldDef, ...] = (
    FieldDef("print_time_seconds", "Forge: print time (seconds)", "number_integer",
             "Slicer-estimated print time for one print job of the recommended configuration, in seconds."),
    FieldDef("filament_usage", "Forge: filament usage (g)", "number_decimal",
             "Slicer-estimated filament weight in grams for the recommended configuration."),
    FieldDef("filament_cost", "Forge: filament cost per unit", "money",
             "Estimated filament cost per unit (slicer weight x configured spool price). An estimate, not a measurement."),
    FieldDef("production_cost", "Forge: production cost per unit", "money",
             "Estimated total production cost per unit. Only sent when every cost component is known."),
    FieldDef("printer_profile", "Forge: printer profile", "single_line_text_field",
             "Name of the printer the recommended configuration was sliced for.", derived_from_slicer=False),
    FieldDef("last_calculated", "Forge: last calculated", "date_time",
             "When Forge calculated the cost (UTC).", derived_from_slicer=False),
    FieldDef("production_status", "Forge: production status", "single_line_text_field",
             "'estimated' when all cost components are known, 'partial' when some are not configured.", derived_from_slicer=False),
)
FIELD_BY_KEY = {f.key: f for f in FIELDS}


# ------------------------------------------------------------------------------------------------ values


def _q2(d: Decimal) -> Decimal:
    return d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def money_value(amount: Decimal, currency: str) -> str:
    return json.dumps({"amount": str(_q2(amount)), "currency_code": currency.upper()}, separators=(",", ":"))


def canon(type_: str, value: Any) -> str:
    """Comparable form of a metafield value (Shopify may format values differently from how they were sent)."""
    try:
        if type_ == "number_integer":
            return str(int(Decimal(str(value))))
        if type_ == "number_decimal":
            return format(Decimal(str(value)).normalize(), "f")
        if type_ == "money":
            v = value if isinstance(value, dict) else json.loads(value)
            return f"{_q2(Decimal(str(v['amount'])))} {str(v['currency_code']).upper()}"
        if type_ == "date_time":
            d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            d = d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d.astimezone(timezone.utc)   # no tz = GMT (Shopify docs)
            return d.strftime("%Y-%m-%dT%H:%M:%S")
    except (ValueError, KeyError, TypeError, InvalidOperation):
        pass
    return str(value)


def _candidate_values(s: Session, st: PrintStatistics, cost: Any) -> dict[str, tuple[Any, str | None]]:
    """key -> (value string or None, reason when None). Unknown stays unknown.

    Every value is per unit (one complete product). The slicer reports a whole plate, so when the cost record says the plate made
    several units, or shared the plate with other products, time and filament are divided the same way the money values are:
    plate value x this product's share / units. With no cost record the units are unknown and the plate value is used as is.
    """
    out: dict[str, tuple[Any, str | None]] = {}
    units = cost.units if cost is not None else 1
    share = float((cost.calculation_inputs_json or {}).get("plate_share", 1.0)) if cost is not None else 1.0
    factor = share / units
    out["print_time_seconds"] = ((str(int(round(st.estimated_time_seconds * factor))), None) if st.estimated_time_seconds is not None
                                 else (None, "the slicer did not report a print time"))
    out["filament_usage"] = ((str((Decimal(str(st.total_filament_weight_g)) * Decimal(str(factor))).quantize(Decimal("0.01"))), None)
                             if st.total_filament_weight_g is not None else (None, "the slicer did not report a filament weight"))
    if cost is None:
        reason = "no cost has been calculated for this configuration"
        for k in ("filament_cost", "production_cost", "last_calculated", "production_status"):
            out[k] = (None, reason)
    else:
        out["filament_cost"] = ((money_value(cost.filament_cost / units, cost.currency), None) if cost.filament_cost is not None
                                else (None, "filament cost is unknown (spool price or weight missing)"))
        if cost.total_cost is not None and cost.is_complete:
            out["production_cost"] = (money_value(cost.total_cost / units, cost.currency), None)
        else:
            missing = ", ".join((cost.calculation_inputs_json or {}).get("not_configured", []) or
                                (cost.calculation_inputs_json or {}).get("missing", [])) or "some components"
            out["production_cost"] = (None, f"cost is incomplete ({missing}); a partial total is not sent as the cost")
        out["last_calculated"] = (cost.created_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"), None)
        out["production_status"] = ("estimated" if cost.is_complete else "partial", None)
    printer = s.get(Printer, st.printer_id) if st.printer_id else None
    out["printer_profile"] = ((printer.name[:255], None) if printer else (None, "no printer is recorded for this configuration"))
    return out


# ------------------------------------------------------------------------------------------------ enable / approval


def approval_state(s: Session) -> dict[str, Any]:
    row = s.get(AgentMemory, APPROVAL_KEY)
    return dict(row.value_json) if row and isinstance(row.value_json, dict) else {"enabled": False}


def writes_allowed(cfg: AppConfig, s: Session) -> tuple[bool, str | None]:
    if not cfg.shopify.write_back_enabled:
        return False, ("Shopify write-back is switched off. The operator must set shopify.write_back_enabled: true in config.yaml, "
                       "then a person must approve it on the Products page.")
    if not approval_state(s).get("enabled"):
        return False, "Shopify write-back has not been approved. Approve it on the Products page first."
    return True, None


def require_writes_allowed(cfg: AppConfig, s: Session) -> None:
    ok, why = writes_allowed(cfg, s)
    if not ok:
        raise WritebackDisabled(why)


def enable(cfg: AppConfig, s: Session, confirm: str, actor: str = "user") -> dict[str, Any]:
    if not cfg.shopify.write_back_enabled:
        raise WritebackDisabled("shopify.write_back_enabled is false in config.yaml. Set it to true and restart Forge first; "
                                "this is a deliberate two-step opt-in.")
    if confirm != CONFIRM_PHRASE:
        raise InvalidOperationError(f"type the confirmation phrase exactly: {CONFIRM_PHRASE}")
    value = {"enabled": True, "approved_by": actor, "approved_at": utcnow().isoformat(),
             "scope_note": "Needs the write_products scope on the Shopify access token; only the 'forge' metafield namespace is written."}
    s.merge(AgentMemory(key=APPROVAL_KEY, value_json=value))
    record_audit(s, actor_type="user", actor_id=actor, action="shopify.writeback.enabled", resource_type="shopify",
                 operation={"namespace": NAMESPACE, "keys": [f.key for f in FIELDS]})
    return value


def disable(s: Session, actor: str = "user") -> None:
    s.merge(AgentMemory(key=APPROVAL_KEY, value_json={"enabled": False, "disabled_by": actor, "disabled_at": utcnow().isoformat()}))
    record_audit(s, actor_type="user", actor_id=actor, action="shopify.writeback.disabled", resource_type="shopify")


# ------------------------------------------------------------------------------------------------ plan


def create_plan(s: Session, cfg: AppConfig, product_ids: list[int] | None = None, *, limit: int = 500,
                actor_type: str = "user", actor_id: str | None = None) -> ShopifyWritebackRun:
    """Compute what would be written. Local data only; nothing is sent to Shopify. Allowed while write-back is off (preview)."""
    q = (select(Product, ProductRecommendation).join(ProductRecommendation, ProductRecommendation.product_id == Product.id)
         .where(Product.remote_state == "present").order_by(Product.id))
    if product_ids:
        q = q.where(Product.id.in_(product_ids))
    rows = s.execute(q.limit(limit)).all()
    confirmed = cfg.production.slicer_mapping_confirmed
    states: dict[tuple[int, str], ShopifyMetafieldState] = {}
    if rows:
        for st_row in s.scalars(select(ShopifyMetafieldState).where(ShopifyMetafieldState.product_id.in_([p.id for p, _ in rows]))):
            states[(st_row.product_id, st_row.key)] = st_row
    items: list[dict[str, Any]] = []
    for p, rec in rows:
        st = s.get(PrintStatistics, rec.statistics_id)
        item: dict[str, Any] = {"product_id": p.id, "gid": p.shopify_gid, "title": p.title, "statistics_id": rec.statistics_id,
                                "cost_id": None, "status": "pending", "fields": []}
        if st is None:
            item.update(status="blocked", reason="the recommended slice result no longer exists")
            items.append(item)
            continue
        cost = prod.latest_cost(s, st.id, p.id)
        item["cost_id"] = cost.id if cost else None
        values = _candidate_values(s, st, cost)
        for f in FIELDS:
            value, why = values[f.key]
            fld: dict[str, Any] = {"key": f.key, "type": f.type, "value": value, "action": "write", "reason": None}
            if value is None:
                fld.update(action="skip", reason=why)
            elif f.derived_from_slicer and not confirmed:
                fld.update(action="blocked", reason="slicer numbers are not confirmed yet (set production.slicer_mapping_confirmed "
                                                    "after comparing one slice with the slicer's own window)")
            else:
                prev = states.get((p.id, f.key))
                if prev is not None and canon(f.type, prev.last_value) == canon(f.type, value):
                    fld.update(action="unchanged", reason="same value Forge last wrote")
                else:
                    fld["action"] = "update" if prev is not None else "new"
                if f.type == "money":
                    fld["currency"] = json.loads(value)["currency_code"]
            item["fields"].append(fld)
        # production_status and last_calculated alone change whenever a cost is recalculated; never write them on their own
        writes = [f for f in item["fields"] if f["action"] in ("new", "update")]
        data_writes = [f for f in writes if f["key"] not in ("last_calculated", "production_status", "printer_profile")]
        if writes and not data_writes:
            for f in writes:
                f.update(action="unchanged", reason="only bookkeeping fields would change")
            writes = []
        if not writes:
            item["status"] = "nothing_to_do"
        items.append(item)
    run = ShopifyWritebackRun(status="planned", plan_json={"items": items}, created_by=actor_type, shop=cfg.shopify.shop,
                              api_version=cfg.shopify.api_version)
    run.summary_json = plan_summary(items, cfg)
    s.add(run)
    s.flush()
    record_audit(s, actor_type=actor_type, actor_id=actor_id, action="shopify.writeback.plan", resource_type="shopify_writeback_run",
                 resource_id=run.id, operation={"product_ids": product_ids}, result=run.summary_json)
    return run


def plan_summary(items: list[dict[str, Any]], cfg: AppConfig) -> dict[str, Any]:
    count = {"new": 0, "update": 0, "unchanged": 0, "blocked": 0, "skip": 0}
    for it in items:
        for f in it["fields"]:
            count[f["action"]] = count.get(f["action"], 0) + 1
    warnings = []
    if not cfg.production.slicer_mapping_confirmed:
        warnings.append("Slicer numbers are unconfirmed, so time, filament and cost fields are blocked in this plan.")
    return {"products_considered": len(items), "products_with_writes": sum(1 for i in items if i["status"] == "pending"),
            "fields": count, "metafields_to_write": count["new"] + count["update"], "warnings": warnings}


def plan_is_stale(run: ShopifyWritebackRun, cfg: AppConfig) -> bool:
    return utcnow() - run.created_at > timedelta(hours=cfg.shopify.writeback_plan_ttl_hours)


def approve_run(s: Session, cfg: AppConfig, run_id: int, approved_by: str, actor_type: str = "user") -> ShopifyWritebackRun:
    """Mark a planned run approved (the caller then enqueues the job). Checks every gate again."""
    require_writes_allowed(cfg, s)
    run = s.get(ShopifyWritebackRun, run_id)
    if run is None:
        raise NotFoundError("write-back run not found")
    if run.status != "planned":
        raise InvalidOperationError(f"this run is {run.status}; only a planned run can be applied")
    if plan_is_stale(run, cfg):
        raise InvalidOperationError(f"this plan is older than {cfg.shopify.writeback_plan_ttl_hours} hours; make a new plan so it reflects current data")
    if (run.summary_json or {}).get("metafields_to_write", 0) == 0:
        raise InvalidOperationError("this plan has nothing to write")
    run.status, run.approved_by, run.approved_at = "queued", approved_by, utcnow()
    record_audit(s, actor_type=actor_type, actor_id=approved_by, action="shopify.writeback.approved", resource_type="shopify_writeback_run",
                 resource_id=run.id, operation={"fields": run.summary_json["metafields_to_write"]})
    return run


def reconcile_run(s: Session, run: ShopifyWritebackRun) -> None:
    """A run whose job ended without the executor finishing it (cancelled, retries exhausted) must not stay 'running'."""
    if run.status in ("queued", "running") and run.job_id:
        job = s.get(AgentJob, run.job_id)
        if job is not None and job.status in ("failed", "cancelled"):
            run.status = job.status
            run.finished_at = run.finished_at or utcnow()
            run.error_text = run.error_text or ((job.error_json or {}).get("message") or "the job ended before the run finished")


# ------------------------------------------------------------------------------------------------ definitions


def check_definitions(client: ShopifyClient) -> dict[str, dict[str, Any]]:
    """key -> {state: present|missing|type_mismatch, existing_type}."""
    data = client.execute(METAFIELD_DEFINITIONS, {"namespace": NAMESPACE})
    have = {n["key"]: n for n in (data.get("metafieldDefinitions") or {}).get("nodes", [])}
    out: dict[str, dict[str, Any]] = {}
    for f in FIELDS:
        d = have.get(f.key)
        if d is None:
            out[f.key] = {"state": "missing", "wanted_type": f.type}
        elif (d.get("type") or {}).get("name") != f.type:
            out[f.key] = {"state": "type_mismatch", "wanted_type": f.type, "existing_type": (d.get("type") or {}).get("name")}
        else:
            out[f.key] = {"state": "present", "wanted_type": f.type}
    return out


def ensure_definitions(s: Session, cfg: AppConfig, client: ShopifyClient, actor_type: str = "user", actor_id: str | None = None) -> dict[str, Any]:
    """Create the missing typed definitions (never alters or deletes an existing one)."""
    require_writes_allowed(cfg, s)
    status = check_definitions(client)
    results: dict[str, Any] = {}
    for f in FIELDS:
        st = status[f.key]
        if st["state"] != "missing":
            results[f.key] = {"result": "exists" if st["state"] == "present" else "type_mismatch_left_alone", **st}
            continue
        payload = {"definition": {"name": f.name, "namespace": NAMESPACE, "key": f.key, "description": f.description,
                                  "type": f.type, "ownerType": "PRODUCT"}}
        res = client.execute(METAFIELD_DEFINITION_CREATE, payload)["metafieldDefinitionCreate"]
        errs = res.get("userErrors") or []
        if errs:
            results[f.key] = {"result": "error", "errors": [{"code": e.get("code"), "message": e.get("message")} for e in errs]}
        else:
            results[f.key] = {"result": "created"}
        record_audit(s, actor_type=actor_type, actor_id=actor_id, action="shopify.metafield_definition.create", resource_type="shopify",
                     resource_id=f"{NAMESPACE}.{f.key}", operation=payload["definition"], result=results[f.key])
    s.commit()
    return results


# ------------------------------------------------------------------------------------------------ apply


def _remote_metafields(client: ShopifyClient, gid: str) -> dict[str, dict[str, Any]] | None:
    data = client.execute(PRODUCT_METAFIELDS, {"id": gid, "namespace": NAMESPACE})
    product = data.get("product")
    if product is None:
        return None
    return {n["key"]: n for n in (product.get("metafields") or {}).get("nodes", []) if n.get("namespace", NAMESPACE) == NAMESPACE}


def _save_items(sf: sessionmaker, run_id: int, items: list[dict[str, Any]], **fields: Any) -> None:
    with sf() as s:
        run = s.get(ShopifyWritebackRun, run_id)
        run.plan_json = {"items": items}          # reassigned so the JSON column is seen as changed
        for k, v in fields.items():
            setattr(run, k, v)
        s.commit()


def execute_run(sf: sessionmaker, cfg: AppConfig, client: ShopifyClient, run_id: int, *,
                check: Callable[[], None] = lambda: None, progress: Callable[[float], None] = lambda f: None,
                actor_type: str = "background_worker", actor_id: str | None = None) -> dict[str, Any]:
    """Apply an approved plan. Resumable: items already finished are skipped, and a write that landed before a crash is
    recognised on the next pass because the live value then equals the planned one."""
    with sf() as s:
        require_writes_allowed(cfg, s)
        run = s.get(ShopifyWritebackRun, run_id)
        if run is None:
            raise NotFoundError("write-back run not found")
        if run.status not in ("queued", "running"):
            raise InvalidOperationError(f"run {run_id} is {run.status}, not approved for writing")
        items = [dict(i) for i in (run.plan_json or {}).get("items", [])]
        run.status, run.started_at = "running", run.started_at or utcnow()
        s.commit()

    try:
        shop = client.execute(SHOP_QUERY)["shop"]
        defs = check_definitions(client)
    except ShopifyAuthError as exc:
        return _fail(sf, run_id, items, f"Shopify refused the request: {exc}")
    shop_currency = str(shop.get("currencyCode") or "").upper()
    mism = {k: v for k, v in defs.items() if v["state"] == "type_mismatch"}
    if mism:
        return _fail(sf, run_id, items, "A metafield definition already exists with a different type "
                     + ", ".join(f"{NAMESPACE}.{k} is {v['existing_type']} (Forge needs {v['wanted_type']})" for k, v in mism.items())
                     + ". Forge will not change existing definitions; resolve it in Shopify admin.")
    warnings = [f"No metafield definition yet for {NAMESPACE}.{k}; values are still written with an explicit type. "
                "Create the definitions from the Products page to make them visible in Shopify admin."
                for k, v in defs.items() if v["state"] == "missing"][:1]

    counts = {"written": 0, "unchanged": 0, "conflicts": 0, "failed": 0, "blocked": 0, "products_done": 0, "products_failed": 0}
    todo = [i for i in items if i["status"] == "pending"]
    for n, item in enumerate(todo):
        check()                                   # raises JobCancelled when the job was cancelled / emergency stop
        _apply_item(sf, cfg, client, run_id, item, shop_currency, counts, actor_type, actor_id)
        _save_items(sf, run_id, items)
        progress((n + 1) / max(1, len(todo)))

    status = "completed" if not (counts["conflicts"] or counts["failed"] or counts["blocked"]) else "completed_with_issues"
    summary = {**(plan_summary(items, cfg)), "result": counts, "warnings": warnings}
    _save_items(sf, run_id, items, status=status, finished_at=utcnow(), summary_json=summary)
    with sf() as s:
        record_audit(s, actor_type=actor_type, actor_id=actor_id, action="shopify.writeback.finished", resource_type="shopify_writeback_run",
                     resource_id=run_id, result={"status": status, **counts})
        s.commit()
    return {"run_id": run_id, "status": status, **counts, "warnings": warnings}


def _fail(sf: sessionmaker, run_id: int, items: list, message: str) -> dict[str, Any]:
    _save_items(sf, run_id, items, status="failed", finished_at=utcnow(), error_text=message)
    raise WritebackError(message)


def _apply_item(sf: sessionmaker, cfg: AppConfig, client: ShopifyClient, run_id: int, item: dict[str, Any], shop_currency: str,
                counts: dict[str, int], actor_type: str, actor_id: str | None) -> None:
    try:
        remote = _remote_metafields(client, item["gid"])
    except ShopifyAuthError as exc:
        raise WritebackError(f"Shopify refused the request: {exc}") from exc
    if remote is None:
        item.update(status="skipped", reason="the product no longer exists in Shopify (run a full sync)")
        counts["products_failed"] += 1
        return
    with sf() as s:
        states = {r.key: r for r in s.scalars(select(ShopifyMetafieldState).where(ShopifyMetafieldState.product_id == item["product_id"]))}
        to_set: list[dict[str, Any]] = []
        field_by_key: dict[str, dict[str, Any]] = {}
        for fld in item["fields"]:
            if fld["action"] not in ("new", "update", "unchanged"):
                if fld["action"] == "blocked":
                    counts["blocked"] += 1
                continue
            if fld["action"] == "unchanged":
                counts["unchanged"] += 1
                continue
            if fld["type"] == "money" and fld.get("currency", "").upper() != shop_currency:
                fld.update(action="blocked", reason=f"cost currency {fld.get('currency')} differs from the shop currency {shop_currency}; "
                                                    "Shopify requires them to match and Forge does no conversion")
                counts["blocked"] += 1
                continue
            cur = remote.get(fld["key"])
            if cur is None:
                digest = None
            elif cur.get("type") != fld["type"]:
                fld.update(action="conflict", reason=f"Shopify holds {NAMESPACE}.{fld['key']} with type {cur.get('type')}, not {fld['type']}")
                counts["conflicts"] += 1
                continue
            elif canon(fld["type"], cur.get("value")) == canon(fld["type"], fld["value"]):
                fld.update(action="unchanged", reason="Shopify already holds this value")
                counts["unchanged"] += 1
                _remember(s, states, item, fld, run_id)
                continue
            else:
                prev = states.get(fld["key"])
                if prev is None or canon(fld["type"], prev.last_value) != canon(fld["type"], cur.get("value")):
                    fld.update(action="conflict", reason=("changed in Shopify since Forge last wrote it" if prev is not None
                                                          else "already has a value in Shopify that Forge did not write") + "; left untouched")
                    counts["conflicts"] += 1
                    continue
                digest = cur.get("compareDigest")
            to_set.append({"ownerId": item["gid"], "namespace": NAMESPACE, "key": fld["key"], "type": fld["type"],
                           "value": fld["value"], "compareDigest": digest})
            field_by_key[fld["key"]] = fld
        if not to_set:
            blocked = any(f["action"] in ("conflict", "blocked") for f in item["fields"])
            item["status"] = "conflict" if any(f["action"] == "conflict" for f in item["fields"]) else ("blocked" if blocked else "done")
            counts["products_done" if item["status"] == "done" else "products_failed"] += 1
            s.commit()
            return
        if len(to_set) > MAX_PER_CALL:
            raise WritebackError("internal error: more metafields than one metafieldsSet call allows")
        try:
            res = client.execute(METAFIELDS_SET, {"metafields": to_set})["metafieldsSet"]
        except ShopifyAuthError as exc:
            raise WritebackError("Shopify refused the write. The access token needs the write_products scope "
                                 f"(and the app must be allowed to write product metafields). Detail: {exc}") from exc
        errors = res.get("userErrors") or []
        if errors:
            stale = any(str(e.get("code")) in ("STALE_OBJECT", "INVALID_COMPARE_DIGEST") for e in errors)
            for key, fld in field_by_key.items():
                fld.update(action="conflict" if stale else "failed",
                           reason=("changed in Shopify while Forge was writing; nothing was written for this product" if stale else
                                   "Shopify rejected the write: " + "; ".join(f"{e.get('code')}: {e.get('message')}" for e in errors)[:300]))
            counts["conflicts" if stale else "failed"] += len(field_by_key)
            item["status"] = "conflict" if stale else "failed"
            counts["products_failed"] += 1
            record_audit(s, actor_type=actor_type, actor_id=actor_id, action="shopify.metafields.write", resource_type="product",
                         resource_id=item["product_id"], operation={"run_id": run_id, "keys": list(field_by_key)},
                         result={"ok": False, "errors": [{"code": e.get("code"), "message": e.get("message")} for e in errors]})
            s.commit()
            return
        for key, fld in field_by_key.items():
            fld["action"] = "written"
            _remember(s, states, item, fld, run_id)
            counts["written"] += 1
        item["status"] = "done"
        counts["products_done"] += 1
        record_audit(s, actor_type=actor_type, actor_id=actor_id, action="shopify.metafields.write", resource_type="product",
                     resource_id=item["product_id"],
                     operation={"run_id": run_id, "gid": item["gid"], "namespace": NAMESPACE,
                                "values": {k: f["value"] for k, f in field_by_key.items()}},
                     result={"ok": True, "written": list(field_by_key)})
        s.commit()


def _remember(s: Session, states: dict[str, ShopifyMetafieldState], item: dict[str, Any], fld: dict[str, Any], run_id: int) -> None:
    row = states.get(fld["key"])
    value = canon(fld["type"], fld["value"])
    if row is None:
        row = ShopifyMetafieldState(product_id=item["product_id"], key=fld["key"], type=fld["type"], last_value=value)
        s.add(row)
        states[fld["key"]] = row
    row.type, row.last_value, row.last_written_at, row.run_id = fld["type"], value, utcnow(), run_id
    row.statistics_id, row.cost_id = item.get("statistics_id"), item.get("cost_id")


# ------------------------------------------------------------------------------------------------ start (shared by API and agent tool)


def open_client(sync_manager: Any, cfg: AppConfig, cancelled: Callable[[], bool] = lambda: False) -> ShopifyClient:
    """Same client (and test transport) the sync uses; credentials come from the environment only."""
    from app.services.shopify.synchronisation import make_client
    factory = getattr(sync_manager, "_client_factory", None)
    return factory(cancelled) if factory else make_client(cfg.shopify, cancelled)


def start_run(engine: Any, sf: sessionmaker, cfg: AppConfig, run_id: int, *, approved_by: str, actor_type: str,
              origin: str, session_id: int | None = None, parent_job_id: int | None = None) -> int:
    """Approve a planned run and enqueue the job that applies it. Returns the job id."""
    with sf() as s:
        approve_run(s, cfg, run_id, approved_by, actor_type)
        s.commit()
    try:
        job_id = engine.enqueue("shopify_writeback", {"run_id": run_id}, origin=origin, session_id=session_id,
                                parent_job_id=parent_job_id, description=f"Write Forge data to Shopify metafields (run {run_id})")
    except Exception:
        with sf() as s:                                  # could not start: the approval must not linger as if it had been used
            run = s.get(ShopifyWritebackRun, run_id)
            run.status, run.approved_by, run.approved_at = "planned", None, None
            s.commit()
        raise
    with sf() as s:
        s.get(ShopifyWritebackRun, run_id).job_id = job_id
        s.commit()
    return job_id
