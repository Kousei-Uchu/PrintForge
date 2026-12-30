"""Products whose posing was skipped, kept for a second pass."""
from __future__ import annotations

import json
import threading

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.dependencies import get_config, get_db
from app.core.config import AppConfig
from app.models.product import Product

router = APIRouter()
_lock = threading.Lock()


class LaterIn(BaseModel):
    later: bool


def _read(cfg: AppConfig) -> list[int]:
    try:
        return json.loads((cfg.data_dir / "posing_later.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


@router.get("/api/flow/later")
def waiting(db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> list[dict]:
    products = [db.get(Product, i) for i in _read(cfg)]
    return [{"id": p.id, "title": p.title} for p in products if p is not None]


@router.put("/api/flow/later/{product_id}")
def mark(product_id: int, body: LaterIn, cfg: AppConfig = Depends(get_config)) -> dict[str, bool]:
    with _lock:
        ids = [i for i in _read(cfg) if i != product_id] + ([product_id] if body.later else [])
        (cfg.data_dir / "posing_later.json").write_text(json.dumps(ids), encoding="utf-8")
    return {"later": body.later}
