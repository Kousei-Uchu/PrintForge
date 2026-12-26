from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.dependencies import get_config, get_db
from app.core.config import AppConfig
from app.services import settings_store as store

router = APIRouter(prefix="/api", tags=["settings"])


class SectionIn(BaseModel):
    values: dict[str, Any]


@router.get("/settings")
def read_settings(config: AppConfig = Depends(get_config), db: Session = Depends(get_db)) -> dict:
    """Effective configuration, which parts can be edited here, and which values currently come from the UI."""
    return {"source": config.source_path, "config": config.model_dump(mode="json"),
            "editable": {k: sorted(v) for k, v in store.EDITABLE.items()}, "overrides": store.load_overrides(db),
            "note": "Folders Forge may read/write, slicer programs and Shopify credentials are set in config.yaml / .env, not here."}


@router.put("/settings/{section}")
def update_settings(section: str, body: SectionIn, config: AppConfig = Depends(get_config), db: Session = Depends(get_db)) -> dict:
    store.update_section(config, db, section, body.values)
    db.commit()
    return {"section": section, "values": getattr(config, section).model_dump(mode="json"), "overrides": store.load_overrides(db)[section]}


@router.delete("/settings/{section}")
def reset_settings(section: str, request: Request, config: AppConfig = Depends(get_config), db: Session = Depends(get_db)) -> dict:
    store.reset_section(config, db, request.app.state.base_settings, section)
    db.commit()
    return {"section": section, "values": getattr(config, section).model_dump(mode="json")}
