"""Remember which files the owner has actually opened in Forge (D60): scripts can filter on 'never opened'."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models.asset import Asset


def touch_opened(s: Session, asset_id: int | None) -> None:
    """Count one opening of an asset (viewing its details or scene, opening it in a slicer, slicing it). Never raises; the caller commits."""
    if not asset_id:
        return
    try:
        s.execute(update(Asset).where(Asset.id == asset_id).values(open_count=Asset.open_count + 1, last_opened_at=datetime.now(timezone.utc)))
    except Exception:           # tracking must never break the action it is attached to
        pass
