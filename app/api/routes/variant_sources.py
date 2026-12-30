"""A variant that is a different print: its own file, or one plate of a shared file."""
from __future__ import annotations

import json
import threading

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import get_config, get_db
from app.api.routes.slicing import JobIn, create_job
from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.asset import Asset
from app.models.product import Variant
from app.models.slicing import SliceJob

router = APIRouter()
_lock = threading.Lock()


class SourceIn(BaseModel):
    asset_id: int | None = None             # nothing: the variant is the product's own print again
    plate: int = Field(0, ge=0, le=100)     # 0 = the whole file


def read(cfg: AppConfig) -> dict[str, dict]:
    try:
        return json.loads((cfg.data_dir / "variant_sources.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def latest_job(db: Session, source: dict) -> SliceJob | None:
    """The newest finished slice of exactly this file and plate that measured its waste."""
    jobs = db.scalars(select(SliceJob).where(SliceJob.asset_id == source["asset_id"], SliceJob.plate == source["plate"],
                                             SliceJob.status == "completed").order_by(SliceJob.id.desc()))
    return next((j for j in jobs if (j.result_json or {}).get("waste") and j.filament_grams), None)


@router.get("/api/variant-sources/{product_id}")
def show(product_id: int, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> list[dict]:
    known, rows = read(cfg), []
    for v in db.scalars(select(Variant).where(Variant.product_id == product_id).order_by(Variant.position, Variant.id)):
        source = known.get(str(v.id))
        asset = db.get(Asset, source["asset_id"]) if source else None
        rows.append({"id": v.id, "title": v.title, "asset_id": asset.id if asset else None,
                     "filename": asset.filename if asset else None, "plate": source["plate"] if asset else 0,
                     "sliced": bool(asset and latest_job(db, source))})
    return rows


@router.put("/api/variant-sources/{variant_id}")
def save(variant_id: int, body: SourceIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict[str, bool]:
    if db.get(Variant, variant_id) is None or (body.asset_id is not None and db.get(Asset, body.asset_id) is None):
        raise NotFoundError("that variant or file is not there")
    with _lock:
        known = read(cfg)
        known.pop(str(variant_id), None)
        if body.asset_id is not None:
            known[str(variant_id)] = {"asset_id": body.asset_id, "plate": body.plate}
        (cfg.data_dir / "variant_sources.json").write_text(json.dumps(known), encoding="utf-8")
    return {"saved": True}


@router.post("/api/variant-sources/{variant_id}/slice", status_code=201)
def slice_it(variant_id: int, request: Request, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    """Slice this variant's file or plate with the slicer and presets last used for the product."""
    source, variant = read(cfg).get(str(variant_id)), db.get(Variant, variant_id)
    if not source or variant is None:
        raise InvalidOperationError("choose this variant's file first")
    last = db.scalars(select(SliceJob).where(SliceJob.product_id == variant.product_id).order_by(SliceJob.id.desc())).first()
    if last is None:
        raise InvalidOperationError("slice the product once first, so there are slicer settings to copy")
    body = JobIn(asset_id=source["asset_id"], plate=source["plate"], slicer=last.slicer,
                 profile_ids=last.profile_ids_json or [], printer_id=getattr(last, "printer_id", None))
    return create_job(body, request, db, cfg)
