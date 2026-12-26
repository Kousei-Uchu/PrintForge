"""Task types for the job engine. Each is a list of stages that persist a checkpoint when they finish."""
from __future__ import annotations

import hashlib
import json
import logging
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import String, cast, func, select

from app.core.exceptions import ForgeError, InvalidOperationError, NotFoundError, ScanAlreadyRunningError
from app.core.database import utcnow
from app.models.agent import AgentJob
from app.models.asset import Asset
from app.models.matching import ProductAsset
from app.models.product import Product, Variant
from app.models.production import PrintStatistics, ProductionCost
from app.models.scan import ScanRun
from app.models.product import ShopifySyncRun
from app.models.slicing import SliceJob, SlicerProfile
from app.services.jobs.engine import JobContext, JobEngine, JobCancelled, RetryableError, Stage, TaskType
from app.services.matching import matcher
from app.services.production import service as prod
from app.services.production.statistics import build_statistics
from app.services.slicing import service as slicing

log = logging.getLogger("forge.tasks")
TERMINAL_SLICE = ("completed", "failed", "cancelled", "interrupted")
TERMINAL_STATES_JOB = ("completed", "failed", "cancelled")


# ============================================================================= slice_and_cost

class SliceAndCostInput(BaseModel):
    asset_id: int | None = Field(None, ge=1)
    product_id: int | None = Field(None, ge=1)
    slicer: str | None = None
    profile_ids: list[int] = Field(default_factory=list, max_length=8)
    printer_id: int | None = Field(None, ge=1)
    filament_ids: list[int] = Field(default_factory=list, max_length=8)
    plate: int = Field(0, ge=0)
    units: int = Field(1, ge=1, le=10000)
    labour_minutes: float | None = Field(None, ge=0)
    fresh: bool = False
    export_project: bool = False

    @model_validator(mode="after")
    def _need_target(self) -> "SliceAndCostInput":
        if self.asset_id is None and self.product_id is None:
            raise ValueError("give asset_id or product_id")
        return self


def sliceable_asset_for_product(s: Any, product_id: int) -> tuple[Asset | None, str | None]:
    """The product's confirmed, available, loose, sliceable file. Returns (asset, None) or (None, reason)."""
    if s.get(Product, product_id) is None:
        raise NotFoundError("product not found")
    rows = s.execute(select(ProductAsset, Asset).join(Asset, Asset.id == ProductAsset.asset_id)
                     .where(ProductAsset.product_id == product_id, ProductAsset.status == "confirmed")).all()
    if not rows:
        return None, "no confirmed model file (confirm a match first)"
    ok = [(l, a) for l, a in rows if a.source_type == "file" and a.availability_status == "available"
          and a.extension.lower().lstrip(".") in slicing.SLICEABLE_EXTENSIONS]
    if not ok:
        return None, "its confirmed files are in an archive, missing or not a sliceable type"
    primary = [(l, a) for l, a in ok if l.relationship_type == "primary_model"] or ok
    if len(primary) > 1:
        names = ", ".join(a.filename for _, a in primary[:4])
        return None, f"more than one confirmed model file ({names}); name the asset to slice"
    return primary[0][1], None


def _fingerprint(asset_sha: str | None, slicer: str, version: str | None, profiles: list[dict], plate: int,
                 printer_id: int | None, filament_ids: list[int]) -> str:
    """Spec 14.5: source SHA-256, slicer name + version, machine/process/filament profile hashes, options."""
    payload = {"asset_sha256": asset_sha, "slicer": slicer, "slicer_version": version,
               "profiles": sorted((p["kind"], p["sha256"]) for p in profiles), "plate": plate,
               "printer_id": printer_id, "filament_ids": filament_ids}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _st_discover(ctx: JobContext) -> dict:
    inp = ctx.input
    with ctx.session() as s:
        if inp.get("asset_id"):
            asset = s.get(Asset, inp["asset_id"])
            if asset is None:
                raise NotFoundError("asset not found")
            product_id = inp.get("product_id")
        else:
            asset, why = sliceable_asset_for_product(s, inp["product_id"])
            if asset is None:
                raise InvalidOperationError(f"cannot choose a model for product {inp['product_id']}: {why}")
            product_id = inp["product_id"]
        if asset.source_type != "file":
            raise InvalidOperationError("this file is inside an archive; Forge does not extract archives, so extract it first")
        if asset.availability_status != "available":
            raise InvalidOperationError(f"asset is {asset.availability_status}; re-scan or restore the file")
        slicer = inp.get("slicer")
        if not slicer:
            from app.services.agent.tools.production import default_slicer
            slicer = default_slicer(ctx.cfg)
        return {"asset_id": asset.id, "filename": asset.filename, "sha256": asset.sha256, "product_id": product_id,
                "slicer": slicer}


def _st_prepare(ctx: JobContext) -> dict:
    inp, found = ctx.input, ctx.results["discover"]
    version = None
    warnings: list[str] = []
    try:
        probe = ctx.rt.slice_manager.probes.get(found["slicer"]) or ctx.rt.slice_manager.probe(found["slicer"])
        banner = probe.get("banner") or []
        version = banner[0] if banner else None
    except ForgeError as exc:
        raise InvalidOperationError(f"slicer problem: {exc}") from exc
    with ctx.session() as s:
        profiles = []
        for pid in dict.fromkeys(inp.get("profile_ids") or []):
            p = s.get(SlicerProfile, pid)
            if p is None:
                raise NotFoundError(f"profile {pid} does not exist")
            if p.slicer != found["slicer"]:
                raise InvalidOperationError(f"profile '{p.name}' belongs to {p.slicer}, not {found['slicer']}")
            if not Path(p.path).is_file():
                raise InvalidOperationError(f"profile file is missing on disk: {p.path}")
            if slicing._sha256(Path(p.path)) != p.sha256:
                raise InvalidOperationError(f"profile '{p.name}' changed on disk since it was registered; re-register it")
            profiles.append({"id": p.id, "kind": p.kind, "name": p.name, "sha256": p.sha256})
        fp = _fingerprint(found["sha256"], found["slicer"], version, profiles, inp.get("plate", 0), inp.get("printer_id"),
                          list(inp.get("filament_ids") or []))
        reuse = None
        if not inp.get("fresh"):
            for j in s.scalars(select(SliceJob).where(SliceJob.asset_id == found["asset_id"], SliceJob.status == "completed")
                               .order_by(SliceJob.id.desc()).limit(50)):
                if (j.inputs_json or {}).get("fingerprint") == fp and j.output_3mf and Path(j.output_3mf).is_file() \
                        and s.scalar(select(PrintStatistics.id).where(PrintStatistics.slice_job_id == j.id)):
                    reuse = j.id
                    break
        job = s.get(AgentJob, ctx.job_id)
        job.fingerprint = fp
        s.commit()
    if version is None:
        warnings.append("the slicer version could not be read, so the reuse fingerprint does not include it")
    return {"fingerprint": fp, "slicer_version": version, "reuse_slice_job_id": reuse, "warnings": warnings}


def _st_slice(ctx: JobContext) -> dict:
    prep, found, inp = ctx.results["prepare"], ctx.results["discover"], ctx.input
    if prep.get("reuse_slice_job_id"):
        ctx.log(f"reusing slice job {prep['reuse_slice_job_id']} (same input and settings fingerprint)")
        return {"slice_job_id": prep["reuse_slice_job_id"], "reused": True}
    ctx.check_cancel()
    sid = ctx.partial.get("slice_job_id")
    if sid is None:
        with ctx.session() as s:
            job = slicing.create_job(s, ctx.cfg, asset_id=found["asset_id"], slicer=found["slicer"],
                                     profile_ids=list(inp.get("profile_ids") or []), plate=inp.get("plate", 0),
                                     product_id=found.get("product_id"), printer_id=inp.get("printer_id"),
                                     filament_ids=list(inp.get("filament_ids") or []), actor=f"job:{ctx.job_id}")
            job.inputs_json = {**(job.inputs_json or {}), "fingerprint": prep["fingerprint"], "agent_job_id": ctx.job_id}
            s.commit()
            sid = job.id
        ctx.partial["slice_job_id"] = sid
        ctx.flush_partial()
        ctx.rt.slice_manager.submit(sid)
        ctx.log(f"started slice job {sid}")
        ctx.yield_for(1.0)
    with ctx.session() as s:
        j = s.get(SliceJob, sid)
        status, err = j.status, j.error_text
    if status in ("queued", "running"):
        ctx.yield_for()
    if status == "completed":
        return {"slice_job_id": sid, "reused": False}
    if status == "cancelled":
        raise JobCancelled("the slicer run was cancelled")
    if status == "interrupted":     # the process died mid-slice: transient, make a new attempt on retry
        ctx.partial.pop("slice_job_id", None)
        ctx.flush_partial()
        raise RetryableError(err or "the slicer run was interrupted")
    ctx.partial.pop("slice_job_id", None)       # a failed run is final; a retry of this job starts a new attempt
    ctx.flush_partial()
    raise InvalidOperationError(f"slicing failed: {err or 'unknown error'}")


def _st_validate(ctx: JobContext) -> dict:
    sid = ctx.results["slice"]["slice_job_id"]
    with ctx.session() as s:
        j = s.get(SliceJob, sid)
        if j is None or j.status != "completed":
            raise InvalidOperationError("the slice job did not complete")
        if not j.output_3mf or not Path(j.output_3mf).is_file():
            raise InvalidOperationError("the sliced output file is missing")
        if j.print_time_seconds is None or j.filament_grams is None:
            raise InvalidOperationError("the slicer reported no print time or filament use, so there is nothing to cost")
        st = s.scalar(select(PrintStatistics).where(PrintStatistics.slice_job_id == sid))
        if st is None:
            st = build_statistics(s, j, ctx.cfg.production, ctx.results["prepare"].get("slicer_version"))
            s.commit()
        if st is None:
            raise InvalidOperationError("the slicer output could not be turned into statistics (no plate data)")
        validation = st.validation_json or {}
        return {"statistics_id": st.id, "print_time_seconds": st.estimated_time_seconds,
                "filament_g": st.total_filament_weight_g, "warnings": list(validation.get("warnings", []))[:20]}


def _st_cost(ctx: JobContext) -> dict:
    """Calculating: add a cost record. Resumable: a record made before a crash is found again, not duplicated."""
    inp, stats_id = ctx.input, ctx.results["validate"]["statistics_id"]
    if ctx.partial.get("cost_id"):
        return {"cost_id": ctx.partial["cost_id"]}
    with ctx.session() as s:
        row = prod.calculate_for_statistics(s, ctx.cfg.production, stats_id, units=int(inp.get("units") or 1),
                                            printer_id=inp.get("printer_id"), labour_minutes=inp.get("labour_minutes"),
                                            actor=f"job:{ctx.job_id}")
        ctx.engine._save_partial_in(s, ctx.job_id, ctx.stage.name, {"cost_id": row.id})
        s.commit()
        return {"cost_id": row.id}


def _st_save(ctx: JobContext) -> dict:
    """Saving: optionally copy the sliced project into the product's library folder (an approved write root)."""
    if not ctx.input.get("export_project"):
        return {"exported": None}
    from app.services.agent.tools.base import ToolContext
    from app.services.agent.tools.files import export_slice_output
    sid = ctx.results["slice"]["slice_job_id"]
    with ctx.session() as s:
        job = s.get(AgentJob, ctx.job_id)
        tctx = ToolContext(cfg=ctx.cfg, rt=ctx.rt, session_id=job.session_id, job_id=ctx.job_id, actor_id=f"job:{ctx.job_id}")
        res = export_slice_output(tctx, s, sid)
        s.commit()
    return {"exported": res}


def _slice_result(ctx: JobContext) -> dict:
    stats_id, cost_id = ctx.results["validate"]["statistics_id"], ctx.results["cost"]["cost_id"]
    with ctx.session() as s:
        st = s.get(PrintStatistics, stats_id)
        cost = s.get(ProductionCost, cost_id)
        unit = None if cost is None or cost.total_cost is None else str((cost.total_cost / cost.units).quantize(Decimal("0.0001")))
        bits = [f"{(st.estimated_time_seconds or 0) / 3600:.2f} h", f"{st.total_filament_weight_g or 0:.1f} g"]
        if unit is not None:
            bits.append(f"{unit} {cost.currency} per unit" + ("" if cost.is_complete else " (PARTIAL)"))
        return {"summary": "Sliced: " + ", ".join(bits) + (" [reused an identical earlier slice]" if ctx.results["slice"].get("reused") else ""),
                "slice_job_id": ctx.results["slice"]["slice_job_id"], "reused": ctx.results["slice"].get("reused", False),
                "statistics_id": stats_id, "cost_id": cost_id, "product_id": st.product_id, "asset_id": st.asset_id,
                "print_time_seconds": st.estimated_time_seconds, "filament_g": st.total_filament_weight_g,
                "unit_cost": unit, "currency": None if cost is None else cost.currency,
                "cost_complete": None if cost is None else cost.is_complete,
                "warnings": ctx.results["validate"].get("warnings", []) + ctx.results["prepare"].get("warnings", []),
                "export": ctx.results["save"].get("exported"), "label": "slicer estimates, not measurements"}


SLICE_AND_COST = TaskType(
    name="slice_and_cost", input_model=SliceAndCostInput,
    summary="Slice one model, validate the statistics and calculate its production cost.",
    describe=lambda d: f"Slice {'product ' + str(d['product_id']) if d.get('product_id') and not d.get('asset_id') else 'asset ' + str(d.get('asset_id'))}",
    stages=[Stage("discover", "discovering", _st_discover), Stage("prepare", "preparing", _st_prepare),
            Stage("slice", "slicing", _st_slice), Stage("validate", "validating", _st_validate),
            Stage("cost", "calculating", _st_cost), Stage("save", "saving", _st_save)],
    build_result=_slice_result)


# ============================================================================= bulk_slice

class BulkSliceInput(BaseModel):
    query: str | None = Field(None, max_length=120)
    product_ids: list[int] = Field(default_factory=list, max_length=500)
    slicer: str | None = None
    profile_ids: list[int] = Field(default_factory=list, max_length=8)
    printer_id: int | None = Field(None, ge=1)
    filament_ids: list[int] = Field(default_factory=list, max_length=8)
    plate: int = Field(0, ge=0)
    units: int = Field(1, ge=1, le=10000)
    fresh: bool = False
    only_unprocessed: bool = False
    dry_run: bool = False

    @model_validator(mode="after")
    def _need_target(self) -> "BulkSliceInput":
        if not self.query and not self.product_ids:
            raise ValueError("give query or product_ids")
        return self


MAX_BULK = 500


def _bulk_plan(ctx: JobContext) -> dict:
    inp = ctx.input
    with ctx.session() as s:
        if inp.get("product_ids"):
            products = list(s.scalars(select(Product).where(Product.id.in_(inp["product_ids"])).order_by(Product.id)))
        else:
            like = f"%{inp['query'].lower()}%"
            products = list(s.scalars(select(Product).where(
                func.lower(Product.title).like(like) | func.lower(func.coalesce(Product.product_type, "")).like(like)
                | func.lower(cast(Product.tags_json, String)).like(like)).order_by(Product.id).limit(MAX_BULK + 1)))
        if len(products) > MAX_BULK:
            raise InvalidOperationError(f"more than {MAX_BULK} products match; narrow the query")
        processed = set(s.scalars(select(PrintStatistics.product_id).where(
            PrintStatistics.product_id.in_([p.id for p in products])))) if inp.get("only_unprocessed") else set()
        eligible: list[dict] = []
        skipped: list[dict] = []
        for p in products:
            if p.id in processed:
                skipped.append({"product_id": p.id, "title": p.title, "reason": "already has print statistics"})
                continue
            asset, why = sliceable_asset_for_product(s, p.id)
            if asset is None:
                skipped.append({"product_id": p.id, "title": p.title, "reason": why})
            else:
                eligible.append({"product_id": p.id, "title": p.title, "asset_id": asset.id, "filename": asset.filename})
    if not products:
        raise InvalidOperationError("no products matched")
    ctx.log(f"plan: {len(eligible)} to slice, {len(skipped)} skipped")
    return {"matched": len(products), "eligible": eligible, "skipped": skipped,
            "summary": f"{len(eligible)} of {len(products)} products can be sliced; {len(skipped)} skipped"}


def _bulk_approve(ctx: JobContext) -> dict:
    plan = ctx.results["plan"]
    n = len(plan["eligible"])
    if ctx.input.get("dry_run") or n == 0 or n <= ctx.cfg.agent.bulk_approval_threshold:
        return {"approval_needed": False}
    ctx.require_approval("bulk_slice", "bulk_slice_products",
                         f"Slice {n} products ({len(plan['skipped'])} skipped) with the settings in this job. This can take a long time.",
                         {"products": [e["title"] for e in plan["eligible"][:30]], "count": n,
                          "settings": {k: ctx.input.get(k) for k in ("slicer", "profile_ids", "printer_id", "filament_ids", "units", "fresh")}})
    return {"approval_needed": True, "approved": True}


def _bulk_start(ctx: JobContext) -> dict:
    plan = ctx.results["plan"]
    if ctx.input.get("dry_run"):
        return {"children": []}
    children: list[dict] = list(ctx.partial.get("children") or [])
    started = {c["product_id"] for c in children}
    with ctx.session() as s:
        session_id = s.get(AgentJob, ctx.job_id).session_id
    base = {k: ctx.input.get(k) for k in ("slicer", "profile_ids", "printer_id", "filament_ids", "plate", "units", "fresh")}
    for e in plan["eligible"]:
        if e["product_id"] in started:
            continue
        ctx.check_cancel()
        jid = ctx.engine.enqueue("slice_and_cost", {**base, "asset_id": e["asset_id"], "product_id": e["product_id"]},
                                 description=f"Slice {e['title'][:80]}", parent_job_id=ctx.job_id, session_id=session_id,
                                 origin="background_worker")
        children.append({"product_id": e["product_id"], "title": e["title"], "job_id": jid})
        ctx.partial["children"] = children
        ctx.flush_partial()
    return {"children": children}


def _bulk_wait(ctx: JobContext) -> dict:
    children = ctx.results["start"]["children"]
    if not children:
        return {"items": [], "completed": 0, "failed": 0, "cancelled": 0}
    ctx.check_cancel()
    items: list[dict] = []
    open_n = 0
    with ctx.session() as s:
        for c in children:
            j = s.get(AgentJob, c["job_id"])
            if j.status not in TERMINAL_STATES_JOB:
                open_n += 1
            items.append({**c, "status": j.status, "error": (j.error_json or {}).get("message"),
                          "summary": (j.result_json or {}).get("summary")})
    ctx.set_progress(1 - open_n / len(children))
    if open_n:
        ctx.yield_for(max(ctx.cfg.jobs.yield_poll_seconds, 2.0))
    return {"items": items, **{k: sum(1 for i in items if i["status"] == k) for k in ("completed", "failed", "cancelled")}}


def _bulk_result(ctx: JobContext) -> dict:
    plan, w = ctx.results["plan"], ctx.results["wait"]
    if ctx.input.get("dry_run"):
        return {"summary": "Dry run: " + plan["summary"], "dry_run": True, "eligible": plan["eligible"][:100],
                "skipped": plan["skipped"][:100]}
    return {"summary": f"Bulk slice finished: {w['completed']} completed, {w['failed']} failed, {w['cancelled']} cancelled "
                       f"of {len(w['items'])}; {len(plan['skipped'])} products skipped",
            "completed": w["completed"], "failed": w["failed"], "cancelled": w["cancelled"], "items": w["items"][:200],
            "skipped": plan["skipped"][:100]}


BULK_SLICE = TaskType(
    name="bulk_slice", input_model=BulkSliceInput, summary="Slice and cost many products as child jobs.",
    describe=lambda d: "Bulk slice " + (f"'{d['query']}'" if d.get("query") else f"{len(d.get('product_ids') or [])} products"),
    stages=[Stage("plan", "discovering", _bulk_plan), Stage("approve", "preparing", _bulk_approve),
            Stage("start", "slicing", _bulk_start), Stage("wait", "slicing", _bulk_wait)],
    build_result=_bulk_result)


# ============================================================================= recalculate_costs

class RecalcInput(BaseModel):
    product_ids: list[int] = Field(default_factory=list, max_length=500)


def _recalc_run(ctx: JobContext) -> dict:
    """Add a fresh cost record to every statistics record, using today's prices. History is never rewritten."""
    with ctx.session() as s:
        q = select(PrintStatistics.id).order_by(PrintStatistics.id)
        if ctx.input.get("product_ids"):
            q = q.where(PrintStatistics.product_id.in_(ctx.input["product_ids"]))
        ids = list(s.scalars(q))
    done = int(ctx.partial.get("done", 0))
    complete, partial_n = int(ctx.partial.get("complete", 0)), int(ctx.partial.get("partial", 0))
    failures: list[dict] = list(ctx.partial.get("failures", []))
    for i in range(done, len(ids)):
        ctx.check_cancel()
        with ctx.session() as s:
            prev = prod.latest_cost(s, ids[i])
            try:
                row = prod.calculate_for_statistics(s, ctx.cfg.production, ids[i], units=prev.units if prev else 1,
                                                    actor=f"job:{ctx.job_id}")
                if row.is_complete:
                    complete += 1
                else:
                    partial_n += 1
            except ForgeError as exc:
                s.rollback()
                failures.append({"statistics_id": ids[i], "error": str(exc)[:200]})
            else:
                s.commit()
        ctx.partial.update(done=i + 1, complete=complete, partial=partial_n, failures=failures[-50:])
        if (i + 1) % 25 == 0:
            ctx.flush_partial()
            ctx.set_progress((i + 1) / len(ids))
    return {"considered": len(ids), "complete": complete, "partial": partial_n, "failed": len(failures), "failures": failures[:50]}


RECALCULATE = TaskType(
    name="recalculate_costs", input_model=RecalcInput, summary="Recalculate costs for existing statistics with current prices.",
    describe=lambda d: "Recalculate costs" + (f" for {len(d['product_ids'])} products" if d.get("product_ids") else ""),
    stages=[Stage("recalculate", "calculating", _recalc_run)],
    build_result=lambda ctx: {"summary": f"Recalculated {ctx.results['recalculate']['considered']} records "
                                          f"({ctx.results['recalculate']['complete']} complete, {ctx.results['recalculate']['partial']} partial, "
                                          f"{ctx.results['recalculate']['failed']} failed). Older cost records are kept.",
                              **ctx.results["recalculate"]})


# ============================================================================= match_products

class MatchInput(BaseModel):
    product_ids: list[int] = Field(default_factory=list, max_length=5000)
    include_confirmed: bool = False


def _match_run(ctx: JobContext) -> dict:
    ctx.check_cancel()
    with ctx.session() as s:
        stats = matcher.suggest(s, ctx.cfg.matching, ctx.input.get("product_ids") or None, ctx.input.get("include_confirmed", False),
                          actor_type="background_worker", actor_id=f"job:{ctx.job_id}")
        s.commit()
    return {k: v for k, v in stats.items() if isinstance(v, (int, float, str))}


MATCH = TaskType(name="match_products", input_model=MatchInput, summary="Run the matching engine over products and refresh suggestions.",
                 describe=lambda d: "Match products to files", stages=[Stage("match", "matching", _match_run)],
                 build_result=lambda ctx: {"summary": "matching finished", **ctx.results["match"]})


# ============================================================================= scan_directory / shopify_sync

class ScanInput(BaseModel):
    roots: list[str] = Field(..., min_length=1, max_length=5)
    full_verify: bool = False


def _wait_for_run(ctx: JobContext, model: Any, run_id: int, label: str) -> dict:
    with ctx.session() as s:
        run = s.get(model, run_id)
        status, err, stats = run.status, run.error_text, run.stats_json
    if status in ("queued", "running"):
        ctx.yield_for()
    if status == "completed":
        return {"run_id": run_id, "stats": stats}
    if status == "cancelled":
        raise JobCancelled(f"{label} was cancelled")
    if status == "interrupted":
        raise RetryableError(err or f"{label} was interrupted")
    raise InvalidOperationError(f"{label} failed: {err or 'unknown error'}")


def _scan_start(ctx: JobContext) -> dict:
    run_id = ctx.partial.get("run_id")
    if run_id is None:
        ctx.check_cancel()
        roots = ctx.rt.validated_scan_roots(ctx.input["roots"])
        try:
            run_id = ctx.rt.scan_manager.start([Path(r) for r in roots], ctx.input.get("full_verify", False),
                                               actor_type="background_worker", actor_id=f"job:{ctx.job_id}")
        except ScanAlreadyRunningError:
            tries = int(ctx.partial.get("busy_tries", 0)) + 1
            if tries > 120:
                raise InvalidOperationError("another scan has been running for too long; try again later")
            ctx.partial["busy_tries"] = tries
            ctx.yield_for(5.0)
        ctx.partial["run_id"] = run_id
        ctx.flush_partial()
    return {"run_id": run_id}


def _scan_wait(ctx: JobContext) -> dict:
    ctx.check_cancel()
    return _wait_for_run(ctx, ScanRun, ctx.results["start"]["run_id"], "the scan")


def _cancel_scan(engine: JobEngine, job: AgentJob) -> None:
    rid = (((job.checkpoints_json or {}).get("start") or {}).get("partial") or {}).get("run_id") or \
          (((job.checkpoints_json or {}).get("start") or {}).get("result") or {}).get("run_id")
    if rid and engine.runtime is not None:
        engine.runtime.scan_manager.cancel(rid)


SCAN = TaskType(name="scan_directory", input_model=ScanInput, summary="Index files under configured directories.",
                describe=lambda d: "Scan " + ", ".join(d["roots"])[:120],
                stages=[Stage("start", "discovering", _scan_start), Stage("wait", "discovering", _scan_wait)],
                build_result=lambda ctx: {"summary": "scan finished", **ctx.results["wait"]}, on_cancel=_cancel_scan)


class SyncInput(BaseModel):
    full: bool = False


def _sync_start(ctx: JobContext) -> dict:
    run_id = ctx.partial.get("run_id")
    if run_id is None:
        ctx.check_cancel()
        try:
            run_id = ctx.rt.sync_manager.start(ctx.input.get("full", False), actor_type="background_worker")
        except ScanAlreadyRunningError:
            tries = int(ctx.partial.get("busy_tries", 0)) + 1
            if tries > 120:
                raise InvalidOperationError("another Shopify sync has been running for too long; try again later")
            ctx.partial["busy_tries"] = tries
            ctx.yield_for(5.0)
        ctx.partial["run_id"] = run_id
        ctx.flush_partial()
    return {"run_id": run_id}


def _sync_wait(ctx: JobContext) -> dict:
    ctx.check_cancel()
    return _wait_for_run(ctx, ShopifySyncRun, ctx.results["start"]["run_id"], "the Shopify sync")


def _cancel_sync(engine: JobEngine, job: AgentJob) -> None:
    rid = (((job.checkpoints_json or {}).get("start") or {}).get("partial") or {}).get("run_id") or \
          (((job.checkpoints_json or {}).get("start") or {}).get("result") or {}).get("run_id")
    if rid and engine.runtime is not None:
        engine.runtime.sync_manager.cancel(rid)


SHOPIFY_SYNC = TaskType(name="shopify_sync", input_model=SyncInput, summary="Copy the Shopify catalogue into the local database (read-only).",
                        describe=lambda d: "Shopify sync" + (" (full)" if d.get("full") else ""),
                        stages=[Stage("start", "syncing", _sync_start), Stage("wait", "syncing", _sync_wait)],
                        build_result=lambda ctx: {"summary": "Shopify sync finished", **ctx.results["wait"]}, on_cancel=_cancel_sync)


# ============================================================================= shopify_writeback


class WritebackInput(BaseModel):
    run_id: int = Field(..., ge=1)


def _writeback_apply(ctx: JobContext) -> dict:
    """Apply one approved write-back plan (spec 7.5). Every gate is checked again inside execute_run."""
    from app.services.shopify import writeback as wb
    from app.services.shopify.client import ShopifyError
    ctx.check_cancel()
    client = wb.open_client(ctx.rt.sync_manager, ctx.cfg, ctx.cancelled)
    try:
        with client:
            return wb.execute_run(ctx.rt.sf, ctx.cfg, client, ctx.input["run_id"], check=ctx.check_cancel,
                                  progress=ctx.set_progress, actor_type="background_worker", actor_id=f"job:{ctx.job_id}")
    except ShopifyError as exc:
        if exc.retryable:
            raise RetryableError(str(exc)) from exc      # network / throttling: retried with backoff, resumes where it stopped
        raise wb.WritebackError(str(exc)) from exc


SHOPIFY_WRITEBACK = TaskType(
    name="shopify_writeback", input_model=WritebackInput,
    summary="Write reviewed production data into the forge.* product metafields in Shopify (needs approval).",
    describe=lambda d: f"Shopify write-back (run {d['run_id']})",
    stages=[Stage("write", "syncing", _writeback_apply)],
    build_result=lambda ctx: {"summary": "Shopify write-back finished", **ctx.results["write"]})


def register_all(engine: JobEngine) -> None:
    from app.services.agent.loop import AGENT_RUN
    from app.services.vision.task import VISION_MATCH
    from app.services.autopilot import AUTOPILOT
    for t in (SLICE_AND_COST, BULK_SLICE, RECALCULATE, MATCH, SCAN, SHOPIFY_SYNC, SHOPIFY_WRITEBACK, VISION_MATCH, AGENT_RUN, AUTOPILOT):
        engine.register(t)
