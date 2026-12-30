"""Size pictures: a product's measured drawings, one for each distinct size."""
from __future__ import annotations

import base64
import binascii

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.api.dependencies import get_config
from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError, NotFoundError

router = APIRouter()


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
