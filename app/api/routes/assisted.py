"""Assisted mode (milestone 3, first slice): file picker, scene for the 3D viewer, product model, colour slots, variant colours."""
from __future__ import annotations

import base64
import json
import re
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi import Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.dependencies import get_config, get_db, get_registry
from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.audit_log import record_audit
from app.services.asset_indexer.formats import FormatRegistry
from app.services.assisted import open_slicer
from app.services.assisted import project as project_svc
from app.services.library.usage import touch_opened
from app.services.assisted import queue as queue_svc
from app.services.assisted import review as review_svc
from app.services.render import builder as scene_builder
from app.services.render import renders as render_svc
from app.services.render import scene_io
from app.services.assisted import service as svc
from app.services.assisted import slicing as slice_svc
from app.services import jointlab
from app.api.routes import variant_sources
from app.services.jointlab import product as jointlab_product
from app.services.render import jointlab_render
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


class MergeIn(BaseModel):
    asset_ids: list[int] = Field(min_length=1, max_length=20)
    slicer: str = "bambu_studio"
    launch: bool = True


@router.post("/api/assisted/products/{product_id}/project", status_code=201)
def combine_project(product_id: int, body: MergeIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config),
                    reg: FormatRegistry = Depends(get_registry)) -> dict[str, Any]:
    """Combine the chosen 3MF files into one project and open it in the slicer."""
    out = project_svc.combine(db, cfg, reg, product_id, body.asset_ids, slicer=body.slicer, launch=body.launch)
    db.commit()
    return jsonable(out)


@router.get("/api/assisted/products/{product_id}/project")
def project_state(product_id: int, request: Request, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config),
                  reg: FormatRegistry = Depends(get_registry)) -> dict[str, Any]:
    """Whether that project has been saved in the slicer; once it has, it is in the library."""
    return jsonable(project_svc.status(db, cfg, reg, request.app.state.session_factory, product_id))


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
    pass


class RenderIn(BaseModel):
    variant_ids: list[int] = Field(default_factory=list, max_length=40)     # none = the slots' placeholder filaments
    camera_id: int | None = None                                           # none = Forge's automatic three-quarter view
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
    out = _start(request, request.app.state.scene_builder.start_readback(product_id))
    record_audit(db, actor_type="user", action="render_scene.read_back", resource_type="product", resource_id=product_id)
    db.commit()
    return out


@router.post("/api/products/{product_id}/renders", status_code=202)
def start_renders(product_id: int, body: RenderIn, request: Request, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
    scene_builder.blender_exe(cfg)
    out = _start(request, request.app.state.scene_builder.start_render(product_id, body.model_dump()))
    record_audit(db, actor_type="user", action="render.start", resource_type="product", resource_id=product_id,
                 operation={"variants": body.variant_ids, "camera_id": body.camera_id})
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


class PoseIn(BaseModel):
    asset_id: int
    plate: int = Field(0, ge=0, le=100)


def _product_prints(db: Session, cfg: AppConfig, product_id: int) -> tuple[dict, list[dict], int | None]:
    model = svc.model_dict(db, product_id)
    asset = (((model.get("model") or {}).get("asset")) or {}).get("asset_id")
    return model, jointlab_product.prints(model.get("variants") or [], variant_sources.read(cfg), asset), asset


@router.post("/api/assisted/products/{product_id}/jointlab")
def send_to_jointlab(product_id: int, body: PoseIn, request: Request, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config),
                     reg: FormatRegistry = Depends(get_registry)) -> dict[str, str]:
    _, _, own = _product_prints(db, cfg, product_id)
    key = jointlab_product.print_key(body.model_dump(), own)
    return {"url": jointlab_product.send(db, cfg, reg, product_id, body.asset_id, request.url.port, key, body.plate)}


@router.get("/api/assisted/products/{product_id}/jointlab/prints")
def jointlab_prints(product_id: int, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> list[dict]:
    """What there is to pose: one entry for each file or plate, with its variants and poses."""
    _, found, _ = _product_prints(db, cfg, product_id)
    made = jointlab_product.pose_prints(cfg, product_id)
    return [p | {"poses": [n for n, key in made.items() if key == p["key"]]} for p in found]


@router.get("/api/assisted/products/{product_id}/jointlab/scenes")
def jointlab_scenes(product_id: int, cfg: AppConfig = Depends(get_config)) -> list[str]:
    return jointlab_product.scenes(cfg, product_id)


class PictureIn(BaseModel):
    samples: int = Field(128, ge=1, le=4096)
    preview: bool = False          # only the first variant, to check the pose


def _print_variants(db: Session, cfg: AppConfig, product_id: int) -> tuple[dict[str, list], list[str]]:
    """For each print, the (title, colour swaps) of the variants made from it."""
    model, _, own = _product_prints(db, cfg, product_id)
    colours, warnings = jointlab_product.variant_colours(model)
    sources, rows, out = variant_sources.read(cfg), model.get("variants") or [{"id": None}], {}
    for row, colour in zip(rows, colours):
        out.setdefault(jointlab_product.print_key(sources.get(str(row["id"])), own), []).append(colour)
    return out, warnings


def _render(db: Session, cfg: AppConfig, product_id: int, names: list[str], body: PictureIn) -> dict[str, Any]:
    by_print, warnings = _print_variants(db, cfg, product_id)
    made, pictures = jointlab_product.pose_prints(cfg, product_id), 0
    for name in names:
        scene, glb = jointlab_product.read_pose(cfg, product_id, name)
        variants = by_print.get(made.get(name, ""), [])
        if not variants:
            warnings.append("A pose was skipped: no variant is printed from the file or plate it was made with.")
        for title, swaps in variants[:1] if body.preview else variants:
            jointlab_render.start(cfg, json.dumps(scene | {"recolour": swaps}), base64.b64encode(glb).decode(), body.samples,
                                  f"{name}|{title}"[:200])
            pictures += 1
    record_audit(db, actor_type="user", action="jointlab.render", resource_type="product", resource_id=product_id,
                 operation={"poses": names, "pictures": pictures, "preview": body.preview})
    db.commit()
    return {"warnings": warnings}


@router.post("/api/assisted/products/{product_id}/jointlab/scenes/{name}/render", status_code=202)
def render_variants(product_id: int, name: str, body: PictureIn, db: Session = Depends(get_db),
                    cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
    """One picture of this pose for every variant, each in its own filament colours. Blender runs one at a time."""
    return _render(db, cfg, product_id, [name], body)


@router.post("/api/assisted/products/{product_id}/jointlab/render-all", status_code=202)
def render_all(product_id: int, body: PictureIn, db: Session = Depends(get_db),
               cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
    """Every pose in the product's pose file, for every variant."""
    return _render(db, cfg, product_id, jointlab_product.scenes(cfg, product_id)[::-1], body)


class PreviewSceneIn(BaseModel):
    scene: str = Field(max_length=2_000_000)
    glb_base64: str
    variant: str | None = None     # a variant's title, "" for the file's own colours, nothing for the first variant


class SizeSceneIn(BaseModel):
    scene: str = Field(max_length=2_000_000)
    glb_base64: str
    titles: str = Field(max_length=150)     # the variants this size belongs to


@router.post("/api/size-renders/{product_id}", status_code=202)
def render_size(product_id: int, body: SizeSceneIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict[str, str]:
    """A Blender picture of one size, in the colours of the first variant printed that way."""
    try:
        scene = json.loads(body.scene)
        source = re.fullmatch(jointlab_product.SOURCE, scene["model"]["source"])
        assert int(source[1]) == product_id and "size" in scene
    except (ValueError, KeyError, TypeError, AssertionError) as exc:
        raise InvalidOperationError("this is not a size scene of this product") from exc
    by_print, _ = _print_variants(db, cfg, product_id)
    swaps = (by_print.get(source[2] or "") or [("", [])])[0][1]
    return {"id": jointlab_render.start(cfg, json.dumps(scene | {"recolour": swaps}), body.glb_base64, 64,
                                        f"size p{product_id}|{body.titles}")}


@router.post("/api/jointlab/preview", status_code=202)
def preview_pose(body: PreviewSceneIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict[str, str]:
    """A quick picture of the pose on screen in JointLab, in the colours picked there. The pose is not saved."""
    try:
        scene = json.loads(body.scene)
        source = re.fullmatch(jointlab_product.SOURCE, scene["model"]["source"])
        product_id, key = int(source[1]), source[2] or ""
    except (ValueError, KeyError, TypeError) as exc:
        raise InvalidOperationError("this scene is not from one of Forge's products") from exc
    by_print, _ = _print_variants(db, cfg, product_id)
    variants = [v for found in by_print.values() for v in found]
    if body.variant == "":
        title, swaps = "file colours", []
    else:
        found = (by_print.get(key) or variants)[0] if body.variant is None else next((v for v in variants if v[0] == body.variant), None)
        if found is None:
            raise InvalidOperationError("that variant is no longer on this product; pick the colours again")
        title, swaps = found
    render_id = jointlab_render.start(cfg, json.dumps(scene | {"recolour": swaps}), body.glb_base64, 32,
                                      f"preview of product {product_id}|{title}"[:200], first=True)
    return {"id": render_id}


@router.delete("/api/assisted/products/{product_id}/jointlab/scenes/{name}")
def remove_pose(product_id: int, name: str, cfg: AppConfig = Depends(get_config)) -> dict[str, bool]:
    jointlab_product.remove_pose(cfg, product_id, name)
    return {"ok": True}


@router.get("/api/assisted/products/{product_id}/jointlab/pose-file")
def download_pose_file(product_id: int, cfg: AppConfig = Depends(get_config)) -> FileResponse:
    jointlab_product.scenes(cfg, product_id)
    path = jointlab_product.pose_file(cfg, product_id)
    if not path.is_file():
        raise NotFoundError("this product has no poses yet")
    return FileResponse(path, filename=path.name, media_type="application/zip")
