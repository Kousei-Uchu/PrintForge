"""Render pictures from JointLab's exported scenes."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.dependencies import get_config, get_db
from app.core.config import AppConfig
from app.models.audit_log import record_audit
from app.services.render import jointlab_render

router = APIRouter(tags=["jointlab"])


class SceneRenderIn(BaseModel):
    scene: str = Field(max_length=2_000_000)
    glb_base64: str
    samples: int = Field(128, ge=1, le=4096)
    name: str = Field("scene", max_length=200)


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
