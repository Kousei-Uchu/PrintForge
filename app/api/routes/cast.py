"""This PC's screen for a headset, and the USB connection that lets the headset reach Forge."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from app.api.dependencies import get_config
from app.core.config import AppConfig
from app.core.exceptions import PermissionDeniedError
from app.services import cast, jointlab


def _local_only(request: Request) -> None:
    """The screen is private: refuse other host names (DNS rebinding) and requests made by other websites."""
    if request.url.hostname not in ("127.0.0.1", "localhost"):
        raise PermissionDeniedError("casting only works from this computer or a headset on its USB cable")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise PermissionDeniedError("another website asked for the screen")


router = APIRouter(prefix="/api/cast", tags=["cast"], dependencies=[Depends(_local_only)])


@router.get("/screens")
def screens() -> list[dict[str, int]]:
    return cast.screens()


@router.get("/frame.jpg")
def frame(screen: int = 1) -> Response:
    return Response(cast.frame(screen), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.post("/connect")
def connect(request: Request, cfg: AppConfig = Depends(get_config)) -> dict[str, Any]:
    """Forward Forge's port, and JointLab's, which is different every time Forge starts."""
    port = request.url.port or 80
    ports = [port]
    posing = jointlab.ensure(cfg)["url"]
    if posing:
        ports.append(int(posing.rstrip("/").rsplit(":", 1)[1]))
    cast.connect(ports)
    return {"url": f"http://localhost:{port}/#jointlab/cast"}
