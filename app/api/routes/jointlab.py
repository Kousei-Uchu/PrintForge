"""Render pictures from JointLab's exported scenes."""
from __future__ import annotations

import base64
import re
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.dependencies import get_config, get_db
from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError, NotFoundError, PermissionDeniedError
from app.models.audit_log import record_audit
from app.services import jointlab, required_apps
from app.services.assisted import service as assisted
from app.services.jointlab import product
from app.services.render import jointlab_render

router = APIRouter(tags=["jointlab"])


class SceneRenderIn(BaseModel):
    scene: str = Field(max_length=2_000_000)
    glb_base64: str
    samples: int = Field(128, ge=1, le=4096)
    name: str = Field("scene", max_length=200)


@router.get("/api/jointlab/products/{product_id}/variant-colours")
def variant_colours(product_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    """What JointLab needs to show a variant's filament colours: the same swaps the variant's render uses."""
    variants, warnings = product.variant_colours(assisted.model_dict(db, product_id))
    return {"variants": [{"title": title, "swaps": swaps} for title, swaps in variants if title], "warnings": warnings}


@router.get("/api/jointlab/renders")
def list_renders(cfg: AppConfig = Depends(get_config)) -> list[dict[str, Any]]:
    return jointlab_render.listing(cfg)


@router.post("/api/jointlab/renders", status_code=202)
def start_render(body: SceneRenderIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict[str, str]:
    render_id = jointlab_render.start(cfg, body.scene, body.glb_base64, body.samples, body.name)
    record_audit(db, actor_type="user", action="jointlab.render", resource_type="jointlab_scene", operation={"id": render_id, "name": body.name})
    db.commit()
    return {"id": render_id}


@router.get("/api/jointlab/renders/{render_id}/image")
def get_image(render_id: str, cfg: AppConfig = Depends(get_config)) -> FileResponse:
    return FileResponse(jointlab_render.image(cfg, render_id), media_type="image/png")


class FolderRenderIn(BaseModel):
    samples: int = Field(128, ge=1, le=4096)


class InstallIn(BaseModel):
    confirm: bool


@router.get("/api/jointlab/app")
def jointlab_app(cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
    return jointlab.ensure(cfg)


@router.get("/api/jointlab/scenes")
def list_scenes(cfg: AppConfig = Depends(get_config)) -> list[str]:
    """Scenes exported from the built-in posing view, newest first."""
    folders = [f.parent for f in (jointlab.home(cfg) / "scenes").glob("*/scene.json")]
    return [f.name for f in sorted(folders, key=lambda f: f.stat().st_mtime, reverse=True)][:30]


@router.post("/api/jointlab/scenes/{name}/render", status_code=202)
def render_scene(name: str, body: FolderRenderIn, db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> dict[str, str]:
    folder = jointlab.home(cfg) / "scenes" / name
    if not re.fullmatch(r"[^/\\]+", name) or name.startswith(".") or not (folder / "scene.json").is_file():
        raise NotFoundError("that scene does not exist")
    glb = base64.b64encode((folder / "model.glb").read_bytes()).decode()
    return start_render(SceneRenderIn(scene=(folder / "scene.json").read_text(encoding="utf-8"), glb_base64=glb, samples=body.samples, name=name), db, cfg)


@router.get("/api/apps")
def apps(cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
    return required_apps.status(cfg)


@router.post("/api/apps/{key}/install", status_code=202)
def install_app(key: str, body: InstallIn, request: Request, db: Session = Depends(get_db),
                cfg: AppConfig = Depends(get_config)) -> dict[str, bool]:
    origin = request.headers.get("origin")
    if origin and origin.split("://", 1)[-1] != request.headers.get("host"):
        raise PermissionDeniedError("installs can only be started from Forge's own page")
    if not body.confirm:
        raise InvalidOperationError("the install was not confirmed")
    required_apps.install(key, cfg)
    record_audit(db, actor_type="user", action="app.install", resource_type="application", operation={"key": key})
    db.commit()
    return {"started": True}
