"""Slice queue and the automatic choice of slicer (DECISIONS D58).

The queue is the slice manager's own queue (jobs wait in status `queued`, run `jobs.max_concurrent_slices` at a time, survive cancel and restart
recovery); this module adds what was missing: queueing many products in one call with shared settings, listing the queue, cancelling it, and choosing
the slicer from the file itself (a 3MF saved by Orca Slicer defaults to Orca, one saved by Bambu Studio to Bambu Studio).
"""
from __future__ import annotations

import re
import zipfile
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.core.exceptions import ForgeError, NotFoundError
from app.models.asset import Asset
from app.models.product import Product
from app.models.product_model import ProductModel
from app.models.slicing import SliceJob
from app.services.asset_indexer.formats import FormatRegistry
from app.services.asset_indexer.metadata import classify_application
from app.services.assisted import slicing as aslice
from app.services.environment import detect_slicers
from app.services.slicing.service import job_dict

_APP_RE = re.compile(rb'<metadata[^>]*name="Application"[^>]*>([^<]{1,120})<', re.I)
ORIGIN_TO_SLICER = {"orcaslicer": "orcaslicer", "bambu_studio": "bambu_studio"}


def peek_origin(path: str) -> dict[str, Any]:
    """Which application saved a 3MF, read from the first few kilobytes of its model file (cheap; no mesh is read)."""
    try:
        with zipfile.ZipFile(path) as zf:
            name = next((n for n in zf.namelist() if n.lower() == "3d/3dmodel.model"), None)
            if name is None:
                return classify_application(None)
            with zf.open(name) as f:
                head = f.read(16384)
        m = _APP_RE.search(head)
        return classify_application(m.group(1).decode("utf-8", "replace") if m else None)
    except (OSError, zipfile.BadZipFile, KeyError):
        return classify_application(None)


def asset_origin(asset: Asset) -> dict[str, Any]:
    """What the scanner stored, else a quick look at the file (only for loose .3mf files; entries inside archives are not opened here)."""
    meta = asset.metadata_json or {}
    if meta.get("origin_app") or meta.get("application"):
        return {"application": meta.get("application"), "origin_app": meta.get("origin_app"), "origin_version": meta.get("origin_version")}
    if (asset.extension or "").lower() == ".3mf" and asset.source_type == "file" and asset.physical_path and Path(asset.physical_path).is_file():
        return peek_origin(asset.physical_path)
    return classify_application(None)


def auto_choice(s: Session, cfg: AppConfig, product_id: int) -> dict[str, Any]:
    """What "Auto" would do for this product: first slicer, back-up, and why (the Assisted page shows it beside the Auto option)."""
    from app.services.slicing import engine as engine_mod
    m = s.scalar(select(ProductModel).where(ProductModel.product_id == product_id))
    a = s.get(Asset, m.asset_id) if m is not None and m.asset_id else None
    det = detect_slicers(cfg)
    installed = {k for k, v in det.items() if v["found"] and v["enabled"]}
    origin = asset_origin(a) if a is not None else {"origin_app": None}
    ch = engine_mod.choose(cfg, installed, requested=None, origin_app=origin.get("origin_app"), preferred=a.preferred_slicer if a is not None else None)
    return {"primary": ch["primary"], "fallback": ch["fallback"], "reason": ch["reason"], "rule_applies": ch["rule_applies"], "origin": origin}


def default_slicer(s: Session, cfg: AppConfig, product_id: int) -> dict[str, Any]:
    """The slicer to preselect for this product: the one that saved its model file if that slicer is installed, else the first installed one."""
    found = {k: v for k, v in detect_slicers(cfg).items() if v["found"]}
    if not found:
        return {"slicer": None, "origin": {"application": None, "origin_app": None, "origin_version": None}, "reason": "no slicer is installed or configured"}
    m = s.scalar(select(ProductModel).where(ProductModel.product_id == product_id))
    origin = {"application": None, "origin_app": None, "origin_version": None}
    if m is not None and m.asset_id:
        a = s.get(Asset, m.asset_id)
        if a is not None:
            origin = asset_origin(a)
    if m is not None and m.asset_id:
        a2 = s.get(Asset, m.asset_id)
        if a2 is not None and a2.preferred_slicer in found:
            return {"slicer": a2.preferred_slicer, "origin": origin, "reason": "you set this slicer for this file"}
    want = ORIGIN_TO_SLICER.get(origin["origin_app"] or "")
    if want and want in found:
        return {"slicer": want, "origin": origin, "reason": f"the file was saved by {origin['application'] or origin['origin_app']}"}
    for k in ("orcaslicer", "bambu_studio"):
        if k in found:
            why = (f"the file was saved by {origin['application']} but that slicer is not installed here; using {k}" if want
                   else "no slicer could be read from the file; using the first installed one")
            return {"slicer": k, "origin": origin, "reason": why}
    return {"slicer": None, "origin": origin, "reason": "no slicer is installed or configured"}


_FIELDS = ("slicer", "printer_id", "machine_profile_id", "process_profile_id", "reference_variant_id", "exclude_object_ids")


def enqueue(s: Session, cfg: AppConfig, registry: FormatRegistry, manager: Any, items: list[dict[str, Any]], defaults: dict[str, Any]) -> list[dict[str, Any]]:
    """Queue one slice per item. Each item may override the shared `defaults`; a missing slicer is chosen from the product's file. One bad item does
    not stop the others: its error is reported beside it."""
    out: list[dict[str, Any]] = []
    for it in items:
        pid = int(it["product_id"])
        res: dict[str, Any] = {"product_id": pid}
        try:
            prod = s.get(Product, pid)
            if prod is None:
                raise NotFoundError("product not found")
            res["title"] = prod.title
            args = {k: it.get(k, defaults.get(k)) for k in _FIELDS}
            args["exclude_object_ids"] = list(args["exclude_object_ids"] or [])
            if not args["slicer"]:
                args["slicer"] = "auto"                    # 0.49.0: chosen from the file, with a back-up slicer and the switch rule
            job = aslice.start_slice(s, cfg, registry, pid, **args)
            if args["slicer"] == "auto":
                res["slicer_reason"] = ((job.inputs_json or {}).get("engine_plan") or {}).get("reason")
            s.commit()
            manager.submit(job.id)
            res.update(job_id=job.id, status=job.status, slicer=job.slicer)
        except ForgeError as exc:
            s.rollback()
            res.update(error=str(exc))
        out.append(res)
    return out


def list_queue(s: Session, limit: int = 100) -> dict[str, Any]:
    rows = s.scalars(select(SliceJob).where(SliceJob.product_id.is_not(None)).order_by(SliceJob.id.desc()).limit(limit * 3)).all()
    assisted = [j for j in rows if ((j.inputs_json or {}).get("production") or {}).get("assisted")][:limit]
    titles = {p.id: p.title for p in s.scalars(select(Product).where(Product.id.in_({j.product_id for j in assisted}))).all()} if assisted else {}
    waiting = sorted(j.id for j in assisted if j.status == "queued")
    items = []
    for j in assisted:
        d = job_dict(j)
        items.append({"job_id": j.id, "product_id": j.product_id, "title": titles.get(j.product_id), "slicer": j.slicer, "status": j.status,
                      "position": (waiting.index(j.id) + 1) if j.status == "queued" else None, "error": j.error_text,
                      "created_at": d.get("created_at"), "started_at": d.get("started_at"), "finished_at": d.get("finished_at"),
                      "print_time_seconds": j.print_time_seconds, "filament_grams": j.filament_grams})
    counts: dict[str, int] = {}
    for it in items:
        counts[it["status"]] = counts.get(it["status"], 0) + 1
    return {"items": items, "counts": counts}
