"""One print project for a product split over several files: combine them, open the slicer, take back what was saved.

A project the owner may have saved over is never overwritten: combining again writes a new file."""
from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.asset import Asset
from app.models.audit_log import record_audit
from app.models.product import Product
from app.services.assisted import merge, open_slicer, save_watch
from app.services.assisted import slicing as aslice
from app.services.asset_indexer import single
from app.services.asset_indexer.formats import FormatRegistry
from app.services.vision.images import open_asset


def folder(cfg: AppConfig) -> Path:
    chosen = cfg.slicing.project_folder.strip()
    return cfg.resolve_path(Path(chosen).expanduser()) if chosen else cfg.data_dir / "projects"


def _record(cfg: AppConfig, product_id: int) -> Path:
    return cfg.data_dir / "project_state" / f"{int(product_id)}.json"


def _copy(cfg: AppConfig, registry: FormatRegistry, a: Asset, to: Path) -> Path:
    """The asset's bytes as a file, whether it is loose on disk or inside an archive."""
    to.mkdir(parents=True)
    target = to / Path(a.filename).name
    try:
        stream, _size = open_asset(cfg, registry, a)
        try:
            stream.seek(0)
            with open(target, "wb") as out:
                shutil.copyfileobj(stream, out)
        finally:
            stream.close()
    except OSError as exc:
        raise InvalidOperationError(f"cannot read {a.filename}: {exc}") from exc
    return target


def combine(s: Session, cfg: AppConfig, registry: FormatRegistry, product_id: int, asset_ids: list[int], *, slicer: str,
            launch: bool = True, actor: str = "local") -> dict[str, Any]:
    product = s.get(Product, product_id)
    if product is None:
        raise NotFoundError("product not found")
    assets = []
    for aid in dict.fromkeys(asset_ids):
        a = s.get(Asset, aid)
        if a is None or a.availability_status != "available":
            raise InvalidOperationError(f"file {aid} is not available in the library")
        if (a.extension or "").lower() != ".3mf":
            raise InvalidOperationError(f"{a.filename} is not a 3MF; only slicer projects can be combined")
        assets.append(a)

    base = f"{open_slicer._safe(product.title)}-{product_id}"
    out, n = folder(cfg) / f"{base}.3mf", 1
    while out.exists():
        n += 1
        out = folder(cfg) / f"{base}-{n}.3mf"
    with tempfile.TemporaryDirectory() as tmp:
        copies = [_copy(cfg, registry, a, Path(tmp) / str(k)) for k, a in enumerate(assets)]
        if len(copies) == 1:            # nothing to combine: the owner's layout is left exactly as it is
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(copies[0], out)
            info: dict[str, Any] = {"main": copies[0].name, "warnings": []}
        else:
            info = merge.merge(copies, out)

    save_watch.start(out)
    record = _record(cfg, product_id)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"path": str(out)}), encoding="utf-8")

    launched, launch_error = False, None
    if launch:
        try:
            det = aslice._check_slicer(cfg, slicer)
            open_slicer.LAUNCH(det["path"], str(out))
            launched = True
        except (InvalidOperationError, OSError) as exc:
            launch_error = f"could not open the slicer: {exc}"
    record_audit(s, actor_type="user", actor_id=actor, action="assisted.combine_project", resource_type="product", resource_id=product_id,
                 operation={"asset_ids": [a.id for a in assets], "project": str(out), "slicer": slicer, "launched": launched})
    return {**info, "path": str(out), "launched": launched, "launch_error": launch_error}


def status(s: Session, cfg: AppConfig, registry: FormatRegistry, sf: sessionmaker[Session], product_id: int) -> dict[str, Any]:
    try:
        path = Path(json.loads(_record(cfg, product_id).read_text(encoding="utf-8"))["path"])
    except (OSError, ValueError, KeyError):
        return {"state": "none"}
    state = save_watch.state(path)
    result: dict[str, Any] = {"state": state, "path": str(path)}
    if state == "saved":
        s.rollback()                    # let go of this request's read before indexing writes
        fs = cfg.filesystem.model_copy(update={"scan_roots": [str(path.parent)]})    # Forge's own project folder is always readable
        result["asset_id"] = single.index_file(sf, fs, registry, str(path))
    return result
