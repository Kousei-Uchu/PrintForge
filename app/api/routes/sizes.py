"""Size pictures: a product's measured drawings, one for each distinct size."""
from __future__ import annotations

import base64
import binascii
import json
import threading

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.api.dependencies import get_config
from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError, NotFoundError

router = APIRouter()
_lock = threading.Lock()


class PicturesIn(BaseModel):
    pictures: list[str] = Field(max_length=100)     # PNG data addresses


@router.put("/api/sizes/{product_id}")
def save(product_id: int, body: PicturesIn, cfg: AppConfig = Depends(get_config)) -> dict[str, int]:
    try:
        images = [base64.b64decode(p.split(",", 1)[1], validate=True) for p in body.pictures]
    except (IndexError, binascii.Error) as exc:
        raise InvalidOperationError("those are not pictures") from exc
    if not all(i.startswith(b"\x89PNG") for i in images):
        raise InvalidOperationError("those are not PNG pictures")
    folder = cfg.data_dir / "sizes" / f"p{product_id}"
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.png"):
        old.unlink()
    for n, image in enumerate(images, 1):
        (folder / f"size-{n}.png").write_bytes(image)
    return {"saved": len(images)}


@router.get("/api/sizes/{product_id}/{number}")
def picture(product_id: int, number: int, cfg: AppConfig = Depends(get_config)) -> FileResponse:
    path = cfg.data_dir / "sizes" / f"p{product_id}" / f"size-{number}.png"
    if not path.is_file():
        raise NotFoundError("no such size picture")
    return FileResponse(path, filename=f"product-{product_id}-size-{number}.png")


class ScalePose(BaseModel):
    uncurl: bool
    bodies: list[tuple[tuple[float, float, float], tuple[float, float, float, float]]] = Field(max_length=2000)


class ScalePoseIn(BaseModel):
    pose: ScalePose | None = None      # nothing: forget the saved pose


def _poses(cfg: AppConfig) -> dict[str, dict]:
    try:
        return json.loads((cfg.data_dir / "size_poses.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


@router.get("/api/size-poses/{product_id}")
def saved_poses(product_id: int, cfg: AppConfig = Depends(get_config)) -> dict[str, dict]:
    """The pose each print is measured in, keyed by "<asset id>:<plate>"."""
    return _poses(cfg).get(str(product_id), {})


@router.put("/api/size-poses/{product_id}/{asset_id}/{plate}")
def save_pose(product_id: int, asset_id: int, plate: int, body: ScalePoseIn,
              cfg: AppConfig = Depends(get_config)) -> dict[str, bool]:
    with _lock:
        known = _poses(cfg)
        mine = known.setdefault(str(product_id), {})
        mine.pop(f"{asset_id}:{plate}", None)
        if body.pose is not None:
            mine[f"{asset_id}:{plate}"] = body.pose.model_dump()
        (cfg.data_dir / "size_poses.json").write_text(json.dumps(known), encoding="utf-8")
    return {"saved": body.pose is not None}
