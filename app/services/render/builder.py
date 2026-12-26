"""Builds a product's Blender scene in the background (D62): writes the spec, runs Blender headless on Forge's script, keeps the result.

Files, in Forge's own data folder (`data/render/product_<id>/`): `scene.blend` (what the owner opens and poses), `scene.previous.blend` (the one
before a rebuild), `manifest.json` (what was built, from which inputs, warnings), `spec.json` + `meshes.npz` (what Blender was given) and
`build.log` (Blender's own output). A rebuild never overwrites the owner's scene without being told to: it needs replace=true, and the old
scene is kept as scene.previous.blend. Blender only ever opens a copy of nothing: it starts empty and reads the spec, so the owner's files are never touched."""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np
from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.services.asset_indexer.formats import FormatRegistry
from app.services.environment import detect_blender
from app.services.render import scene_spec

log = logging.getLogger("forge.render")
SCRIPT = Path(__file__).parent / "blender_scripts" / "build_scene.py"
RESULT_TAG = "FORGE_RESULT:"
PROGRESS_TAG = "FORGE_PROGRESS:"
TIMEOUT_SECONDS = 600


def blender_exe(cfg: AppConfig) -> str:
    d = detect_blender(cfg)
    if not d.get("found") or not d.get("path"):
        raise InvalidOperationError("Blender was not found. Click the blender chip in the page header to find it, then try again.")
    return str(d["path"])


def read_manifest(cfg: AppConfig, product_id: int) -> dict[str, Any] | None:
    f = scene_spec.scene_dir(cfg, product_id) / "manifest.json"
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None
    except (OSError, ValueError):
        return None


def run_blender(exe: str, spec_file: Path, log_file: Path, timeout: int = TIMEOUT_SECONDS, *, script: Path = SCRIPT,
                on_progress: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """Run one of Forge's Blender scripts; return the JSON it printed. Lines starting FORGE_PROGRESS: are passed to `on_progress` as they arrive.
    Raises InvalidOperationError with Blender's own words when it fails, prints nothing useful, or runs past `timeout` seconds (it is then stopped)."""
    cmd = [exe, "-b", "--factory-startup", "--python", str(script), "--", str(spec_file), str(script.parent)]
    lines: list[str] = []
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    except OSError as exc:
        raise InvalidOperationError(f"could not start Blender: {exc}") from exc
    timed_out = threading.Event()

    def stop() -> None:
        timed_out.set()
        proc.kill()
    timer = threading.Timer(timeout, stop)
    timer.start()
    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
            ln = raw.decode("utf-8", errors="replace").rstrip()
            lines.append(ln)
            if on_progress is not None and ln.startswith(PROGRESS_TAG):
                try:
                    on_progress(json.loads(ln[len(PROGRESS_TAG):]))
                except ValueError:
                    pass
        proc.wait()
    finally:
        timer.cancel()
        if proc.poll() is None:
            proc.kill()
    text = "\n".join(lines)
    log_file.write_text(text, encoding="utf-8")
    if timed_out.is_set():
        raise InvalidOperationError(f"Blender did not finish within {timeout} seconds; it was stopped")
    line = next((ln for ln in reversed(lines) if ln.startswith(RESULT_TAG)), None)
    if line is None:
        tail = " | ".join(ln.strip() for ln in lines[-4:] if ln.strip())
        raise InvalidOperationError(f"Blender ran (exit code {proc.returncode}) but did not report a result: {tail[:400]}")
    try:
        result = json.loads(line[len(RESULT_TAG):])
    except ValueError as exc:
        raise InvalidOperationError("Blender's result could not be read") from exc
    if not result.get("ok"):
        raise InvalidOperationError(f"Blender could not finish: {result.get('error', 'unknown error')}")
    return result


def build(s: Session, cfg: AppConfig, registry: FormatRegistry, product_id: int, *, variant_id: int | None = None, replace: bool = False,
          progress: Callable[[str], None] | None = None) -> dict[str, Any]:
    say = progress or (lambda _m: None)
    exe = blender_exe(cfg)
    d = scene_spec.scene_dir(cfg, product_id)
    blend = d / "scene.blend"
    if blend.exists() and not replace:
        raise InvalidOperationError("a scene already exists for this product; building again replaces it (the current one is kept as scene.previous.blend). "
                                    "Confirm to replace it.")
    say("reading the model")
    spec, arrays = scene_spec.build_spec(s, cfg, registry, product_id, variant_id)
    signature = scene_spec.inputs_signature(s, product_id, variant_id)
    d.mkdir(parents=True, exist_ok=True)
    work = d / "work"
    work.mkdir(exist_ok=True)
    spec["meshes_npz"] = str(work / "meshes.npz")
    spec["out_blend"] = str(work / "scene.blend")
    np.savez(work / "meshes.npz", **arrays)
    (work / "spec.json").write_text(json.dumps(spec, indent=1), encoding="utf-8")
    say("Blender is building the scene")
    result = run_blender(exe, work / "spec.json", work / "build.log")
    new = work / "scene.blend"
    if not new.is_file() or new.stat().st_size == 0:
        raise InvalidOperationError("Blender finished but the scene file was not written")
    if blend.exists():
        shutil.copy2(blend, d / "scene.previous.blend")
    os.replace(new, blend)
    for name in ("spec.json", "meshes.npz", "build.log"):
        shutil.move(str(work / name), str(d / name))
    shutil.rmtree(work, ignore_errors=True)
    manifest = {"product_id": product_id, "variant_id": variant_id, "built_at": datetime.now(timezone.utc).isoformat(), "blender": result.get("blender"),
                "executable": exe, "inputs_signature": signature, "source": spec["source"], "counts": result["counts"], "materials": result["materials"],
                "joints": result["joints"], "objects": [{"object_id": o["object_id"], "name": o["name"], "quantity": o["quantity"], "size_mm": o["size_mm"],
                                                         "parts": len(o["parts"]), "joints": len(o["joints"])} for o in spec["objects"]],
                "slots": [{"name": x["name"], "source": x["source"], "filament": x["filament"]} for x in spec["slots"]],
                "paint": [{"number": x["number"], "source": x["source"], "filament": x["filament"]} for x in spec.get("paint", [])],
                "project_filaments": spec.get("project_filaments", []),
                "warnings": [*spec["warnings"], *result.get("warnings", [])], "file": str(blend), "size_bytes": blend.stat().st_size}
    (d / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return manifest


def status_of(s: Session, cfg: AppConfig, product_id: int) -> dict[str, Any]:
    m = read_manifest(cfg, product_id)
    if m is None:
        return {"exists": False}
    out = dict(m, exists=True)
    f = Path(m.get("file", ""))
    out["file_present"] = f.is_file()
    try:
        out["out_of_date"] = scene_spec.inputs_signature(s, product_id, m.get("variant_id")) != m.get("inputs_signature")
    except InvalidOperationError:
        out["out_of_date"] = True
    out["previous_exists"] = (f.parent / "scene.previous.blend").is_file()
    return out


def open_in_blender(cfg: AppConfig, product_id: int) -> dict[str, Any]:
    """Start Blender's window on the saved scene (the owner poses and frames it there). Forge does not wait for it or read it back in this version."""
    m = read_manifest(cfg, product_id)
    f = Path(m["file"]) if m else None
    root = scene_spec.scene_dir(cfg, product_id).resolve()
    if f is None or not f.is_file() or root not in f.resolve().parents:
        raise NotFoundError("there is no built scene for this product yet")
    exe = blender_exe(cfg)
    try:
        subprocess.Popen([exe, str(f)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    except OSError as exc:
        raise InvalidOperationError(f"could not start Blender: {exc}") from exc
    return {"opened": str(f), "executable": exe}


class SceneBuilder:
    """One Blender job at a time (build, read back, or render), in a background thread; poll `status()`."""

    def __init__(self, session_factory: Callable[[], Session], cfg: AppConfig, registry: FormatRegistry):
        self._sf, self._cfg, self._reg = session_factory, cfg, registry
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._status: dict[str, Any] = {"state": "idle"}

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._status)

    def _set(self, **kw: Any) -> None:
        with self._lock:
            self._status.update(kw)

    def _launch(self, kind: str, product_id: int, work: Callable[[Session, Callable[[str], None]], Any]) -> bool:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            self._status = {"state": "running", "kind": kind, "product_id": product_id, "step": "starting", "error": None, "result": None,
                            "started_at": datetime.now(timezone.utc).isoformat()}
            self._thread = threading.Thread(target=self._run, args=(work,), name=f"forge-render-{kind}", daemon=True)
            self._thread.start()
        return True

    def start(self, product_id: int, variant_id: int | None, replace: bool) -> bool:
        return self._launch("build", product_id, lambda s, say: build(s, self._cfg, self._reg, product_id, variant_id=variant_id, replace=replace, progress=say))

    def start_readback(self, product_id: int, pose_name: str | None) -> bool:
        from app.services.render import scene_io
        return self._launch("read_back", product_id, lambda s, say: scene_io.read_back(s, self._cfg, product_id, pose_name=pose_name, progress=say))

    def start_render(self, product_id: int, params: dict[str, Any]) -> bool:
        from app.services.render import renders
        return self._launch("render", product_id, lambda s, say: renders.render(s, self._cfg, self._reg, product_id, params, progress=say))

    def wait(self, timeout: float | None = None) -> None:
        t = self._thread
        if t:
            t.join(timeout)

    def _run(self, work: Callable[[Session, Callable[[str], None]], Any]) -> None:
        try:
            with self._sf() as s:
                result = work(s, lambda m: self._set(step=m))
                s.commit()
            self._set(state="done", step=None, result=result, finished_at=datetime.now(timezone.utc).isoformat())
        except (InvalidOperationError, NotFoundError) as exc:
            self._set(state="failed", step=None, error=str(exc), finished_at=datetime.now(timezone.utc).isoformat())
        except Exception as exc:
            log.exception("render job failed")
            self._set(state="failed", step=None, error=f"{type(exc).__name__}: {exc}", finished_at=datetime.now(timezone.utc).isoformat())
