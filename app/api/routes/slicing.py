from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.dependencies import get_config, get_db
from app.core.config import AppConfig
from app.core.exceptions import NotFoundError
from app.models.slicing import SliceJob, SlicerProfile
from app.services.environment import detect_slicers
from app.services.slicing import discover as disc
from app.services.slicing import service as svc

router = APIRouter(prefix="/api/slicing", tags=["slicing"])


class ProfileIn(BaseModel):
    slicer: str
    kind: str
    name: str = Field(min_length=1, max_length=200)
    path: str
    note: str | None = None


class JobIn(BaseModel):
    asset_id: int
    slicer: str
    profile_ids: list[int] = []
    plate: int = 0
    product_id: int | None = None
    printer_id: int | None = None
    filament_ids: list[int] = []


def _mgr(request: Request) -> svc.SliceManager:
    return request.app.state.slice_manager


@router.get("/slicers")
def slicers(request: Request, cfg: AppConfig = Depends(get_config)) -> dict:
    mgr = _mgr(request)
    return {"items": [{"key": k, **v, "probe": mgr.probes.get(k)} for k, v in detect_slicers(cfg).items()]}


@router.post("/slicers/{key}/probe")
def probe(key: str, request: Request) -> dict:
    return _mgr(request).probe(key)


@router.get("/profiles")
def profiles(slicer: str | None = None, db: Session = Depends(get_db)) -> dict:
    q = select(SlicerProfile).order_by(SlicerProfile.slicer, SlicerProfile.kind, SlicerProfile.name)
    if slicer:
        q = q.where(SlicerProfile.slicer == slicer)
    return {"items": [svc.profile_dict(p) for p in db.scalars(q)]}


@router.post("/profiles", status_code=201)
def add_profile(body: ProfileIn, db: Session = Depends(get_db)) -> dict:
    row = svc.register_profile(db, slicer=body.slicer, kind=body.kind, name=body.name, path=body.path, note=body.note)
    db.commit()
    return svc.profile_dict(row)


class ImportItem(BaseModel):
    path: str
    kind: str


class ImportIn(BaseModel):
    slicer: str
    items: list[ImportItem] | None = Field(None, description="the presets to bring in; omitted = everything found")
    create_printers: bool = True


@router.get("/discover")
def discover(slicer: str, cfg: AppConfig = Depends(get_config), db: Session = Depends(get_db)) -> dict:
    """The slicer's own saved presets (machine, process, filament) found on this computer, and whether each is already in Forge. Read only."""
    found = disc.scan(slicer, cfg)
    have = {(p.kind, p.name) for p in db.scalars(select(SlicerProfile).where(SlicerProfile.slicer == slicer))}
    for i in found["items"]:
        i["registered"] = (i["kind"], i["name"]) in have
    return found


@router.post("/discover/import")
def discover_import(body: ImportIn, request: Request, cfg: AppConfig = Depends(get_config), db: Session = Depends(get_db)) -> dict:
    """Bring presets in as full settings files (parents resolved) and make a printer from each machine preset. Nothing in the slicer's folders changes."""
    out = disc.import_presets(db, cfg, body.slicer, [i.model_dump() for i in body.items] if body.items is not None else None,
                              create_printers=body.create_printers)
    db.commit()
    return out


@router.delete("/profiles/{profile_id}")
def remove_profile(profile_id: int, db: Session = Depends(get_db)) -> dict:
    svc.delete_profile(db, profile_id)
    db.commit()
    return {"ok": True, "note": "Registration removed; the settings file on disk was not touched."}


@router.post("/jobs", status_code=201)
def create_job(body: JobIn, request: Request, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict:
    job = svc.create_job(db, cfg, asset_id=body.asset_id, slicer=body.slicer, profile_ids=body.profile_ids,
                         plate=body.plate, product_id=body.product_id,
                         printer_id=body.printer_id, filament_ids=body.filament_ids)
    db.commit()
    _mgr(request).submit(job.id)
    return svc.job_dict(job)


@router.get("/jobs")
def jobs(status: str | None = None, asset_id: int | None = None, product_id: int | None = None, page: int = 1,
         page_size: int = 25, db: Session = Depends(get_db)) -> dict:
    q = select(SliceJob)
    if status:
        q = q.where(SliceJob.status == status)
    if asset_id:
        q = q.where(SliceJob.asset_id == asset_id)
    if product_id:
        q = q.where(SliceJob.product_id == product_id)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(SliceJob.id.desc()).offset((max(page, 1) - 1) * page_size).limit(min(page_size, 100))).all()
    names = {a.id: a.filename for a in db.scalars(select(svc.Asset).where(svc.Asset.id.in_([r.asset_id for r in rows])))}
    return {"items": [{**svc.job_dict(r), "asset_name": names.get(r.asset_id)} for r in rows], "total": total,
            "page": page, "page_size": page_size}


@router.get("/jobs/{job_id}")
def job(job_id: int, db: Session = Depends(get_db)) -> dict:
    j = db.get(SliceJob, job_id)
    if j is None:
        raise NotFoundError("job not found")
    return svc.job_dict(j, detail=True)


@router.post("/jobs/{job_id}/cancel")
def cancel(job_id: int, request: Request) -> dict:
    return {"cancelled": _mgr(request).cancel(job_id)}
