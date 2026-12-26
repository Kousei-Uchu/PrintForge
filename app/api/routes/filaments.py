"""Filament library: filaments, their look (generated material), and their per-printer slicer presets (milestone 1)."""
from __future__ import annotations

from decimal import Decimal
from typing import Annotated

import base64
import binascii

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, BeforeValidator, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import get_config, get_db
from app.core.config import AppConfig
from app.core.exceptions import ForgeError, NotFoundError
from app.models.audit_log import record_audit
from app.models.production import Filament, FilamentSlicerProfile, FilamentSpool, Printer, SpoolType
from app.models.slicing import SlicerProfile
from app.services.filaments import material as mat
from app.services.filaments import spool_scan
from app.services.production import service as svc

router = APIRouter(tags=["filaments"])


def _money(v):
    if v is None or v == "":
        return None
    try:
        d = Decimal(str(v))
    except Exception as exc:
        raise ValueError("must be a decimal number") from exc
    if not d.is_finite() or d < 0:
        raise ValueError("must be a non-negative number")
    return d


Money = Annotated[Decimal | None, BeforeValidator(_money)]
Cur = Annotated[str, Field(pattern=r"^[A-Za-z]{3}$")]


class FilamentIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    manufacturer: str | None = None
    brand: str | None = None
    material_type: str | None = None
    material_variant: str | None = None
    colour_name: str | None = Field(None, description="the friendly name, e.g. 'Sunset Orange'")
    colour_hex: str | None = Field(None, pattern=r"^#[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?$")
    diameter_mm: float | None = Field(None, gt=0, le=5)
    density_g_cm3: float | None = Field(None, gt=0, le=25)
    spool_weight_g: float | None = Field(None, gt=0, description="NET usable filament mass, not spool + filament")
    remaining_weight_g: float | None = Field(None, ge=0)
    spool_price: Money = None
    currency: Cur = "AUD"
    slicer_profile_id: int | None = None
    url: str | None = Field(None, max_length=1000, pattern=r"^https?://")
    spool_count: int | None = Field(None, ge=0, le=100000)
    transmission_distance_mm: float | None = Field(None, ge=0, le=100)
    reflectivity: float | None = Field(None, ge=0, le=1)
    roughness: float | None = Field(None, ge=0, le=1)
    finish: str | None = None
    is_placeholder: bool = False
    notes: str | None = Field(None, max_length=4000)
    property_origins: dict[str, str] | None = None
    is_active: bool = True

    @field_validator("currency")
    @classmethod
    def _up(cls, v: str) -> str:
        return v.upper()

    @field_validator("finish")
    @classmethod
    def _finish(cls, v: str | None) -> str | None:
        if v in (None, ""):
            return None
        v = v.lower()
        if v not in mat.FINISHES:
            raise ValueError(f"finish must be one of {', '.join(mat.FINISHES)}")
        return v

    @field_validator("property_origins")
    @classmethod
    def _origins(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        for k, o in (v or {}).items():
            if k not in mat.PROPERTIES:
                raise ValueError(f"unknown property '{k}'")
            if o not in mat.ORIGINS:
                raise ValueError(f"origin of '{k}' must be one of {', '.join(mat.ORIGINS)}")
        return v


class FilamentPatch(FilamentIn):
    name: str | None = Field(None, min_length=1, max_length=200)  # type: ignore[assignment]
    currency: Cur | None = None  # type: ignore[assignment]
    is_active: bool | None = None  # type: ignore[assignment]
    is_placeholder: bool | None = None  # type: ignore[assignment]


class MaterialPreviewIn(BaseModel):
    name: str | None = None
    colour_hex: str | None = Field(None, pattern=r"^#[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?$")
    finish: str | None = None
    roughness: float | None = Field(None, ge=0, le=1)
    reflectivity: float | None = Field(None, ge=0, le=1)
    transmission_distance_mm: float | None = Field(None, ge=0, le=100)
    density_g_cm3: float | None = Field(None, gt=0, le=25)
    property_origins: dict[str, str] | None = None


class SlicerPresetIn(BaseModel):
    printer_id: int | None = Field(None, description="null = any printer")
    slicer: str = Field("bambu_studio", pattern=r"^(bambu_studio|orcaslicer)$")
    profile_name: str = Field(min_length=1, max_length=200)
    profile_json: dict | None = Field(None, description="the preset's JSON, pasted or loaded from the slicer's preset file")


def _check_profile(db: Session, pid: int | None) -> None:
    if pid is not None and db.get(SlicerProfile, pid) is None:
        raise NotFoundError("slicer profile not found")


def _get(db: Session, fid: int) -> Filament:
    f = db.get(Filament, fid)
    if f is None:
        raise NotFoundError("filament not found")
    return f


def _preset_dict(p: FilamentSlicerProfile) -> dict:
    return {"id": p.id, "filament_id": p.filament_id, "printer_id": p.printer_id, "slicer": p.slicer, "profile_name": p.profile_name,
            "profile_json": p.profile_json, "has_json": bool(p.profile_json), "updated_at": p.updated_at}


class ScanSpoolIn(BaseModel):
    images: list[str] = Field(min_length=1, max_length=6, description="photos of the side of the spool, base64 (a data: address is fine); JPEG, PNG or WebP")


def _decode_photo(text: str, limit: int) -> bytes:
    raw = text.split(",", 1)[1] if text.startswith("data:") and "," in text else text
    try:
        data = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ForgeError("a photo was not valid base64") from exc
    if len(data) > limit:
        raise ForgeError(f"a photo is larger than {limit // (1024 * 1024)} MB; send a smaller one")
    if not (data.startswith(b"\xff\xd8\xff") or data.startswith(b"\x89PNG\r\n\x1a\n") or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")):
        raise ForgeError("a photo is not a JPEG, PNG or WebP image")
    return data


@router.post("/api/filaments/scan-spool")
def scan_spool_photo(body: ScanSpoolIn, request: Request, cfg: AppConfig = Depends(get_config)) -> dict:
    """Read a photo of the side of a spool and DRAFT a filament from it (D56). Saves nothing: the owner reviews the draft in the filament form.
    Uses the vision model, and (if switched on) web search; every value says where it came from."""
    if len(body.images) > cfg.spool_scan.max_images:
        raise ForgeError(f"at most {cfg.spool_scan.max_images} photos at a time")
    photos = [_decode_photo(x, cfg.spool_scan.max_image_bytes) for x in body.images]
    try:
        return spool_scan.scan_spool(cfg, request.app.state.ollama_factory(), request.app.state.web_factory(), photos)
    except ForgeError:
        raise
    except Exception as exc:          # the model server being down or slow is reported, not a crash
        raise ForgeError(f"the scan could not be completed: {type(exc).__name__}: {str(exc)[:200]}") from exc


@router.get("/api/filaments/reference")
def reference() -> dict:
    return {"finishes": list(mat.FINISHES), "finish_presets": mat.FINISH_PRESETS, "origins": list(mat.ORIGINS),
            "typical_density_g_cm3": mat.TYPICAL_DENSITY_G_CM3, "recipe_version": mat.MATERIAL_RECIPE_VERSION,
            "measuring": MEASURING_GUIDE}


MEASURING_GUIDE = [
    {"property": "density_g_cm3", "how": "Best: weigh a printed 20 mm cube at 100% infill and divide the grams by its measured volume in cm3 "
     "(8 cm3 for a true 20 mm cube). Otherwise use the maker's datasheet. The typical value for the material is only a starting point.",
     "reliability": "good when weighed; datasheet values are usually within a few percent"},
    {"property": "transmission_distance_mm", "how": "Print a step wedge or a few flat plates 0.4, 0.8, 1.2, 1.6, 2.0 and 2.4 mm thick, hold each over a "
     "steady light (a phone torch) and note the thickness where the glow is about a tenth as bright as the open light. Forge's convention, "
     "not an industry standard; some makers publish a TD figure that is defined differently.",
     "reliability": "rough: eyeballed against a light, expect +/- 30%"},
    {"property": "roughness", "how": "Compare a printed flat plate to the render preview under the same kind of light and move the slider until the "
     "highlight size matches. Surface finish also depends on print settings.", "reliability": "estimated by eye"},
    {"property": "reflectivity", "how": "Same comparison: strength of the highlight relative to the colour. Silk and metallic filaments are higher.",
     "reliability": "estimated by eye"},
    {"property": "colour_hex", "how": "Use the maker's swatch, or photograph a printed plate in daylight with a grey card and sample it. "
     "Screens and cameras shift colours.", "reliability": "approximate"},
]


@router.post("/api/filaments/material-preview")
def material_preview(body: MaterialPreviewIn) -> dict:
    """The recipe for the properties in the editor, without saving anything. The editor draws its demo from this."""
    return mat.generate_material(**body.model_dump(exclude={"property_origins"}), origins=body.property_origins)


@router.get("/api/filaments")
def list_filaments(include_inactive: bool = False, placeholders: bool = True, db: Session = Depends(get_db)) -> dict:
    q = select(Filament).order_by(Filament.material_type, Filament.name).where(Filament.is_hidden.is_(False))
    if not include_inactive:
        q = q.where(Filament.is_active.is_(True))
    if not placeholders:
        q = q.where(Filament.is_placeholder.is_(False))
    return svc.jsonable({"items": [svc.filament_dict(f) for f in db.scalars(q)]})


@router.get("/api/filaments/{fid}")
def get_filament(fid: int, db: Session = Depends(get_db)) -> dict:
    f = _get(db, fid)
    d = svc.filament_dict(f, detail=True)
    d["slicer_presets"] = [_preset_dict(p) for p in db.scalars(select(FilamentSlicerProfile).where(FilamentSlicerProfile.filament_id == f.id))]
    return svc.jsonable(d)


def _store(row: Filament, data: dict) -> None:
    origins = data.pop("property_origins", None)
    for k, v in data.items():
        setattr(row, k, v)
    if origins is not None:
        row.property_origins_json = origins
    # the material is regenerated every time the filament is saved, so what is stored is always what the editor showed
    row.material_json = mat.recipe_for_filament(row)


@router.post("/api/filaments", status_code=201)
def add_filament(body: FilamentIn, db: Session = Depends(get_db)) -> dict:
    _check_profile(db, body.slicer_profile_id)
    f = Filament()
    _store(f, body.model_dump())
    db.add(f)
    db.flush()
    record_audit(db, actor_type="user", action="filament.create", resource_type="filament", resource_id=f.id)
    db.commit()
    return svc.jsonable(svc.filament_dict(f, detail=True))


@router.put("/api/filaments/{fid}")
def edit_filament(fid: int, body: FilamentPatch, db: Session = Depends(get_db)) -> dict:
    f = _get(db, fid)
    data = body.model_dump(exclude_unset=True)
    _check_profile(db, data.get("slicer_profile_id"))
    _store(f, data)
    record_audit(db, actor_type="user", action="filament.update", resource_type="filament", resource_id=f.id,
                 operation={k: str(v) for k, v in data.items()})
    db.commit()
    return svc.jsonable(svc.filament_dict(f, detail=True))


@router.delete("/api/filaments/{fid}")
def retire_filament(fid: int, db: Session = Depends(get_db)) -> dict:
    f = _get(db, fid)
    f.is_active = False
    record_audit(db, actor_type="user", action="filament.deactivate", resource_type="filament", resource_id=f.id)
    db.commit()
    return {"ok": True, "note": "Marked inactive; history is kept."}


# ------------------------------------------------------------------ per-printer slicer presets

@router.put("/api/filaments/{fid}/slicer-presets")
def put_preset(fid: int, body: SlicerPresetIn, db: Session = Depends(get_db)) -> dict:
    """One preset per (filament, printer, slicer); a second call for the same trio replaces it. printer_id null = any printer."""
    _get(db, fid)
    if body.printer_id is not None and db.get(Printer, body.printer_id) is None:
        raise NotFoundError("printer not found")
    row = db.scalar(select(FilamentSlicerProfile).where(
        FilamentSlicerProfile.filament_id == fid, FilamentSlicerProfile.slicer == body.slicer,
        FilamentSlicerProfile.printer_id.is_(None) if body.printer_id is None else FilamentSlicerProfile.printer_id == body.printer_id))
    if row is None:
        row = FilamentSlicerProfile(filament_id=fid, printer_id=body.printer_id, slicer=body.slicer, profile_name=body.profile_name)
        db.add(row)
    row.profile_name, row.profile_json = body.profile_name, body.profile_json
    db.flush()
    record_audit(db, actor_type="user", action="filament.slicer_preset", resource_type="filament", resource_id=fid,
                 operation={"printer_id": body.printer_id, "slicer": body.slicer, "profile_name": body.profile_name})
    db.commit()
    return svc.jsonable(_preset_dict(row))


@router.delete("/api/filaments/{fid}/slicer-presets/{pid}")
def delete_preset(fid: int, pid: int, db: Session = Depends(get_db)) -> dict:
    row = db.get(FilamentSlicerProfile, pid)
    if row is None or row.filament_id != fid:
        raise NotFoundError("slicer preset not found")
    db.delete(row)
    record_audit(db, actor_type="user", action="filament.slicer_preset_delete", resource_type="filament", resource_id=fid)
    db.commit()
    return {"ok": True}


# --------------------------------------------------------------------------- spool types (tare catalog)

class SpoolTypeIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    manufacturer: str | None = Field(None, max_length=100)
    material: str | None = Field(None, max_length=64)
    empty_weight_g: float = Field(gt=0)
    notes: str | None = None
    is_active: bool = True


@router.get("/api/spool-types")
def list_spool_types(include_inactive: bool = False, db: Session = Depends(get_db)) -> dict:
    q = select(SpoolType).order_by(SpoolType.manufacturer.is_(None), SpoolType.manufacturer, SpoolType.name)
    if not include_inactive:
        q = q.where(SpoolType.is_active.is_(True))
    return svc.jsonable({"items": [svc.spool_type_dict(t) for t in db.scalars(q)]})


@router.post("/api/spool-types", status_code=201)
def create_spool_type(body: SpoolTypeIn, db: Session = Depends(get_db)) -> dict:
    row = SpoolType(**body.model_dump())
    db.add(row)
    db.flush()
    record_audit(db, actor_type="user", action="spool_type.create", resource_type="spool_type", resource_id=row.id)
    db.commit()
    return svc.jsonable(svc.spool_type_dict(row))


@router.put("/api/spool-types/{tid}")
def update_spool_type(tid: int, body: SpoolTypeIn, db: Session = Depends(get_db)) -> dict:
    row = db.get(SpoolType, tid)
    if row is None:
        raise NotFoundError("spool type not found")
    for k, v in body.model_dump().items():
        setattr(row, k, v)
    record_audit(db, actor_type="user", action="spool_type.update", resource_type="spool_type", resource_id=row.id)
    db.commit()
    return svc.jsonable(svc.spool_type_dict(row))


@router.delete("/api/spool-types/{tid}")
def retire_spool_type(tid: int, db: Session = Depends(get_db)) -> dict:
    row = db.get(SpoolType, tid)
    if row is None:
        raise NotFoundError("spool type not found")
    row.is_active = False
    record_audit(db, actor_type="user", action="spool_type.deactivate", resource_type="spool_type", resource_id=row.id)
    db.commit()
    return {"ok": True}


# --------------------------------------------------------------------------- filament spools (individual physical spools / ledger)

class FilamentSpoolIn(BaseModel):
    filament_id: int
    spool_type_id: int | None = None
    barcode: str | None = Field(None, max_length=128)
    label: str | None = Field(None, max_length=200)
    gross_weight_g: float | None = Field(None, ge=0)
    tare_weight_g: float | None = Field(None, ge=0)
    net_weight_g: float | None = Field(None, ge=0)
    initial_net_weight_g: float | None = Field(None, ge=0)
    status: str = Field("sealed", pattern=r"^(sealed|open|empty|retired|lost)$")
    location: str | None = Field(None, max_length=200)
    notes: str | None = None
    is_active: bool = True


class FilamentSpoolPatch(BaseModel):
    filament_id: int | None = None
    spool_type_id: int | None = None
    barcode: str | None = Field(None, max_length=128)
    label: str | None = Field(None, max_length=200)
    gross_weight_g: float | None = Field(None, ge=0)
    tare_weight_g: float | None = Field(None, ge=0)
    net_weight_g: float | None = Field(None, ge=0)
    initial_net_weight_g: float | None = Field(None, ge=0)
    status: str | None = Field(None, pattern=r"^(sealed|open|empty|retired|lost)$")
    location: str | None = Field(None, max_length=200)
    notes: str | None = None
    is_active: bool | None = None


def _load_spool_context(db: Session, *, filament_id: int, spool_type_id: int | None):
    filament = db.get(Filament, filament_id)
    if filament is None:
        raise NotFoundError("filament not found")
    spool_type = None
    if spool_type_id is not None:
        spool_type = db.get(SpoolType, spool_type_id)
        if spool_type is None:
            raise NotFoundError("spool type not found")
    return filament, spool_type


@router.get("/api/filament-spools")
def list_filament_spools(filament_id: int | None = None, status: str | None = None,
                         include_inactive: bool = False, q: str | None = None, db: Session = Depends(get_db)) -> dict:
    stmt = select(FilamentSpool, Filament, SpoolType).join(Filament, FilamentSpool.filament_id == Filament.id).outerjoin(
        SpoolType, FilamentSpool.spool_type_id == SpoolType.id)
    if filament_id is not None:
        stmt = stmt.where(FilamentSpool.filament_id == filament_id)
    if status:
        stmt = stmt.where(FilamentSpool.status == status)
    if not include_inactive:
        stmt = stmt.where(FilamentSpool.is_active.is_(True))
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where((FilamentSpool.barcode.ilike(like)) | (FilamentSpool.label.ilike(like)) | (Filament.name.ilike(like)))
    stmt = stmt.order_by(FilamentSpool.is_active.desc(), FilamentSpool.id.desc())
    rows = db.execute(stmt).all()
    return svc.jsonable({"items": [svc.spool_dict(s, filament=f, spool_type=t) for s, f, t in rows]})


@router.post("/api/filament-spools", status_code=201)
def create_filament_spool(body: FilamentSpoolIn, db: Session = Depends(get_db)) -> dict:
    filament, spool_type = _load_spool_context(db, filament_id=body.filament_id, spool_type_id=body.spool_type_id)
    row = FilamentSpool(**body.model_dump())
    # compute weights
    svc.apply_spool_weight_update(row, gross_weight_g=row.gross_weight_g, tare_weight_g=row.tare_weight_g,
                                  net_weight_g=row.net_weight_g, spool_type=spool_type)
    if row.initial_net_weight_g is None and row.net_weight_g is not None:
        row.initial_net_weight_g = row.net_weight_g
    db.add(row)
    db.flush()
    record_audit(db, actor_type="user", action="filament_spool.create", resource_type="filament_spool", resource_id=row.id,
                 operation={"filament_id": row.filament_id, "barcode": row.barcode})
    db.commit()
    return svc.jsonable(svc.spool_dict(row, filament=filament, spool_type=spool_type))


@router.get("/api/filament-spools/{sid}")
def get_filament_spool(sid: int, db: Session = Depends(get_db)) -> dict:
    row = db.get(FilamentSpool, sid)
    if row is None:
        raise NotFoundError("spool not found")
    filament = db.get(Filament, row.filament_id)
    spool_type = db.get(SpoolType, row.spool_type_id) if row.spool_type_id else None
    return svc.jsonable(svc.spool_dict(row, filament=filament, spool_type=spool_type))


@router.put("/api/filament-spools/{sid}")
def update_filament_spool(sid: int, body: FilamentSpoolPatch, db: Session = Depends(get_db)) -> dict:
    row = db.get(FilamentSpool, sid)
    if row is None:
        raise NotFoundError("spool not found")
    data = body.model_dump(exclude_unset=True)
    if "filament_id" in data and data["filament_id"] is not None:
        filament = db.get(Filament, data["filament_id"])
        if filament is None:
            raise NotFoundError("filament not found")
        row.filament_id = data["filament_id"]
    if "spool_type_id" in data:
        if data["spool_type_id"] is not None and db.get(SpoolType, data["spool_type_id"]) is None:
            raise NotFoundError("spool type not found")
        row.spool_type_id = data["spool_type_id"]
    for k in ("barcode", "label", "gross_weight_g", "tare_weight_g", "net_weight_g", "initial_net_weight_g", "status", "location", "notes", "is_active"):
        if k in data:
            setattr(row, k, data[k])
    spool_type = db.get(SpoolType, row.spool_type_id) if row.spool_type_id else None
    svc.apply_spool_weight_update(row, spool_type=spool_type)
    record_audit(db, actor_type="user", action="filament_spool.update", resource_type="filament_spool", resource_id=row.id)
    db.commit()
    filament = db.get(Filament, row.filament_id)
    return svc.jsonable(svc.spool_dict(row, filament=filament, spool_type=spool_type))


@router.post("/api/filament-spools/{sid}/weigh")
def weigh_filament_spool(sid: int, body: dict, db: Session = Depends(get_db)) -> dict:
    """Record a weight measurement. Provide gross_weight_g (preferred) or net_weight_g."""
    row = db.get(FilamentSpool, sid)
    if row is None:
        raise NotFoundError("spool not found")
    spool_type = db.get(SpoolType, row.spool_type_id) if row.spool_type_id else None
    gross = body.get("gross_weight_g")
    tare = body.get("tare_weight_g")
    net = body.get("net_weight_g")
    if gross is not None:
        row.gross_weight_g = float(gross)
    if tare is not None:
        row.tare_weight_g = float(tare)
    if net is not None:
        row.net_weight_g = float(net)
    svc.apply_spool_weight_update(row, spool_type=spool_type)
    if body.get("status"):
        row.status = str(body["status"])
    record_audit(db, actor_type="user", action="filament_spool.weigh", resource_type="filament_spool", resource_id=row.id,
                 operation={"gross_weight_g": row.gross_weight_g, "tare_weight_g": row.tare_weight_g, "net_weight_g": row.net_weight_g})
    db.commit()
    filament = db.get(Filament, row.filament_id)
    return svc.jsonable(svc.spool_dict(row, filament=filament, spool_type=spool_type))

