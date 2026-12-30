"""Hand a product's 3MF to the built-in JointLab, and find the scenes exported from it.

JointLab is told the file is called forge-p<product id>.3mf, and it writes that name into every scene it exports,
so no separate record of which scene belongs to which product is needed.

Every exported scene is collected into one pose file per product, data/jointlab/poses/forge-p<id>.pose: a zip
with poses.json (the list), poses/<name>.json (the scene: camera, lights, transforms) and models/<sha256>.glb.
It is what renders are made from, so a pose stays even if JointLab's own export folder is cleared.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.asset import Asset
from app.services import jointlab
from app.services.asset_indexer.formats import FormatRegistry
from app.services.assisted.project import _copy


def _name(product_id: int, print_key: str = "") -> str:
    return f"forge-p{product_id}{'-' + print_key if print_key else ''}.3mf"


SOURCE = r"forge-p(\d+)(?:-(a\d+-n\d+))?\.3mf"     # product id, and which print when it is not the product's own


def print_key(source: dict | None, product_asset: int | None) -> str:
    """"" for the product's own print, else which file and plate a variant is printed from."""
    if not source or (source["asset_id"] == product_asset and not source["plate"]):
        return ""
    return f"a{source['asset_id']}-n{source['plate']}"


def prints(variants: list[dict], sources: dict[str, dict], product_asset: int | None) -> list[dict]:
    """Each distinct file or plate that gets posed once, with the variants printed from it."""
    out: dict[str, dict] = {}
    for v in variants or [{"id": None, "title": ""}]:
        source = sources.get(str(v["id"]))
        key = print_key(source, product_asset)
        asset, plate = (source["asset_id"], source["plate"]) if key else (product_asset, 0)
        out.setdefault(key, {"key": key, "asset_id": asset, "plate": plate, "titles": []})["titles"].append(v["title"])
    return [p for p in out.values() if p["asset_id"]]


def send(s: Session, cfg: AppConfig, registry: FormatRegistry, product_id: int, asset_id: int,
         forge_port: int | None = None, print_key: str = "", plate: int = 0) -> str:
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
        with opener.open(urllib.request.Request(f"{app['url']}api/models?show=1&name={_name(product_id, print_key)}&forge={forge_port or ''}{f'&pick=p{plate}' if plate else ''}", data=body,
                                                method="POST"), timeout=120) as reply:
            return f"{app['url']}?id={json.load(reply)['id']}"
    except (OSError, ValueError, KeyError) as exc:
        raise InvalidOperationError(f"JointLab did not accept the file: {exc}") from exc


_lock = threading.Lock()


def pose_file(cfg: AppConfig, product_id: int) -> Path:
    return jointlab.home(cfg) / "poses" / f"forge-p{product_id}.pose"


def _load(path: Path) -> tuple[list[dict], dict[str, bytes]]:
    if not path.is_file():
        return [], {}
    with zipfile.ZipFile(path) as z:
        files = {n: z.read(n) for n in z.namelist()}
    return json.loads(files.pop("poses.json"))["poses"], files


def _store(path: Path, product_id: int, poses: list[dict], files: dict[str, bytes]) -> None:
    keep = {f"poses/{p['name']}.json" for p in poses} | {f"models/{p['model']}.glb" for p in poses}
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("poses.json", json.dumps({"format": "jointlab-poses", "version": 1, "product": product_id, "poses": poses}))
        for name in sorted(keep):
            z.writestr(name, files[name])
    os.replace(temp, path)


def scenes(cfg: AppConfig, product_id: int) -> list[str]:
    """This product's poses, newest first, after adding any newly exported ones to its pose file."""
    with _lock:
        path = pose_file(cfg, product_id)
        poses, files = _load(path)
        have, added = {p["name"] for p in poses}, False
        for file in (jointlab.home(cfg) / "scenes").glob("*/scene.json"):
            name = file.parent.name
            if name in have:
                continue
            try:
                text = file.read_bytes()
                model = json.loads(text)["model"]
                source = re.fullmatch(SOURCE, model["source"])
                if not source or int(source[1]) != product_id:
                    continue
                glb = (file.parent / "model.glb").read_bytes()
                if hashlib.sha256(glb).hexdigest() != model["sha256"]:
                    continue                                 # still being written
            except (OSError, ValueError, KeyError, TypeError):
                continue                                     # half written or not ours
            poses.append({"name": name, "added": file.stat().st_mtime, "model": model["sha256"],
                          "print": source[2] or ""})
            files[f"poses/{name}.json"], files[f"models/{model['sha256']}.glb"] = text, glb
            added = True
        if added:
            _store(path, product_id, poses, files)
        return [p["name"] for p in sorted(poses, key=lambda p: p["added"], reverse=True)]


def pose_prints(cfg: AppConfig, product_id: int) -> dict[str, str]:
    """Which print each pose was made from."""
    scenes(cfg, product_id)
    with _lock:
        poses, _ = _load(pose_file(cfg, product_id))
    return {p["name"]: p.get("print", "") for p in poses}


def read_pose(cfg: AppConfig, product_id: int, name: str) -> tuple[dict, bytes]:
    if name not in scenes(cfg, product_id):
        raise NotFoundError("that pose does not exist for this product")
    with _lock:
        poses, files = _load(pose_file(cfg, product_id))
    pose = next(p for p in poses if p["name"] == name)
    return json.loads(files[f"poses/{name}.json"]), files[f"models/{pose['model']}.glb"]


def remove_pose(cfg: AppConfig, product_id: int, name: str) -> None:
    if name not in scenes(cfg, product_id):                  # also keeps the name inside the scenes folder
        raise NotFoundError("that pose does not exist for this product")
    with _lock:
        path = pose_file(cfg, product_id)
        poses, files = _load(path)
        shutil.rmtree(jointlab.home(cfg) / "scenes" / name, ignore_errors=True)
        _store(path, product_id, [p for p in poses if p["name"] != name], files)


def variant_colours(model: dict) -> tuple[list[tuple[str, list[list[str]]]], list[str]]:
    """For each variant, the [file colour, variant's colour] swaps its picture needs. Also returns warnings.

    The exported model only knows colours, not filament numbers, so two filaments that look the same in the
    file cannot be given different colours.
    """
    original = {f["number"]: (f.get("colour") or "")[:7].lower() for f in model.get("file_filaments") or []}
    out, warnings = [], []
    for variant in model.get("variants") or []:
        swaps: dict[str, str] = {}
        for entry in variant.get("paint_colours") or []:
            old = original.get(entry["paint_filament"])
            new = ((entry.get("filament") or {}).get("colour_hex") or "")[:7].lower()
            if not old or len(new) != 7:
                continue                                                   # unfilled: keep the file's colour
            if swaps.setdefault(old, new) != new:
                warnings.append(f"{variant['title']}: two filaments are both {old} in the file, so one colour is shown for both")
        out.append((variant["title"], [[a, b] for a, b in swaps.items()]))
    return out or [("", [])], warnings
