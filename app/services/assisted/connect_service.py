"""Ball-and-socket connections chosen in Assisted mode (D74): run `connect_joints` on the model's file, keep what it found.

The result says how the separate pieces sit when assembled. It feeds the preview and the Blender scene ONLY. Slicing, the plate Forge writes and the saved
layer heights keep using each object's original place and orientation in the file."""
from __future__ import annotations

import logging
import os
import tempfile
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.asset import Asset
from app.models.product_model import ProductConnection, ProductModel
from app.services.asset_indexer.formats import FormatRegistry
from app.services.assisted import kinematics
from app.services.vision.images import open_asset

log = logging.getLogger("forge.connect")


def _model(s: Session, product_id: int) -> ProductModel:
    m = s.scalar(select(ProductModel).where(ProductModel.product_id == product_id))
    if m is None or m.asset_id is None:
        raise NotFoundError("this product has no saved model file yet; choose the file and save the model first")
    return m


def _ids(raw: Any, name: str) -> list[str]:
    if isinstance(raw, (str, int)):
        raw = [raw]
    out = [str(x).strip() for x in (raw or []) if str(x).strip()]
    if not out:
        raise InvalidOperationError(f"choose at least one {name}")
    return out


def solve(s: Session, cfg: AppConfig, registry: FormatRegistry, product_id: int, *, body_ids: Any, appendage_ids: Any, plate: int = 1,
          radius_tolerance: float = 0.8, match_facing: bool = True, twist_deg: float = 0.0, limb_mode: str = "auto") -> dict[str, Any]:
    """Run connect_joints on the product model's file. Nothing is saved. {"found": False, "reason"} when no ball and socket fit between the two sets."""
    from app.services.assisted import connect_joints as cj
    m = _model(s, product_id)
    a = s.get(Asset, m.asset_id)
    if a is None or a.availability_status != "available":
        raise InvalidOperationError("the model's file is not available; scan again or choose the file again")
    if (a.extension or "").lower().lstrip(".") != "3mf":
        raise InvalidOperationError("connecting pieces needs a 3MF file (a 3MF keeps each object and part separate)")
    body, app_ids = _ids(body_ids, "body object"), _ids(appendage_ids, "appendage object")
    if set(body) & set(app_ids):
        raise InvalidOperationError("a piece cannot be both the body and the appendage")
    stream = None
    tmp = tempfile.NamedTemporaryFile(suffix=".3mf", delete=False)
    try:
        stream, _size = open_asset(cfg, registry, a)
        while chunk := stream.read(1 << 20):
            tmp.write(chunk)
        tmp.close()
        try:
            res = cj.connect_joints(tmp.name, None, body_ids=body, appendage_ids=app_ids, include_pivot=True, return_result=True, plate=int(plate),
                                    radius_tolerance=float(radius_tolerance), match_facing=bool(match_facing), dedupe=False, twist_deg=float(twist_deg), limb_mode=limb_mode)
        except (ValueError, KeyError) as exc:
            raise InvalidOperationError(str(exc)) from exc
    finally:
        if stream is not None:
            stream.close()
        tmp.close()
        os.unlink(tmp.name)
    if res is None:
        return {"found": False, "reason": "no ball and socket pair fits between those pieces within the radius tolerance; try the other pieces or a larger tolerance",
                "body_ids": body, "appendage_ids": app_ids, "plate": int(plate)}
    res["moved_ids"] = [res["appendage"]["id"]] + [x["id"] for x in res.get("moved_with", [])]
    res["viewer_matrix"] = kinematics.matrix12(np.asarray(res["world_transform"], float))
    res["whole_objects_only"] = all("/" not in i for i in [*body, *app_ids])
    return {"found": True, "result": res, "body_ids": body, "appendage_ids": app_ids, "plate": int(plate),
            "params": {"radius_tolerance": float(radius_tolerance), "match_facing": bool(match_facing), "twist_deg": float(twist_deg), "limb_mode": limb_mode}, "asset_sha256": a.sha256}


def save(s: Session, product_id: int, solved: dict[str, Any], name: str | None) -> ProductConnection:
    m = _model(s, product_id)
    n = s.query(ProductConnection).filter_by(product_model_id=m.id).count() + 1
    row = ProductConnection(product_model_id=m.id, name=(name or "").strip()[:120] or f"Connection {n}", plate=solved["plate"], body_ids_json=solved["body_ids"],
                            appendage_ids_json=solved["appendage_ids"], params_json=solved["params"], result_json=solved["result"], asset_sha256=solved.get("asset_sha256"))
    s.add(row)
    s.flush()
    return row


def as_dict(c: ProductConnection, current_sha: str | None = None) -> dict[str, Any]:
    r = c.result_json or {}
    return {"id": c.id, "name": c.name, "plate": c.plate, "body_ids": c.body_ids_json, "appendage_ids": c.appendage_ids_json, "params": c.params_json,
            "body": r.get("body"), "appendage": (r.get("appendage") or {}).get("id"), "moved_ids": r.get("moved_ids", []), "joint": r.get("joint"),
            "viewer_matrix": r.get("viewer_matrix"), "whole_objects_only": r.get("whole_objects_only", True),
            "stale": bool(c.asset_sha256 and current_sha and c.asset_sha256 != current_sha), "created_at": c.created_at}


def list_connections(s: Session, product_id: int) -> list[dict[str, Any]]:
    m = s.scalar(select(ProductModel).where(ProductModel.product_id == product_id))
    if m is None:
        return []
    asset = s.get(Asset, m.asset_id) if m.asset_id else None
    sha = asset.sha256 if asset else None
    return [as_dict(c, sha) for c in s.scalars(select(ProductConnection).where(ProductConnection.product_model_id == m.id).order_by(ProductConnection.id))]


def delete(s: Session, connection_id: int) -> None:
    c = s.get(ProductConnection, connection_id)
    if c is None:
        raise NotFoundError("no such connection")
    s.delete(c)


def scene_links(s: Session, product_id: int) -> list[dict[str, Any]]:
    """Current connections that can be built into the render scene: whole objects only, file unchanged. Each carries the 4x4 poses it needs."""
    m = s.scalar(select(ProductModel).where(ProductModel.product_id == product_id))
    if m is None:
        return []
    out = []
    for c in s.scalars(select(ProductConnection).where(ProductConnection.product_model_id == m.id).order_by(ProductConnection.id)):
        r = c.result_json or {}
        if not r.get("whole_objects_only", True) or not r.get("poses_before") or not r.get("world_transform"):
            continue
        if c.asset_sha256 and m.asset_sha256 and c.asset_sha256 != m.asset_sha256:
            continue
        out.append({"id": c.id, "name": c.name, "body": r["body"], "moved": r["moved_ids"], "M": r["world_transform"], "poses": r["poses_before"], "joint": r.get("joint")})
    return out
