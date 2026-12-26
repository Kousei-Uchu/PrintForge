"""Assisted mode (milestone 3, first slice): file picker, scene for the 3D viewer, product model, colour slots, variant colours."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi import Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.dependencies import get_config, get_db, get_registry
from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError
from app.models.audit_log import record_audit
from app.services.asset_indexer.formats import FormatRegistry
from app.services.assisted import open_slicer
from app.services.library.usage import touch_opened
from app.services.assisted import queue as queue_svc
from app.services.assisted import joint_service as joint_svc
from app.services.assisted import review as review_svc
from app.services.render import builder as scene_builder
from app.services.render import renders as render_svc
from app.services.render import scene_io
from app.services.assisted import service as svc
from app.services.assisted import slicing as slice_svc
from app.services.slicing.service import job_dict, profile_dict
from app.services.production.service import jsonable

router = APIRouter(tags=["assisted"])


class ObjectIn(BaseModel):
    object_id: int
    quantity: int = Field(1, ge=1, le=1000)


class ModelIn(BaseModel):
    asset_id: int
    objects: list[ObjectIn] = Field(min_length=1, max_length=500)
    notes: str | None = Field(None, max_length=4000)


class SlotIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    object_ids: list[int] | None = None
    placeholder_filament_id: int | None = None


class SlotPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    object_ids: list[int] | None = None
    placeholder_filament_id: int | None = None


class VariantColoursIn(BaseModel):
    colours: dict[int, int | None] = Field(description="colour_slot_id -> filament_id (null = unfilled)")


class CopyColoursIn(BaseModel):
    source_variant_id: int


@router.get("/api/assisted/products/{product_id}/suggestions")
def suggestions(product_id: int, limit: int = 10, db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"items": svc.suggestions(db, product_id, max(1, min(limit, 50)))}


class ConnectIn(BaseModel):
    body_ids: list[str] = Field(min_length=1, description='ids that stay put: "6" = object 6, "4/2" = part 2 of object 4')
    appendage_ids: list[str] = Field(min_length=1, description="ids that move together onto the body")
    plate: int = Field(1, ge=1)
    radius_tolerance: float = Field(0.8, gt=0, le=10)
    match_facing: bool = True
    twist_deg: float = Field(0.0, ge=-360, le=360, description="extra turn about the neck axis, degrees")
    limb_mode: str = Field("auto", pattern="^(auto|outward|down)$", description="which way the moved piece's limb points")
    save: bool = False
    name: str | None = None


@router.post("/api/products/{product_id}/connections/solve")
def solve_connection(product_id: int, body: ConnectIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config),
                     reg: FormatRegistry = Depends(get_registry)) -> dict[str, Any]:
    """Find the ball and socket between the chosen body and appendage pieces (D74). With save=true the result is kept. Nothing about printing changes."""
    from app.services.assisted import connect_service as cs
    solved = cs.solve(db, cfg, reg, product_id, body_ids=body.body_ids, appendage_ids=body.appendage_ids, plate=body.plate,
                      radius_tolerance=body.radius_tolerance, match_facing=body.match_facing, twist_deg=body.twist_deg, limb_mode=body.limb_mode)
    if solved["found"] and body.save:
        row = cs.save(db, product_id, solved, body.name)
        record_audit(db, actor_type="user", action="product_connection.save", resource_type="product", resource_id=product_id,
                     operation={"connection_id": row.id, "body": body.body_ids, "appendage": body.appendage_ids})
        db.commit()
        solved["saved"] = cs.as_dict(row)
    return jsonable(solved)


@router.get("/api/products/{product_id}/connections")
def list_connections(product_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.services.assisted import connect_service as cs
    return jsonable({"items": cs.list_connections(db, product_id)})


@router.delete("/api/connections/{connection_id}")
def delete_connection(connection_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.services.assisted import connect_service as cs
    cs.delete(db, connection_id)
    record_audit(db, actor_type="user", action="product_connection.delete", resource_type="product_connection", resource_id=connection_id)
    db.commit()
    return {"ok": True}


@router.get("/api/assisted/assets/{asset_id}/product-suggestions")
def product_suggestions(asset_id: int, limit: int = 10, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
    """Products this file looks like, best first (file name, folders, SKU and tag evidence). Nothing is saved or linked."""
    from app.services.matching import reverse
    return {"items": reverse.products_for_asset(db, cfg.matching, asset_id, max(1, min(limit, 50)))}


@router.get("/api/assisted/assets/{asset_id}/meshes")
def get_meshes(asset_id: int, ids: str, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config), reg: FormatRegistry = Depends(get_registry)) -> Response:
    """Full-detail triangles plus per-triangle paint for the objects in `ids` (comma separated), as one binary blob (D68). Read only."""
    try:
        want = [int(x) for x in ids.split(",") if x.strip()]
    except ValueError as exc:
        raise InvalidOperationError("ids must be object numbers separated by commas") from exc
    return Response(content=svc.render_meshes(db, cfg, reg, asset_id, want), media_type="application/octet-stream")


@router.get("/api/assisted/assets/{asset_id}/scene")
def scene(asset_id: int, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config), reg: FormatRegistry = Depends(get_registry)) -> dict[str, Any]:
    out = jsonable(svc.scene(db, cfg, reg, asset_id))
    touch_opened(db, asset_id)
    db.commit()
    return out


# --- live preview stream (for the Blender add-on) -------------------------------------------------------------------------------
# The browser publishes the current Assisted preview state; the Blender add-on polls it and rebuilds the scene.
_PREVIEW: dict[str, Any] = {"version": 0, "payload": None}


class PreviewIn(BaseModel):
    asset_id: int
    product_id: int | None = None
    plate: int | None = None
    selected: list[int] = Field(default_factory=list)
    colours: dict[str, str] = Field(default_factory=dict)   # object_id -> "#rrggbb"
    palette: dict[str, str] = Field(default_factory=dict)   # filament number -> "#rrggbb"
    object_ids: list[int] = Field(default_factory=list)     # object ids to include (visible on plate)
    scene: dict[str, Any] | None = None                      # scene JSON from /scene (objects/instances/plates/grouping)


@router.post("/api/assisted/preview")
def set_preview(body: PreviewIn) -> dict[str, Any]:
    _PREVIEW["version"] += 1
    payload = body.model_dump()
    payload["version"] = _PREVIEW["version"]
    _PREVIEW["payload"] = payload
    return {"ok": True, "version": _PREVIEW["version"]}


@router.get("/api/assisted/preview")
def get_preview() -> dict[str, Any]:
    if not _PREVIEW["payload"]:
        return {"version": 0, "empty": True}
    return _PREVIEW["payload"]


_SELECTION: dict[str, Any] = {"version": 0, "payload": None}


class SelectionIn(BaseModel):
    asset_id: int | None = None
    product_id: int | None = None
    object_ids: list[int] = Field(default_factory=list)


@router.post("/api/assisted/preview/confirm-selection")
def confirm_preview_selection(body: SelectionIn) -> dict[str, Any]:
    _SELECTION["version"] += 1
    payload = body.model_dump()
    payload["version"] = _SELECTION["version"]
    _SELECTION["payload"] = payload
    return {"ok": True, "version": _SELECTION["version"]}


@router.get("/api/assisted/preview/selection")
def get_preview_selection() -> dict[str, Any]:
    if not _SELECTION["payload"]:
        return {"version": 0, "empty": True}
    return _SELECTION["payload"]


@router.get("/api/products/{product_id}/model")
def get_model(product_id: int, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config), reg: FormatRegistry = Depends(get_registry)) -> dict[str, Any]:
    svc.ensure_file_filaments(db, cfg, reg, product_id)
    db.commit()
    return jsonable(svc.model_dict(db, product_id))


@router.put("/api/products/{product_id}/model")
def put_model(product_id: int, body: ModelIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config),
              reg: FormatRegistry = Depends(get_registry)) -> dict[str, Any]:
    m = svc.save_model(db, cfg, reg, product_id, body.asset_id, [o.model_dump() for o in body.objects], body.notes)
    record_audit(db, actor_type="user", action="product_model.save", resource_type="product", resource_id=product_id,
                 operation={"asset_id": body.asset_id, "objects": m.objects_json})
    db.commit()
    return jsonable(svc.model_dict(db, product_id))


class LooseIn(BaseModel):
    object_id: int
    part_ids: list[int] = Field(default_factory=list, max_length=200, description="parts of the object that print as their own pieces; empty = print the object as one piece")
    orientation: dict[str, str] | None = Field(default=None, description="way up per loose part number: file, auto, z-, x+, x-, y+, y-; omitted = keep what is saved")


@router.get("/api/products/{product_id}/loose-suggestions")
def get_loose_suggestions(product_id: int, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config),
                          registry: FormatRegistry = Depends(get_registry)) -> dict[str, Any]:
    """Parts that look loose because no other part sits inside them or touches them (D52). A suggestion only; nothing is saved."""
    return jsonable(joint_svc.suggest_loose(db, cfg, registry, product_id))


@router.get("/api/products/{product_id}/structure")
def get_structure(product_id: int, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config),
                  registry: FormatRegistry = Depends(get_registry)) -> dict[str, Any]:
    """How the shells of each object are joined and in what order (chain, tree or mesh), at the printed size (D54). Read only."""
    return jsonable(joint_svc.structure(db, cfg, registry, product_id))


@router.put("/api/products/{product_id}/loose-parts")
def put_loose_parts(product_id: int, body: LooseIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Mark parts that are printed loose (for example a head that snaps on); everything else prints assembled, in place (D48)."""
    m = svc.set_loose_parts(db, product_id, body.object_id, body.part_ids, body.orientation)
    record_audit(db, actor_type="user", action="product_model.loose_parts", resource_type="product", resource_id=product_id,
                 operation={"object_id": body.object_id, "part_ids": body.part_ids, "orientation": body.orientation})
    db.commit()
    return jsonable(svc.model_dict(db, product_id))


@router.delete("/api/products/{product_id}/model")
def remove_model(product_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    svc.delete_model(db, product_id)
    record_audit(db, actor_type="user", action="product_model.delete", resource_type="product", resource_id=product_id)
    db.commit()
    return {"ok": True, "note": "The saved model, its colour slots and variant colour choices were removed. Files and filaments are untouched."}


@router.post("/api/products/{product_id}/colour-slots", status_code=201)
def create_slot(product_id: int, body: SlotIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    slot = svc.add_slot(db, product_id, body.name, body.object_ids, body.placeholder_filament_id)
    record_audit(db, actor_type="user", action="colour_slot.create", resource_type="product", resource_id=product_id, operation={"slot_id": slot.id, "name": slot.name})
    db.commit()
    return jsonable(svc.model_dict(db, product_id))


@router.put("/api/colour-slots/{slot_id}")
def update_slot(slot_id: int, body: SlotPatch, db: Session = Depends(get_db)) -> dict[str, Any]:
    slot = svc.edit_slot(db, slot_id, body.model_dump(exclude_unset=True))
    record_audit(db, actor_type="user", action="colour_slot.update", resource_type="colour_slot", resource_id=slot_id, operation=body.model_dump(exclude_unset=True))
    pid = svc._slot(db, slot_id)[1].product_id
    db.commit()
    return jsonable(svc.model_dict(db, pid))


@router.delete("/api/colour-slots/{slot_id}")
def remove_slot(slot_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    pid = svc._slot(db, slot_id)[1].product_id
    svc.delete_slot(db, slot_id)
    record_audit(db, actor_type="user", action="colour_slot.delete", resource_type="colour_slot", resource_id=slot_id)
    db.commit()
    return jsonable(svc.model_dict(db, pid))


@router.put("/api/products/{product_id}/variants/{variant_id}/colours")
def put_variant_colours(product_id: int, variant_id: int, body: VariantColoursIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    svc.set_variant_colours(db, product_id, variant_id, body.colours)
    record_audit(db, actor_type="user", action="variant_colours.set", resource_type="variant", resource_id=variant_id,
                 operation={str(k): v for k, v in body.colours.items()})
    db.commit()
    return jsonable(svc.model_dict(db, product_id))


@router.put("/api/products/{product_id}/variants/{variant_id}/paint-colours")
def put_variant_paint_colours(product_id: int, variant_id: int, body: VariantColoursIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    """body.colours: project filament number (the model file's own paint, 1-based) -> filament id (null = unfilled)."""
    svc.set_variant_paint(db, product_id, variant_id, body.colours)
    record_audit(db, actor_type="user", action="variant_paint_colours.set", resource_type="variant", resource_id=variant_id,
                 operation={str(k): v for k, v in body.colours.items()})
    db.commit()
    return jsonable(svc.model_dict(db, product_id))


class PlaceholderIn(BaseModel):
    slots: list[int] = Field(min_length=1, max_length=64, description="file filament numbers (1-based) that use the hidden placeholder filament for this variant")


@router.post("/api/products/{product_id}/variants/{variant_id}/placeholder-colours")
def put_variant_placeholders(product_id: int, variant_id: int, body: PlaceholderIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config),
                             reg: FormatRegistry = Depends(get_registry)) -> dict[str, Any]:
    """Use a placeholder for these file filaments: a hidden filament in the file's own colour with default values (D66)."""
    svc.set_variant_placeholders(db, cfg, reg, product_id, variant_id, body.slots)
    record_audit(db, actor_type="user", action="variant_placeholder_colours.set", resource_type="variant", resource_id=variant_id, operation={"slots": body.slots})
    db.commit()
    return jsonable(svc.model_dict(db, product_id))


@router.post("/api/products/{product_id}/variants/{variant_id}/colours/copy")
def copy_variant_colours(product_id: int, variant_id: int, body: CopyColoursIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    svc.copy_variant_colours(db, product_id, body.source_variant_id, variant_id)
    record_audit(db, actor_type="user", action="variant_colours.copy", resource_type="variant", resource_id=variant_id, operation={"from": body.source_variant_id})
    db.commit()
    return jsonable(svc.model_dict(db, product_id))


# ---------------------------------------------------------------------------------------------------- slicing and costing (slice 2)

class SliceIn(BaseModel):
    slicer: str
    printer_id: int | None = None
    machine_profile_id: int | None = None
    process_profile_id: int | None = None
    reference_variant_id: int | None = Field(None, description="the variant whose filaments the slice uses (null = the slots' placeholder filaments)")
    exclude_object_ids: list[int] = Field(default_factory=list, description="objects of the product to leave off this plate")


class VariantCostsIn(BaseModel):
    statistics_id: int
    units: int = Field(1, ge=1, le=100000)
    variant_ids: list[int] | None = None
    record: bool = False


class OverrideIn(BaseModel):
    changes: dict[str, str | int | float | bool]
    name: str | None = Field(None, max_length=200)


@router.post("/api/assisted/products/{product_id}/slice-plan")
def slice_plan(product_id: int, body: SliceIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config),
               reg: FormatRegistry = Depends(get_registry)) -> dict[str, Any]:
    return jsonable(slice_svc.plan(db, cfg, reg, product_id, slicer=body.slicer, printer_id=body.printer_id,
                                   machine_profile_id=body.machine_profile_id, process_profile_id=body.process_profile_id,
                                   reference_variant_id=body.reference_variant_id, exclude_object_ids=body.exclude_object_ids))


@router.post("/api/assisted/products/{product_id}/slice", status_code=201)
def slice_start(product_id: int, body: SliceIn, request: Request, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config),
                reg: FormatRegistry = Depends(get_registry)) -> dict[str, Any]:
    job = slice_svc.start_slice(db, cfg, reg, product_id, slicer=body.slicer, printer_id=body.printer_id,
                                machine_profile_id=body.machine_profile_id, process_profile_id=body.process_profile_id,
                                reference_variant_id=body.reference_variant_id, exclude_object_ids=body.exclude_object_ids)
    db.commit()
    request.app.state.slice_manager.submit(job.id)
    return jsonable(job_dict(job))


class QueueItem(BaseModel):
    product_id: int
    reference_variant_id: int | None = None
    exclude_object_ids: list[int] | None = None


class QueueIn(BaseModel):
    items: list[QueueItem] = Field(min_length=1, max_length=500)
    slicer: str | None = Field(None, description="null = chosen per product from the app that saved its file (Orca file -> Orca, Bambu file -> Bambu Studio)")
    printer_id: int | None = None
    machine_profile_id: int | None = None
    process_profile_id: int | None = None
    reference_variant_id: int | None = None


class CancelIn(BaseModel):
    job_ids: list[int] = Field(default_factory=list)
    all_queued: bool = False


@router.get("/api/assisted/products/{product_id}/default-slicer")
def default_slicer(product_id: int, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
    """The slicer to preselect: the one that saved this product's model file, if installed (D58)."""
    out = queue_svc.default_slicer(db, cfg, product_id)
    try:
        out["auto"] = queue_svc.auto_choice(db, cfg, product_id)          # 0.49.0: what the "Auto" option does for this product
    except Exception:                                                      # advisory only
        out["auto"] = None
    return jsonable(out)


@router.post("/api/assisted/queue", status_code=201)
def queue_slices(body: QueueIn, request: Request, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config),
                 reg: FormatRegistry = Depends(get_registry)) -> dict[str, Any]:
    """Queue one slice per product with shared settings. Slices run `jobs.max_concurrent_slices` at a time; one bad product does not stop the rest (D58)."""
    defaults = body.model_dump(exclude={"items"})
    res = queue_svc.enqueue(db, cfg, reg, request.app.state.slice_manager, [i.model_dump(exclude_none=True) for i in body.items], defaults)
    return jsonable({"queued": sum(1 for r in res if "job_id" in r), "failed": sum(1 for r in res if "error" in r), "items": res})


@router.get("/api/assisted/queue")
def get_queue(db: Session = Depends(get_db)) -> dict[str, Any]:
    return jsonable(queue_svc.list_queue(db))


@router.post("/api/assisted/queue/cancel")
def cancel_queue(body: CancelIn, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    ids = set(body.job_ids)
    if body.all_queued:
        ids |= {i["job_id"] for i in queue_svc.list_queue(db)["items"] if i["status"] == "queued"}
    mgr = request.app.state.slice_manager
    return {"cancelled": sum(1 for i in sorted(ids) if mgr.cancel(i)), "asked": len(ids)}


class OpenIn(SliceIn):
    launch: bool = Field(True, description="start the slicer's window on the project (false = only prepare it)")


class ImportSlicedIn(SliceIn):
    path: str = Field(min_length=3, max_length=1000, description="the sliced 3MF exported from the slicer ('Export plate sliced file')")


@router.post("/api/assisted/products/{product_id}/open-in-slicer")
def open_in_slicer(product_id: int, body: OpenIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config),
                   reg: FormatRegistry = Depends(get_registry)) -> dict[str, Any]:
    """Build the plate, have the slicer's command line write it as a project with the chosen presets, and open the slicer on it (D57)."""
    out = open_slicer.open_in_slicer(db, cfg, reg, product_id, slicer=body.slicer, printer_id=body.printer_id, machine_profile_id=body.machine_profile_id,
                                     process_profile_id=body.process_profile_id, reference_variant_id=body.reference_variant_id,
                                     exclude_object_ids=body.exclude_object_ids, launch=body.launch)
    db.commit()
    return jsonable(out)


@router.post("/api/assisted/products/{product_id}/import-sliced", status_code=201)
def import_sliced(product_id: int, body: ImportSlicedIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config),
                  reg: FormatRegistry = Depends(get_registry)) -> dict[str, Any]:
    """Read a sliced 3MF the owner exported from their slicer and record its statistics as a result (D57)."""
    out = open_slicer.import_sliced(db, cfg, reg, product_id, path=body.path, slicer=body.slicer, printer_id=body.printer_id,
                                    reference_variant_id=body.reference_variant_id, exclude_object_ids=body.exclude_object_ids)
    db.commit()
    return jsonable(out)


@router.get("/api/assisted/products/{product_id}/slice-results")
def slice_results(product_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    return jsonable(slice_svc.results(db, product_id))


@router.post("/api/assisted/products/{product_id}/variant-costs")
def variant_costs(product_id: int, body: VariantCostsIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
    out = slice_svc.variant_costs(db, cfg, product_id, body.statistics_id, units=body.units, variant_ids=body.variant_ids, record=body.record)
    if body.record:
        db.commit()
    return jsonable(out)


class DetectJointsIn(BaseModel):
    object_ids: list[int] | None = None


class JointPatch(BaseModel):
    status: str | None = Field(None, pattern="^(candidate|confirmed|rejected)$")
    owner_kind: str | None = Field(None, pattern="^(revolute|spherical|contact)$")
    clear_owner_kind: bool = False
    notes: str | None = Field(None, max_length=2000)
    limit_min_deg: float | None = Field(None, description="owner-set range of motion in degrees (rest pose = 0); a ball joint applies it to each angle")
    limit_max_deg: float | None = None
    clear_limits: bool = False
    assembly: str | None = Field(None, pattern="^(printed|aligned)$", description="between two separate objects only: keep the socket piece's printed orientation, or turn it so the socket mouth faces the ball's stem")


@router.get("/api/products/{product_id}/joints")
def get_joints(product_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    return jsonable(joint_svc.list_joints(db, product_id))


@router.post("/api/products/{product_id}/joints/detect")
def detect_joints(product_id: int, body: DetectJointsIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config),
                  reg: FormatRegistry = Depends(get_registry)) -> dict[str, Any]:
    out = joint_svc.detect(db, cfg, reg, product_id, object_ids=body.object_ids)
    record_audit(db, actor_type="user", action="product_model.joints.detect", resource_type="product", resource_id=product_id,
                 operation={"object_ids": body.object_ids}, result={"found": out["found"]})
    db.commit()
    return jsonable(out)


@router.patch("/api/joints/{joint_id}")
def patch_joint(joint_id: int, body: JointPatch, db: Session = Depends(get_db)) -> dict[str, Any]:
    j = joint_svc.decide(db, joint_id, status=body.status, owner_kind=body.owner_kind, clear_owner_kind=body.clear_owner_kind, notes=body.notes,
                         limit_min_deg=body.limit_min_deg, limit_max_deg=body.limit_max_deg, clear_limits=body.clear_limits, assembly=body.assembly)
    record_audit(db, actor_type="user", action="product_model.joints.decide", resource_type="product_joint", resource_id=joint_id,
                 operation=body.model_dump(exclude_none=True))
    db.commit()
    return jsonable(joint_svc.joint_dict(j, overlay=True))


class JointsConfirmIn(BaseModel):
    confirmed_ids: list[int] = Field(default_factory=list)
    reject_unselected: bool = True


@router.post("/api/products/{product_id}/joints/confirm-selection")
def confirm_joint_selection(product_id: int, body: JointsConfirmIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    data = joint_svc.list_joints(db, product_id)
    confirmed = set(int(i) for i in body.confirmed_ids)
    changed = {"confirmed": [], "rejected": []}
    for j in data.get("joints", []):
        jid = int(j["id"])
        if jid in confirmed:
            if j["status"] != "confirmed":
                joint_svc.decide(db, jid, status="confirmed")
                changed["confirmed"].append(jid)
        elif body.reject_unselected and j["status"] == "candidate":
            joint_svc.decide(db, jid, status="rejected")
            changed["rejected"].append(jid)
    record_audit(db, actor_type="user", action="product_model.joints.confirm_selection", resource_type="product", resource_id=product_id,
                 operation=body.model_dump())
    db.commit()
    return {"ok": True, **changed, "counts": joint_svc.list_joints(db, product_id).get("counts", {})}


class PoseIn(BaseModel):
    object_id: int
    root_part: int | None = None
    values: dict[int, float | list[float]] = Field(default_factory=dict, description="joint id -> angle in degrees (hinge) or [x, y, z] degrees (ball)")


@router.get("/api/products/{product_id}/kinematics")
def get_kinematics(product_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    return jsonable(joint_svc.kinematic_summary(db, product_id))


@router.post("/api/products/{product_id}/kinematics/pose")
def pose_kinematics(product_id: int, body: PoseIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    return jsonable(joint_svc.pose_object(db, product_id, body.object_id, root_part=body.root_part, values=body.values))


class PoseBetweenIn(BaseModel):
    joint_id: int
    angles: list[float] | None = Field(None, description="[x, y, z] degrees about the ball centre, in the plate's fixed axes; omitted = just assembled")
    assembly: str | None = Field(None, pattern="^(printed|aligned)$", description="try this assembly without saving it")


@router.post("/api/products/{product_id}/kinematics/pose-between")
def pose_between(product_id: int, body: PoseBetweenIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    return jsonable(joint_svc.pose_between(db, product_id, body.joint_id, angles=body.angles, mode=body.assembly))


class SavePoseIn(BaseModel):
    object_id: int
    name: str = Field(min_length=1, max_length=120)
    root_part: int | None = None
    values: dict[int, float | list[float]] = Field(default_factory=dict)


@router.get("/api/products/{product_id}/poses")
def get_poses(product_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    return jsonable(joint_svc.list_poses(db, product_id))


@router.put("/api/products/{product_id}/poses")
def put_pose(product_id: int, body: SavePoseIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    out = joint_svc.save_pose(db, product_id, body.object_id, body.name, root_part=body.root_part, values=body.values)
    record_audit(db, actor_type="user", action="product_model.pose.save", resource_type="product", resource_id=product_id,
                 operation={"object_id": body.object_id, "name": body.name})
    db.commit()
    return jsonable(out)


@router.delete("/api/poses/{pose_id}")
def remove_pose(pose_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    pid = joint_svc.delete_pose(db, pose_id)
    record_audit(db, actor_type="user", action="product_model.pose.delete", resource_type="product_pose", resource_id=pose_id)
    db.commit()
    return jsonable(joint_svc.list_poses(db, pid))


@router.post("/api/assisted/profiles/{profile_id}/override", status_code=201)
def profile_override(profile_id: int, body: OverrideIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
    row = review_svc.create_override(db, cfg, profile_id, body.changes, body.name)
    db.commit()
    return jsonable({**profile_dict(row), "message": "A new profile (a copy with your changes) was registered. The original file was not touched."})


# ---------------------------------------------------------------------------------------------------- render scene, part 1 (0.31.0, D62)

class SceneBuildIn(BaseModel):
    variant_id: int | None = None          # whose filaments colour the scene; none = each slot's placeholder filament
    replace: bool = False                  # needed when a scene already exists (it is kept as scene.previous.blend)


@router.get("/api/products/{product_id}/render-scene")
def get_render_scene(product_id: int, request: Request, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
    """The built scene (what is in it, whether it is older than the model) and the state of a build in progress."""
    b = request.app.state.scene_builder.status()
    return {"scene": jsonable(scene_builder.status_of(db, cfg, product_id)), "build": b if b.get("product_id") == product_id else {"state": "idle"}}


@router.post("/api/products/{product_id}/render-scene/build", status_code=202)
def build_render_scene(product_id: int, body: SceneBuildIn, request: Request, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
    scene_builder.blender_exe(cfg)                                   # fail at once, in plain words, if Blender is not found
    started = request.app.state.scene_builder.start(product_id, body.variant_id, body.replace)
    if not started:
        raise InvalidOperationError("a scene is already being built; wait for it to finish")
    record_audit(db, actor_type="user", action="render_scene.build", resource_type="product", resource_id=product_id, operation={"variant_id": body.variant_id, "replace": body.replace})
    db.commit()
    return {"started": True}


@router.post("/api/products/{product_id}/render-scene/open")
def open_render_scene(product_id: int, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
    out = scene_builder.open_in_blender(cfg, product_id)
    record_audit(db, actor_type="user", action="render_scene.open", resource_type="product", resource_id=product_id)
    db.commit()
    return out


# ---------------------------------------------------------------------------------------------------- render scene, part 2 (0.32.0, D63)

class ReadBackIn(BaseModel):
    pose_name: str | None = Field(None, max_length=120)    # also save the joints' current values in the scene as a pose with this name


class RenderIn(BaseModel):
    variant_ids: list[int] = Field(default_factory=list, max_length=40)     # none = the slots' placeholder filaments
    camera_id: int | None = None                                           # none = Forge's automatic three-quarter view
    pose: str | None = Field(None, max_length=120)
    width: int | None = Field(None, ge=64, le=8192)
    height: int | None = Field(None, ge=64, le=8192)
    samples: int | None = Field(None, ge=1, le=4096)
    background: str = "white"                                              # white or transparent
    printed_look: bool = False                                             # layer lines from the product's latest slice (0.33.0)
    printed_look_strength: float | None = Field(None, gt=0, le=5)


def _start(request: Request, ok: bool) -> dict[str, Any]:
    if not ok:
        raise InvalidOperationError("Blender is busy with another job for this product; wait for it to finish")
    return {"started": True}


@router.get("/api/blender-addon")
def download_blender_addon() -> FileResponse:
    """The Forge Bridge add-on for Blender (D89): install it from Blender's Preferences > Add-ons > Install from Disk."""
    from pathlib import Path
    return FileResponse(Path(__file__).resolve().parents[2] / "services" / "render" / "blender_addon" / "forge_bridge.py", media_type="text/x-python",
                        filename="forge_bridge.py")


@router.get("/api/products/{product_id}/renders")
def get_renders(product_id: int, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
    return jsonable(render_svc.overview(db, cfg, product_id))


@router.post("/api/products/{product_id}/render-scene/read-back", status_code=202)
def read_back_scene(product_id: int, body: ReadBackIn, request: Request, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
    scene_builder.blender_exe(cfg)
    out = _start(request, request.app.state.scene_builder.start_readback(product_id, body.pose_name))
    record_audit(db, actor_type="user", action="render_scene.read_back", resource_type="product", resource_id=product_id, operation={"pose_name": body.pose_name})
    db.commit()
    return out


@router.post("/api/products/{product_id}/renders", status_code=202)
def start_renders(product_id: int, body: RenderIn, request: Request, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
    scene_builder.blender_exe(cfg)
    out = _start(request, request.app.state.scene_builder.start_render(product_id, body.model_dump()))
    record_audit(db, actor_type="user", action="render.start", resource_type="product", resource_id=product_id,
                 operation={"variants": body.variant_ids, "camera_id": body.camera_id, "pose": body.pose})
    db.commit()
    return out


@router.get("/api/products/{product_id}/renders/{filename}")
def get_render_image(product_id: int, filename: str, cfg: AppConfig = Depends(get_config)) -> FileResponse:
    return FileResponse(render_svc.render_path(cfg, product_id, filename), media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@router.delete("/api/products/{product_id}/renders/{filename}")
def delete_render_image(product_id: int, filename: str, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
    render_svc.delete_render(cfg, product_id, filename)
    record_audit(db, actor_type="user", action="render.delete", resource_type="product", resource_id=product_id, operation={"file": filename})
    db.commit()
    return {"deleted": filename}
