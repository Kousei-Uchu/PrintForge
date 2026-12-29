"""Read back the cameras the owner set up in Blender (0.32.0, D63).

Forge opens the saved scene read-only in a second Blender run (the owner can have Blender open at the same time; what Forge reads is what was last
SAVED in the .blend, so save in Blender first). Cameras are stored by name (read again = replaced)."""
from __future__ import annotations

import json
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.product_model import ProductCamera, ProductModel
from app.services.render import builder, scene_spec

SCRIPT = builder.SCRIPT.parent / "read_scene.py"


def camera_dict(c: ProductCamera) -> dict[str, Any]:
    return {"id": c.id, "name": c.name, "kind": c.kind, "lens_mm": c.lens_mm, "sensor_mm": c.sensor_mm, "ortho_scale": c.ortho_scale, "location": c.location_json,
            "quaternion": c.quaternion_json, "resolution_x": c.resolution_x, "resolution_y": c.resolution_y, "source": c.source,
            "updated_at": c.updated_at.isoformat() if c.updated_at else None}


def list_cameras(s: Session, product_id: int) -> list[dict[str, Any]]:
    m = s.scalar(select(ProductModel).where(ProductModel.product_id == product_id))
    if m is None:
        return []
    return [camera_dict(c) for c in s.scalars(select(ProductCamera).where(ProductCamera.product_model_id == m.id).order_by(ProductCamera.name))]


def read_back(s: Session, cfg: AppConfig, product_id: int, *, progress: Callable[[str], None] | None = None) -> dict[str, Any]:
    say = progress or (lambda _m: None)
    m = s.scalar(select(ProductModel).where(ProductModel.product_id == product_id))
    if m is None:
        raise InvalidOperationError("this product has no saved model yet")
    manifest = builder.read_manifest(cfg, product_id)
    blend = scene_spec.scene_dir(cfg, product_id) / "scene.blend"
    if manifest is None or not blend.is_file():
        raise NotFoundError("there is no built scene for this product yet; build it first")
    exe = builder.blender_exe(cfg)
    work = scene_spec.scene_dir(cfg, product_id) / "work"
    work.mkdir(exist_ok=True)
    spec_file = work / "read_spec.json"
    spec_file.write_text(json.dumps({"blend": str(blend)}), encoding="utf-8")
    say("Blender is reading the scene")
    try:
        result = builder.run_blender(exe, spec_file, work / "read.log", 300, script=SCRIPT)
    finally:
        for f in (spec_file,):
            f.unlink(missing_ok=True)
    warnings = list(result.get("warnings", []))

    seen = {c["name"] for c in result["cameras"]}
    stored = 0
    for c in result["cameras"]:
        row = s.scalar(select(ProductCamera).where(ProductCamera.product_model_id == m.id, ProductCamera.name == c["name"]))
        if row is None:
            row = ProductCamera(product_model_id=m.id, name=c["name"][:120])
            s.add(row)
        row.kind, row.lens_mm, row.sensor_mm, row.ortho_scale = c["kind"], c["lens_mm"], c["sensor_mm"], c["ortho_scale"]
        row.location_json, row.quaternion_json = c["location"], c["quaternion"]
        row.resolution_x, row.resolution_y, row.source = c["resolution_x"], c["resolution_y"], "blender"
        stored += 1
    gone = [c.name for c in s.scalars(select(ProductCamera).where(ProductCamera.product_model_id == m.id)) if c.name not in seen]
    if gone:
        warnings.append("cameras saved earlier that are not in the scene any more were kept: " + ", ".join(sorted(gone)))
    if not result["cameras"]:
        warnings.append("the scene has no camera; add one in Blender (Add > Camera), place it, and save")

    return {"cameras": [c["name"] for c in result["cameras"]], "cameras_stored": stored, "blender": result.get("blender"), "warnings": warnings}
