"""Plate analysis: read the project, compare it with the user's confirmed product links, store the result, accept the user's
confirmation, and turn a confirmed plate into per-product cost records (units = complete sets, material split by share)."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.core.database import utcnow
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.asset import Asset
from app.models.audit_log import record_audit
from app.models.matching import ProductAsset
from app.models.plates import PlateAnalysis
from app.models.product import Product
from app.models.production import PrintStatistics, ProductionCost
from app.models.slicing import SliceJob
from app.services.asset_indexer.formats import FormatRegistry
from app.services.plates import analysis as an
from app.services.plates import project as pj
from app.services.production import service as prod
from app.services.vision.images import open_asset

MESH_EXT = {"stl", "obj", "ply", "off", "amf", "3ds"}


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _shape_of(a: Asset, assume: str | None) -> pj.PlateObject | None:
    if a.extension.lower().lstrip(".") in MESH_EXT:
        return pj.read_mesh_asset(a.filename, a.metadata_json, assume).objects[1]
    return None


def build_catalog(s: Session, cfg: AppConfig) -> list[an.Component]:
    """What the user has confirmed each product is made of. Rejected and merely suggested links are never used."""
    rows = s.execute(select(ProductAsset, Asset, Product).join(Asset, Asset.id == ProductAsset.asset_id)
                     .join(Product, Product.id == ProductAsset.product_id)
                     .where(ProductAsset.status == "confirmed", Product.remote_state == "present"))
    return [an.Component(pr.id, pr.title, a.id, a.filename, link.relationship_type, link.quantity or 1,
                         _shape_of(a, cfg.matching.assume_mesh_units)) for link, a, pr in rows]


def load_project(s: Session, cfg: AppConfig, registry: FormatRegistry, kind: str, source_id: int) -> tuple[pj.Project, int | None, int | None, str | None, int | None]:
    """(project, asset_id, slice_job_id, sha256 of the analysed file, product the job was run for)."""
    if kind == "slice_job":
        job = s.get(SliceJob, source_id)
        if job is None:
            raise NotFoundError("slice job not found")
        asset = s.get(Asset, job.asset_id)
        if job.output_3mf and Path(job.output_3mf).is_file():
            with open(job.output_3mf, "rb") as f:
                return pj.read_3mf(f), job.asset_id, job.id, _sha256_file(job.output_3mf), job.product_id
        if asset is None:
            raise NotFoundError("the slice job's source file is not in the library")
        proj, sha = _project_from_asset(cfg, registry, asset)
        return proj, asset.id, job.id, sha, job.product_id
    asset = s.get(Asset, source_id)
    if asset is None:
        raise NotFoundError("asset not found")
    proj, sha = _project_from_asset(cfg, registry, asset)
    return proj, asset.id, None, sha, None


def _project_from_asset(cfg: AppConfig, registry: FormatRegistry, a: Asset) -> tuple[pj.Project, str | None]:
    ext = a.extension.lower().lstrip(".")
    if ext == "3mf":
        stream = None
        try:
            stream, _ = open_asset(cfg, registry, a)
            return pj.read_3mf(stream), a.sha256
        except OSError as exc:
            raise InvalidOperationError(f"cannot read {a.filename}: {exc}") from exc
        finally:
            if stream is not None:
                stream.close()
    if ext in MESH_EXT:
        return pj.read_mesh_asset(a.filename, a.metadata_json, cfg.matching.assume_mesh_units), a.sha256
    raise InvalidOperationError(f".{ext} files cannot be analysed for plate contents (3MF project or mesh files only)")


def project_for_asset(cfg: AppConfig, registry: FormatRegistry, a: Asset) -> tuple[pj.Project, str | None]:
    """Public wrapper: read a 3MF or mesh asset into a Project (objects, instances, plates)."""
    return _project_from_asset(cfg, registry, a)


def analyse_source(s: Session, cfg: AppConfig, registry: FormatRegistry, kind: str, source_id: int, *, force: bool = False,
                   actor: str = "local", actor_type: str = "user") -> PlateAnalysis:
    if kind not in ("slice_job", "asset"):
        raise InvalidOperationError("source_kind must be slice_job or asset")
    row = s.scalar(select(PlateAnalysis).where(PlateAnalysis.source_kind == kind, PlateAnalysis.source_id == source_id))
    try:
        project, asset_id, job_id, sha, job_product = load_project(s, cfg, registry, kind, source_id)
    except pj.ProjectError as exc:
        raise InvalidOperationError(str(exc)) from exc
    if row is not None and row.status == "confirmed" and row.file_sha256 == sha and not force:
        return row                                       # a confirmed analysis of an unchanged file is not redone
    overrides = dict(row.overrides_json or {}) if row is not None else {}
    result = an.analyse(project, build_catalog(s, cfg), job_product_id=job_product,
                        overrides={**overrides, "confirmed": bool(row and row.status == "confirmed" and row.file_sha256 == sha)})
    status = "auto"
    if row is not None and row.status in ("confirmed", "stale") and overrides:
        status = "confirmed" if row.file_sha256 == sha else "stale"
    if row is None:
        row = PlateAnalysis(source_kind=kind, source_id=source_id, asset_id=asset_id, slice_job_id=job_id, file_sha256=sha, status=status,
                            analysis_json=result)
        s.add(row)
    else:
        row.asset_id, row.slice_job_id, row.file_sha256, row.status, row.analysis_json = asset_id, job_id, sha, status, result
    s.flush()
    record_audit(s, actor_type=actor_type, actor_id=actor, action="plates.analyse", resource_type="plate_analysis", resource_id=row.id,
                 operation={"source_kind": kind, "source_id": source_id},
                 result={"status": row.status, "needs_review": result["needs_review"],
                         "products": {p["product_id"]: p.get("sets") for p in result["products"]}})
    return row


def confirm(s: Session, cfg: AppConfig, registry: FormatRegistry, analysis_id: int, groups: dict[str, dict[str, Any]],
            sets: dict[str, int] | None = None, note: str | None = None, actor: str = "local") -> PlateAnalysis:
    """Record the user's decisions: which product (and which of its files) each group of objects is, and optionally the exact
    number of sets. Only a person can do this; it is not an agent tool."""
    row = s.get(PlateAnalysis, analysis_id)
    if row is None:
        raise NotFoundError("plate analysis not found")
    for key, d in groups.items():
        if key not in {g["key"] for g in row.analysis_json["groups"]}:
            raise InvalidOperationError(f"unknown object group {key!r}")
        pid, aid = d.get("product_id"), d.get("asset_id")
        if pid is not None and s.get(Product, pid) is None:
            raise NotFoundError(f"product {pid} not found")
        if aid is not None and s.get(Asset, aid) is None:
            raise NotFoundError(f"asset {aid} not found")
    for pid, n in (sets or {}).items():
        if not str(pid).isdigit() or int(n) < 0 or int(n) > 100000:
            raise InvalidOperationError("sets must map a product id to a whole number of sets (0 or more)")
    merged = {"groups": {**((row.overrides_json or {}).get("groups") or {}), **groups},
              "sets": {**((row.overrides_json or {}).get("sets") or {}), **{str(k): int(v) for k, v in (sets or {}).items()}}}
    project, asset_id, job_id, sha, job_product = load_project(s, cfg, registry, row.source_kind, row.source_id)
    row.analysis_json = an.analyse(project, build_catalog(s, cfg), job_product_id=job_product, overrides={**merged, "confirmed": True})
    row.overrides_json, row.status, row.file_sha256, row.note = merged, "confirmed", sha, note
    row.confirmed_by, row.confirmed_at = actor, utcnow()
    record_audit(s, actor_type="user", actor_id=actor, action="plates.confirm", resource_type="plate_analysis", resource_id=row.id,
                 operation={"groups": groups, "sets": sets or {}})
    return row


def set_component_quantity(s: Session, link_id: int, quantity: int, actor: str = "local") -> ProductAsset:
    link = s.get(ProductAsset, link_id)
    if link is None:
        raise NotFoundError("link not found")
    if not 1 <= quantity <= 1000:
        raise InvalidOperationError("quantity must be between 1 and 1000")
    old, link.quantity = link.quantity, quantity
    record_audit(s, actor_type="user", actor_id=actor, action="matching.set_quantity", resource_type="product_asset", resource_id=link.id,
                 operation={"from": old, "to": quantity})
    return link


def calculate_plate_costs(s: Session, cfg: AppConfig, analysis_id: int, *, printer_id: int | None = None,
                          labour_minutes: float | None = None, accept_unconfirmed: bool = False, actor: str = "local") -> list[dict[str, Any]]:
    """One cost record per product on the plate: units = complete sets, material and time split by volume share when several
    products share the plate. Refuses an unconfirmed plate that needs review unless the caller explicitly accepts it."""
    row = s.get(PlateAnalysis, analysis_id)
    if row is None:
        raise NotFoundError("plate analysis not found")
    a = row.analysis_json
    if row.status == "stale":
        raise InvalidOperationError("the file changed since this plate was confirmed; analyse and confirm it again")
    if a["needs_review"] and row.status != "confirmed" and not accept_unconfirmed:
        raise InvalidOperationError("this plate needs review before costs are calculated: " + "; ".join(a["review_reasons"][:3]))
    if row.slice_job_id is None:
        raise InvalidOperationError("only an analysis of a completed slice job has statistics to cost")
    st = s.scalar(select(PrintStatistics).where(PrintStatistics.slice_job_id == row.slice_job_id))
    if st is None:
        raise NotFoundError("this slice job has no statistics record yet")
    out = []
    many = len(a["products"]) > 1
    for p in a["products"]:
        sets = p.get("sets")
        if not sets:
            out.append({"product_id": p["product_id"], "skipped": f"no complete sets known ({p.get('status')})"})
            continue
        share = p.get("share")
        if many and share is None:
            out.append({"product_id": p["product_id"], "skipped": "material share between products is unknown (object volumes missing)"})
            continue
        row_cost = prod.calculate_for_statistics(
            s, cfg.production, st.id, units=sets, printer_id=printer_id, labour_minutes=labour_minutes, actor=actor,
            plate_share=share if (many and share) else 1.0, product_id=p["product_id"] if many else None,
            share_note=(f"{share:.0%} of the plate by model volume; {sets} complete set(s)" if many else None))
        out.append({"product_id": p["product_id"], "cost_id": row_cost.id, "units": sets, "share": share if many else 1.0,
                    "total_cost": str(row_cost.total_cost) if row_cost.total_cost is not None else None, "complete": row_cost.is_complete})
    return out
