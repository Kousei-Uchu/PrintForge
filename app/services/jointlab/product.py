"""Hand a product's 3MF to the built-in JointLab, and find the scenes exported from it.

JointLab is told the file is called forge-p<product id>.3mf, and it writes that name into every scene it exports,
so no separate record of which scene belongs to which product is needed.
"""
from __future__ import annotations

import json
import tempfile
import time
import urllib.request
from pathlib import Path

from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.asset import Asset
from app.services import jointlab
from app.services.asset_indexer.formats import FormatRegistry
from app.services.assisted.project import _copy


def _name(product_id: int) -> str:
    return f"forge-p{product_id}.3mf"


def send(s: Session, cfg: AppConfig, registry: FormatRegistry, product_id: int, asset_id: int) -> str:
    """Upload the file so JointLab starts solving it, and return the posing page's address."""
    asset = s.get(Asset, asset_id)
    if asset is None or (asset.extension or "").lower() != ".3mf":
        raise NotFoundError("that 3MF is not in the library")
    for _ in range(40):                                  # JointLab takes a few seconds to start
        app = jointlab.ensure(cfg)
        if app["error"]:
            raise InvalidOperationError(app["error"])
        if app["ready"]:
            break
        time.sleep(0.5)
    else:
        raise InvalidOperationError("the posing view did not start; see data/jointlab/server.log")
    with tempfile.TemporaryDirectory() as tmp:
        body = _copy(cfg, registry, asset, Path(tmp) / "a").read_bytes()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))       # never proxy localhost
    try:
        with opener.open(urllib.request.Request(f"{app['url']}api/models?show=1&name={_name(product_id)}", data=body,
                                                method="POST"), timeout=120) as reply:
            return f"{app['url']}?id={json.load(reply)['id']}"
    except (OSError, ValueError, KeyError) as exc:
        raise InvalidOperationError(f"JointLab did not accept the file: {exc}") from exc


def scenes(cfg: AppConfig, product_id: int) -> list[str]:
    """Folder names of this product's exported scenes, newest first."""
    found = []
    for file in (jointlab.home(cfg) / "scenes").glob("*/scene.json"):
        try:
            if json.loads(file.read_text(encoding="utf-8"))["model"]["source"] == _name(product_id):
                found.append(file)
        except (OSError, ValueError, KeyError, TypeError):
            continue                                     # half written or not ours
    return [f.parent.name for f in sorted(found, key=lambda f: f.stat().st_mtime, reverse=True)]
