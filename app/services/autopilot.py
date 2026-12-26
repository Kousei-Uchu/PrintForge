"""Autopilot (0.47.0): one click runs the whole pipeline in the background and tells you when it is done.

presets -> scan -> analyse -> shopify -> match -> models -> joints -> slice -> render -> report

It is ONE job in the existing job engine (Background tasks page): each step is a stage with a saved checkpoint, so a restart resumes at the step that
did not finish, and a step that waits (scan, slicer, Blender) parks the job instead of holding a thread. Every step reuses the code the pages already
use; nothing here measures, slices or matches by itself.

Decisions it makes FOR you (all reversible, all listed in the report, all switchable in config.yaml `autopilot:`):
- a match is confirmed when its score is at least `auto_confirm_score` AND it beats the runner-up by `auto_confirm_margin`;
- a product's model is "every object in the confirmed file, one each" (files with more than `max_objects_auto` objects are left for you);
- a joint candidate is confirmed when its confidence is at least `joint_confirm_confidence`.
Everything it is unsure about goes into the report's "needs you" list instead. One product failing never stops the others.
"""
from __future__ import annotations

import html
import json
import logging
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.exceptions import ForgeError, InvalidOperationError, ScanAlreadyRunningError
from app.models.asset import Asset
from app.models.matching import ProductAsset
from app.models.product import Product, ShopifySyncRun
from app.models.product_model import ProductModel
from app.models.production import Printer
from app.models.scan import ScanRun
from app.models.slicing import SliceJob
from app.services.shopify.client import ShopifyError
from app.services.jobs.engine import AwaitApproval, JobCancelled, JobContext, RetryableError, Stage, TaskType, Yield

log = logging.getLogger("forge.autopilot")

STEPS = ("presets", "scan", "analyse", "shopify", "match", "models", "joints", "slice", "render")
MODEL_EXTS = {"3mf", "stl", "obj"}
CAP = 300                                   # entries kept per list in the saved result


class AutopilotInput(BaseModel):
    steps: list[Literal["presets", "scan", "analyse", "shopify", "match", "models", "joints", "slice", "render"]] | None = Field(
        None, description="which steps to run; omitted = the steps listed in config.yaml `autopilot.steps`")
    product_ids: list[int] = Field(default_factory=list, max_length=5000, description="only these products (omitted = every product)")
    notify: bool = True


# ----------------------------------------------------------------------------------------------------------------------- helpers

def _ap(ctx: JobContext) -> Any:
    return ctx.cfg.autopilot


def _on(ctx: JobContext, step: str) -> bool:
    steps = ctx.input.get("steps") or _ap(ctx).steps
    return step in steps


def _off(step: str) -> dict[str, Any]:
    return {"skipped": True, "why": f"the {step} step was switched off"}


def _state(ctx: JobContext) -> Any:
    st = getattr(ctx.rt, "app_state", None)
    if st is None:
        raise InvalidOperationError("autopilot needs the running Forge application (no app state on the runtime)")
    return st


def _products(ctx: JobContext, s: Any) -> list[Product]:
    q = select(Product).where(Product.remote_state == "present").order_by(Product.id)
    want = ctx.input.get("product_ids") or []
    if want:
        q = q.where(Product.id.in_(want))
    rows = list(s.scalars(q))
    cap = _ap(ctx).max_products
    return rows[:cap] if cap else rows


def _ledger() -> dict[str, Any]:
    return {"done": [], "problems": [], "needs_you": [], "counts": {}}


def _add(led: dict[str, Any], key: str, text: str) -> None:
    if len(led[key]) < CAP:
        led[key].append(text)


def _wait_run(ctx: JobContext, start, model: Any, label: str) -> dict[str, Any]:
    """Start a long background run once (remembered in the checkpoint), then park until it ends."""
    run_id = ctx.partial.get("run_id")
    if run_id is None:
        ctx.check_cancel()
        try:
            run_id = start()
        except ScanAlreadyRunningError:
            tries = int(ctx.partial.get("busy_tries", 0)) + 1
            if tries > 240:
                raise InvalidOperationError(f"another {label} has been running for too long")
            ctx.partial["busy_tries"] = tries
            ctx.yield_for(5.0)
        ctx.partial["run_id"] = run_id
        ctx.flush_partial()
    ctx.check_cancel()
    with ctx.session() as s:
        run = s.get(model, run_id)
        status, err, stats = run.status, run.error_text, run.stats_json
    if status in ("queued", "running"):
        ctx.yield_for(5.0)
    if status != "completed":
        raise InvalidOperationError(f"{label} ended as {status}: {err or 'no detail'}")
    return {"run_id": run_id, "stats": stats}


# ----------------------------------------------------------------------------------------------------------------------- stages

def _st_presets(ctx: JobContext) -> dict[str, Any]:
    if not _on(ctx, "presets"):
        return _off("presets")
    from app.services.slicing import discover as disc
    from app.models.slicing import SLICERS
    led = _ledger()
    for sl in SLICERS:
        ctx.check_cancel()
        try:
            found = disc.scan(sl, ctx.cfg)["items"]
            if not found:
                continue
            with ctx.session() as s:
                r = disc.import_presets(s, ctx.cfg, sl, None, create_printers=True, actor="autopilot")
                s.commit()
            _add(led, "done", f"{sl}: {len(r['added'])} new preset(s), {len(r['refreshed'])} refreshed, {len(r['printers_created'])} printer(s) made")
            for x in r.get("skipped", [])[:20]:
                _add(led, "problems", f"{sl} {x.get('kind')} '{x.get('name')}' could not be used: {x.get('reason')}")
        except Exception as exc:  # noqa: BLE001 - one slicer's folder must not stop the run
            _add(led, "problems", f"reading {sl} presets failed: {exc}")
    if not led["done"]:
        _add(led, "needs_you", "no slicer presets were found; save a printer and a process preset in OrcaSlicer or Bambu Studio once")
    return led


def _st_scan(ctx: JobContext) -> dict[str, Any]:
    if not _on(ctx, "scan"):
        return _off("scan")
    roots = list(ctx.cfg.filesystem.scan_roots or [])
    if not roots:
        led = _ledger()
        _add(led, "needs_you", "no scan folders are set: add filesystem.scan_roots to config.yaml so the autopilot knows where your models are")
        return {**led, "skipped": True, "why": "no scan roots configured"}
    valid = ctx.rt.validated_scan_roots(roots)
    out = _wait_run(ctx, lambda: ctx.rt.scan_manager.start([Path(r) for r in valid], False, actor_type="background_worker",
                                                          actor_id=f"job:{ctx.job_id}"), ScanRun, "the scan")
    return {**_ledger(), "done": [f"scanned {', '.join(valid)}"], "stats": out["stats"]}


def _st_analyse(ctx: JobContext) -> dict[str, Any]:
    if not _on(ctx, "analyse"):
        return _off("analyse")
    an = _state(ctx).library_analyser
    if not ctx.partial.get("started"):
        ctx.check_cancel()
        an.start(("classify", "group"), False)
        ctx.partial["started"] = True
        ctx.flush_partial()
    st = an.status()
    if st.get("state") == "running":
        ctx.yield_for(5.0)
    led = _ledger()
    if st.get("state") == "failed":
        _add(led, "problems", f"library analysis failed: {st.get('error')}")
    else:
        _add(led, "done", "library analysed (roles, project groups, newest copies)")
    return {**led, "stats": st.get("result")}


def _st_shopify(ctx: JobContext) -> dict[str, Any]:
    if not _on(ctx, "shopify"):
        return _off("shopify")
    led = _ledger()
    try:
        out = _wait_run(ctx, lambda: ctx.rt.sync_manager.start(False, actor_type="background_worker"), ShopifySyncRun, "the Shopify sync")
    except (ScanAlreadyRunningError, Yield):
        raise
    except (ForgeError, ShopifyError) as exc:  # not configured (no shop / token) or the sync failed: the catalogue stays as it is
        _add(led, "needs_you", f"Shopify was not synced: {exc}")
        return {**led, "skipped": True, "why": str(exc)}
    _add(led, "done", "Shopify catalogue synced (read only)")
    return {**led, "stats": out["stats"]}


def _st_match(ctx: JobContext) -> dict[str, Any]:
    if not _on(ctx, "match"):
        return _off("match")
    from app.services.matching import confirmation, matcher
    ap, led = _ap(ctx), _ledger()
    with ctx.session() as s:
        ids = [p.id for p in _products(ctx, s)]
        stats = matcher.suggest(s, ctx.cfg.matching, ids or None, False, actor_type="background_worker", actor_id=f"job:{ctx.job_id}")
        s.commit()
    review = ctx.cfg.matching.review_threshold
    confirmed = unmatched = 0
    for pid in ids:
        ctx.check_cancel()
        with ctx.session() as s:
            have = s.scalar(select(ProductAsset.id).where(ProductAsset.product_id == pid, ProductAsset.status == "confirmed"))
            if have is not None:
                continue
            links = sorted(s.scalars(select(ProductAsset).where(ProductAsset.product_id == pid, ProductAsset.status == "suggested")),
                           key=lambda l: -(l.match_score or 0))
            if not links:
                unmatched += 1
                continue
            top, nxt = links[0], (links[1].match_score or 0) if len(links) > 1 else None
            title = s.get(Product, pid).title
            name = s.get(Asset, top.asset_id).filename
            score = top.match_score or 0
            if score >= ap.auto_confirm_score and (nxt is None or score - nxt >= ap.auto_confirm_margin):
                confirmation.confirm(s, top.id, actor="autopilot")
                confirmed += 1
                _add(led, "done", f"matched '{title}' to {name} (score {score:.0f})")
            elif score >= review:
                _add(led, "needs_you", f"check the match for '{title}': best file is {name} (score {score:.0f}), not sure enough to confirm by itself")
            else:
                unmatched += 1
    if unmatched:
        _add(led, "needs_you", f"{unmatched} product(s) have no file that matches well enough (best score under {review:g}); see the Matching page or lower autopilot.auto_confirm_score")
    led["counts"] = {"auto_confirmed": confirmed, "products": len(ids), "unmatched": unmatched}
    led["stats"] = {k: v for k, v in stats.items() if isinstance(v, (int, float, str))}
    return led


def _st_models(ctx: JobContext) -> dict[str, Any]:
    if not _on(ctx, "models"):
        return _off("models")
    from app.services.assisted import service as svc
    ap, led, made = _ap(ctx), _ledger(), 0
    with ctx.session() as s:
        todo = [p.id for p in _products(ctx, s) if svc._model(s, p.id) is None]
    for pid in todo:
        ctx.check_cancel()
        try:
            with ctx.session() as s:
                title = s.get(Product, pid).title
                cand = [c for c in svc.suggestions(s, pid, 10) if c["status"] == "confirmed" and str(c.get("extension") or "").lstrip(".").lower() in MODEL_EXTS]
                if not cand:
                    continue
                aid = cand[0]["asset_id"]
                sc = svc.scene(s, ctx.cfg, ctx.rt.registry, aid)
                ids = [o["object_id"] for o in sc["objects"]]
                if not ids:
                    _add(led, "problems", f"'{title}': {cand[0].get('filename')} has no printable objects")
                    continue
                if len(ids) > ap.max_objects_auto:
                    _add(led, "needs_you", f"'{title}': {cand[0].get('filename')} holds {len(ids)} objects, so choose which ones belong to the product")
                    continue
                svc.save_model(s, ctx.cfg, ctx.rt.registry, pid, aid, [{"object_id": i, "quantity": 1} for i in ids], None)
                s.commit()
                made += 1
                _add(led, "done", f"'{title}': model saved from {cand[0].get('filename')} ({len(ids)} object(s))")
        except ForgeError as exc:
            _add(led, "problems", f"model for product {pid}: {exc}")
    led["counts"] = {"models_saved": made}
    return led


def _products_with_model(ctx: JobContext) -> list[tuple[int, str]]:
    with ctx.session() as s:
        have = {m.product_id for m in s.scalars(select(ProductModel))}
        return [(p.id, p.title) for p in _products(ctx, s) if p.id in have]


def _st_joints(ctx: JobContext) -> dict[str, Any]:
    if not _on(ctx, "joints"):
        return _off("joints")
    from app.services.assisted import joint_service as js
    ap, led, found, confirmed = _ap(ctx), _ledger(), 0, 0
    for pid, title in _products_with_model(ctx):
        ctx.check_cancel()
        try:
            with ctx.session() as s:
                if not js.list_joints(s, pid, overlay=False)["joints"]:
                    js.detect(s, ctx.cfg, ctx.rt.registry, pid)
                    s.commit()
                rows = js.list_joints(s, pid, overlay=False)["joints"]
                found += len(rows)
                undecided = 0
                for j in rows:
                    if j["status"] != "candidate" or j["stale"]:
                        continue
                    if (j["confidence"] or 0) >= ap.joint_confirm_confidence:
                        js.decide(s, j["id"], status="confirmed")
                        confirmed += 1
                    else:
                        undecided += 1
                s.commit()
                if undecided:
                    _add(led, "needs_you", f"'{title}': {undecided} joint candidate(s) below confidence {ap.joint_confirm_confidence:g} to review")
        except ForgeError as exc:
            _add(led, "problems", f"joints for '{title}': {exc}")
    _add(led, "done", f"{confirmed} joint(s) confirmed of {found} found")
    led["counts"] = {"joints_found": found, "joints_confirmed": confirmed}
    return led


def _st_slice_start(ctx: JobContext) -> dict[str, Any]:
    if not _on(ctx, "slice"):
        return _off("slice")
    from app.services.assisted import queue as queue_svc
    from app.services.assisted import slicing as aslice
    led, jobs = _ledger(), {}
    with ctx.session() as s:
        printers = list(s.scalars(select(Printer)))
        pid_printer = printers[0].id if len(printers) == 1 else None
    for pid, title in _products_with_model(ctx):
        ctx.check_cancel()
        with ctx.session() as s:
            res = aslice.results(s, pid)["items"]
            if any(r["status"] == "completed" and r["current"] for r in res):
                continue                                   # already sliced with the current file and objects
            live = [r for r in res if r["status"] in ("queued", "running")]
            if live:
                jobs[str(live[0]["id"])] = title                # already on its way (a resumed run): wait for it too
                continue
            out = queue_svc.enqueue(s, ctx.cfg, ctx.rt.registry, ctx.rt.slice_manager, [{"product_id": pid}],
                                    {"slicer": None, "printer_id": pid_printer, "machine_profile_id": None, "process_profile_id": None,
                                     "reference_variant_id": None, "exclude_object_ids": None})[0]
        if "job_id" in out:
            jobs[str(out["job_id"])] = title
        else:
            _add(led, "problems", f"slice for '{title}' did not start: {out.get('error')}")
    led["jobs"] = jobs
    led["counts"] = {"queued": len(jobs)}
    return led


def _st_slice_wait(ctx: JobContext) -> dict[str, Any]:
    if not _on(ctx, "slice"):
        return _off("slice")
    jobs = (ctx.results.get("slice_start") or {}).get("jobs") or {}
    led = _ledger()
    if not jobs:
        _add(led, "done", "nothing needed slicing")
        return led
    ctx.check_cancel()
    with ctx.session() as s:
        rows = list(s.scalars(select(SliceJob).where(SliceJob.id.in_([int(i) for i in jobs]))))
        waiting = [r for r in rows if r.status in ("queued", "running")]
        snap = [(r.id, r.status, r.error_text, r.print_time_seconds, r.filament_grams) for r in rows]
    if waiting:
        ctx.log(f"slicing: {len(snap) - len(waiting)} of {len(snap)} finished")
        ctx.yield_for(10.0)
    ok = 0
    for jid, status, err, secs, grams in snap:
        title = jobs[str(jid)]
        if status == "completed":
            ok += 1
            _add(led, "done", f"sliced '{title}': {secs / 3600:.1f} h, {grams:.0f} g" if secs and grams else f"sliced '{title}'")
        else:
            _add(led, "problems", f"slice of '{title}' {status}: {err or 'no detail'}")
    led["counts"] = {"sliced": ok, "failed": len(snap) - ok}
    return led


def _st_render(ctx: JobContext) -> dict[str, Any]:
    if not _on(ctx, "render"):
        return _off("render")
    from app.services.render import builder as sb
    from app.services.render import renders as rsvc
    led = _ledger()
    try:
        sb.blender_exe(ctx.cfg)
    except InvalidOperationError as exc:
        _add(led, "needs_you", f"no renders were made: {exc}")
        return {**led, "skipped": True, "why": "Blender not found"}
    builder = _state(ctx).scene_builder
    todo = ctx.partial.get("todo")
    if todo is None:
        with ctx.session() as s:
            todo = [[pid, t] for pid, t in _products_with_model(ctx) if not [r for r in rsvc.overview(s, ctx.cfg, pid)["renders"] if r["present"]]]
        ctx.partial.update(todo=todo, i=0, phase="build", started=False, ok=0)
        ctx.flush_partial()
    while ctx.partial["i"] < len(todo):
        ctx.check_cancel()
        pid, title = todo[ctx.partial["i"]]
        st = builder.status()
        busy = st.get("state") == "running"
        if ctx.partial["started"] and not busy and st.get("product_id") == pid:
            if st.get("state") == "failed":
                _add(led, "problems", f"render '{title}' ({ctx.partial['phase']}): {st.get('error')}")
                ctx.partial.update(i=ctx.partial["i"] + 1, phase="build", started=False)
                continue
            if ctx.partial["phase"] == "build":
                ctx.partial.update(phase="render", started=False)
            else:
                ctx.partial.update(i=ctx.partial["i"] + 1, phase="build", started=False, ok=ctx.partial["ok"] + 1)
                _add(led, "done", f"rendered '{title}'")
            continue
        if busy:
            ctx.flush_partial()
            ctx.yield_for(10.0)
        if ctx.partial["started"] and st.get("product_id") != pid:
            ctx.partial["started"] = False                      # Forge restarted while Blender was working on it: do this step again
        if not ctx.partial["started"]:
            if ctx.partial["phase"] == "build":
                with ctx.session() as s:
                    fresh = sb.status_of(s, ctx.cfg, pid)
                if fresh.get("exists") and not fresh.get("out_of_date") and fresh.get("file_present"):
                    ctx.partial.update(phase="render")
                    continue
                ok = builder.start(pid, None, False)
            else:
                ok = builder.start_render(pid, {"variant_ids": [], "camera_id": None, "pose": None, "width": None, "height": None,
                                                "samples": None, "background": "white", "printed_look": False, "printed_look_strength": None})
            if not ok:
                ctx.flush_partial()
                ctx.yield_for(10.0)
            ctx.partial["started"] = True
            ctx.flush_partial()
            ctx.yield_for(5.0)
    led["counts"] = {"rendered": ctx.partial["ok"], "of": len(todo)}
    if not todo:
        _add(led, "done", "every product with a model already has renders")
    return led


# ----------------------------------------------------------------------------------------------------------------------- report + notify

def _report(ctx: JobContext) -> dict[str, Any]:
    names = [s.name for s in AUTOPILOT.stages if s.name != "report"]
    res = {n: ctx.results.get(n) or {} for n in names}
    done = [x for n in names for x in res[n].get("done", [])]
    problems = [f"[{n}] {x}" for n in names for x in res[n].get("problems", [])]
    needs = [f"[{n}] {x}" for n in names for x in res[n].get("needs_you", [])]
    c: dict[str, Any] = {}
    for n in names:
        c.update(res[n].get("counts") or {})
    headline = (f"Forge autopilot finished: {c.get('auto_confirmed', 0)} match(es) confirmed, {c.get('models_saved', 0)} model(s) saved, "
                f"{c.get('joints_confirmed', 0)} joint(s) confirmed, {c.get('sliced', 0)} sliced"
                + (f" ({c.get('failed')} failed)" if c.get("failed") else "") + f", {c.get('rendered', 0)} rendered. "
                f"{len(needs)} thing(s) need you, {len(problems)} problem(s).")
    out_dir = ctx.cfg.data_dir / "autopilot"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"autopilot-job-{ctx.job_id}.html"
    sec = lambda t, xs: f"<h2>{html.escape(t)} ({len(xs)})</h2><ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in xs[:1000]) + "</ul>" if xs else ""
    skipped = [f"{n}: {r.get('why')}" for n, r in res.items() if r.get("skipped")]
    path.write_text(f"<!doctype html><meta charset=utf-8><title>Forge autopilot report</title><style>body{{font:15px system-ui;max-width:900px;margin:2em auto;padding:0 1em}}"
                    f"h2{{margin-top:1.6em}}li{{margin:.25em 0}}</style><h1>Forge autopilot</h1><p>{html.escape(headline)}</p><p>{datetime.now():%Y-%m-%d %H:%M}</p>"
                    + sec("Needs you", needs) + sec("Problems", problems) + sec("Skipped steps", skipped) + sec("Done", done), encoding="utf-8")
    note = _notify(ctx, headline, path) if ctx.input.get("notify", True) else {"skipped": True}
    return {"headline": headline, "counts": c, "needs_you": needs[:CAP], "problems": problems[:CAP], "report_file": str(path), "notified": note}


def _notify(ctx: JobContext, text: str, report: Path) -> dict[str, Any]:
    ap, out = _ap(ctx), {}
    if ap.toast and sys.platform == "win32":
        try:
            msg = text.replace("'", "''")[:250]
            ps = ("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null;"
                  "$t=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
                  f"$t.GetElementsByTagName('text').Item(0).AppendChild($t.CreateTextNode('Forge autopilot')) | Out-Null;"
                  f"$t.GetElementsByTagName('text').Item(1).AppendChild($t.CreateTextNode('{msg}')) | Out-Null;"
                  "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Forge').Show([Windows.UI.Notifications.ToastNotification]::new($t))")
            subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True, timeout=20, check=False)
            out["toast"] = "sent"
        except (OSError, subprocess.SubprocessError) as exc:
            out["toast"] = f"failed: {exc}"
    if ap.webhook_url:
        try:
            import httpx
            body = f"{text}\nReport: {report}"
            if ap.webhook_kind == "ntfy":
                r = httpx.post(ap.webhook_url, content=body.encode("utf-8"), headers={"Title": "Forge autopilot"}, timeout=15)
            elif ap.webhook_kind == "discord":
                r = httpx.post(ap.webhook_url, json={"content": body[:1900]}, timeout=15)
            elif ap.webhook_kind == "slack":
                r = httpx.post(ap.webhook_url, json={"text": body}, timeout=15)
            else:
                r = httpx.post(ap.webhook_url, json={"title": "Forge autopilot", "message": text, "report": str(report)}, timeout=15)
            out["webhook"] = f"HTTP {r.status_code}"
        except Exception as exc:  # noqa: BLE001 - a dead phone-notification service must not fail a finished run
            out["webhook"] = f"failed: {exc}"
    return out or {"skipped": True, "why": "no notification method is switched on"}


def _safe(name: str, fn):
    """A step that blows up becomes a line in the report; the run carries on with the next step. Waiting, cancelling and retry signals pass through."""
    def run(ctx: JobContext) -> dict[str, Any]:
        try:
            return fn(ctx)
        except (Yield, JobCancelled, AwaitApproval, RetryableError):
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("autopilot step %s failed", name)
            led = _ledger()
            _add(led, "problems", f"this step stopped early: {type(exc).__name__}: {exc}")
            return {**led, "failed": True}
    return run


def _stage(name: str, state: str, fn) -> Stage:
    return Stage(name, state, _safe(name, fn))


AUTOPILOT = TaskType(
    name="autopilot", input_model=AutopilotInput,
    summary="Run the whole pipeline: slicer presets, scan, analyse, Shopify, match, models, joints, slice, render, then a report and a notification.",
    describe=lambda d: "Autopilot" + (f" ({len(d['product_ids'])} product(s))" if d.get("product_ids") else " (all products)"),
    stages=[_stage("presets", "syncing", _st_presets), _stage("scan", "discovering", _st_scan), _stage("analyse", "discovering", _st_analyse),
            _stage("shopify", "syncing", _st_shopify), _stage("match", "matching", _st_match), _stage("models", "preparing", _st_models),
            _stage("joints", "preparing", _st_joints), _stage("slice_start", "slicing", _st_slice_start),
            _stage("slice_wait", "slicing", _st_slice_wait), _stage("render", "calculating", _st_render), Stage("report", "saving", _report)],
    build_result=lambda ctx: {"summary": ctx.results["report"]["headline"], **ctx.results["report"]},
)
