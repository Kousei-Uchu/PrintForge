"""Product renders with Blender Cycles (0.32.0, D63): one image per variant, from the scene the owner posed and framed.

A render run opens the saved scene (never saves it), recolours the colour-slot materials for each variant, applies the chosen saved pose, uses the
chosen camera (or an automatic three-quarter view framed on the posed model), adds a plain studio set-up (the scene has none), and renders with Cycles
and the denoiser. Images and an index (`renders.json`) are kept in `data/render/product_<id>/renders/`; nothing is uploaded anywhere. Rendering the same
variant, camera and pose again replaces that image."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.product import Variant
from app.models.product_model import ProductCamera, ProductModel, ProductPose
from app.models.production import PrintStatistics
from app.services.asset_indexer.formats import FormatRegistry
from app.services.render import builder, scene_io, scene_spec

SCRIPT = builder.SCRIPT.parent / "render_scene.py"
MAX_IMAGES_PER_RUN = 40


def renders_dir(cfg: AppConfig, product_id: int) -> Path:
    return scene_spec.scene_dir(cfg, product_id) / "renders"


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "x"


def read_index(cfg: AppConfig, product_id: int) -> list[dict[str, Any]]:
    f = renders_dir(cfg, product_id) / "renders.json"
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else []
    except (OSError, ValueError):
        return []


def _write_index(cfg: AppConfig, product_id: int, items: list[dict[str, Any]]) -> None:
    d = renders_dir(cfg, product_id)
    d.mkdir(parents=True, exist_ok=True)
    (d / "renders.json").write_text(json.dumps(items, indent=1), encoding="utf-8")


def overview(s: Session, cfg: AppConfig, product_id: int) -> dict[str, Any]:
    m = s.scalar(select(ProductModel).where(ProductModel.product_id == product_id))
    poses = sorted({p.name for p in s.scalars(select(ProductPose).where(ProductPose.product_model_id == m.id))}) if m else []
    items = [dict(i, present=(renders_dir(cfg, product_id) / i["file"]).is_file()) for i in read_index(cfg, product_id)]
    return {"renders": sorted(items, key=lambda i: i["rendered_at"], reverse=True), "cameras": scene_io.list_cameras(s, product_id), "pose_names": poses,
            "defaults": {"width": cfg.render.width, "height": cfg.render.height, "samples": cfg.render.samples, "use_gpu": cfg.render.use_gpu}}


def render_path(cfg: AppConfig, product_id: int, filename: str) -> Path:
    """The path of an image Forge itself rendered. The name must be in the index: nothing else in the folder can be fetched."""
    if filename not in {i["file"] for i in read_index(cfg, product_id)}:
        raise NotFoundError("no such render")
    f = renders_dir(cfg, product_id) / filename
    if not f.is_file():
        raise NotFoundError("the image file is missing")
    return f


def delete_render(cfg: AppConfig, product_id: int, filename: str) -> None:
    items = read_index(cfg, product_id)
    keep = [i for i in items if i["file"] != filename]
    if len(keep) == len(items):
        raise NotFoundError("no such render")
    (renders_dir(cfg, product_id) / filename).unlink(missing_ok=True)
    _write_index(cfg, product_id, keep)


def _pose_values(s: Session, m: ProductModel, name: str | None) -> dict[str, Any]:
    if not name:
        return {}
    rows = list(s.scalars(select(ProductPose).where(ProductPose.product_model_id == m.id, ProductPose.name == name)))
    if not rows:
        raise InvalidOperationError(f"there is no saved pose called '{name}'")
    out: dict[str, Any] = {}
    for r in rows:
        out.update(r.values_json or {})
    return out


def layer_source(s: Session, product_id: int, asset_id: int | None) -> dict[str, Any] | None:
    """The layer heights of the product's latest slice that saved some: {"runs": [[height, count], ...], "statistics_id", "layers", "total_height_mm"}.

    A slice can have several plates (the assembled piece, loose parts). They share one process, so their layers are the same pattern from the bed up;
    the plate with the most height is used and shorter pieces simply use its first layers. A product printed with different layer heights per
    object is not told apart."""
    q = select(PrintStatistics).where(PrintStatistics.product_id == product_id, PrintStatistics.layer_heights_json.is_not(None)).order_by(PrintStatistics.id.desc())
    rows = list(s.scalars(q.limit(20)))
    rows.sort(key=lambda r: 0 if (asset_id and r.asset_id == asset_id) else 1)          # the model's own file first, newest first within that
    for r in rows:
        plates = [e for e in (r.layer_heights_json or {}).values() if isinstance(e, dict) and e.get("runs")]
        if plates:
            best = max(plates, key=lambda e: float(e.get("total_height_mm") or sum(h * n for h, n in e["runs"])))
            return {"runs": [[float(h), int(n)] for h, n in best["runs"]], "statistics_id": r.id, "layers": sum(int(n) for _h, n in best["runs"]),
                    "total_height_mm": round(sum(h * n for h, n in best["runs"]), 3)}
    return None


def render(s: Session, cfg: AppConfig, registry: FormatRegistry, product_id: int, params: dict[str, Any], *,
           progress: Callable[[str], None] | None = None) -> dict[str, Any]:
    say = progress or (lambda _m: None)
    m = s.scalar(select(ProductModel).where(ProductModel.product_id == product_id))
    if m is None:
        raise InvalidOperationError("this product has no saved model yet")
    manifest = builder.read_manifest(cfg, product_id)
    blend = scene_spec.scene_dir(cfg, product_id) / "scene.blend"
    if manifest is None or not blend.is_file():
        raise NotFoundError("there is no built scene for this product yet; build it in step 7 first")
    exe = builder.blender_exe(cfg)

    wanted = list(params.get("variant_ids") or [])
    variants: list[Variant | None] = []
    for vid in wanted:
        v = s.get(Variant, vid)
        if v is None or v.product_id != product_id:
            raise InvalidOperationError(f"variant {vid} does not belong to this product")
        variants.append(v)
    if not variants:
        variants = [None]                                              # no variant chosen: the slots' placeholder filaments
    pose_name = (params.get("pose") or "").strip() or None
    pose = _pose_values(s, m, pose_name)
    cam_row = None
    if params.get("camera_id"):
        cam_row = s.get(ProductCamera, params["camera_id"])
        if cam_row is None or cam_row.product_model_id != m.id:
            raise InvalidOperationError("that camera does not belong to this product")
    camera = None
    if cam_row is not None:
        camera = {"kind": cam_row.kind, "lens_mm": cam_row.lens_mm, "sensor_mm": cam_row.sensor_mm, "ortho_scale": cam_row.ortho_scale,
                  "location": cam_row.location_json, "quaternion": cam_row.quaternion_json}
    width = int(params.get("width") or (cam_row.resolution_x if cam_row and cam_row.resolution_x else cfg.render.width))
    height = int(params.get("height") or (cam_row.resolution_y if cam_row and cam_row.resolution_y else cfg.render.height))
    samples = int(params.get("samples") or cfg.render.samples)
    background = params.get("background") or "white"
    if background not in ("white", "transparent"):
        raise InvalidOperationError("background must be white or transparent")
    if not (64 <= width <= 8192 and 64 <= height <= 8192) or not (1 <= samples <= 4096):
        raise InvalidOperationError("size must be 64 to 8192 pixels and samples 1 to 4096")
    if len(variants) > MAX_IMAGES_PER_RUN:
        raise InvalidOperationError(f"at most {MAX_IMAGES_PER_RUN} images per run")

    look = None
    look_note = None
    if params.get("printed_look"):
        look = layer_source(s, product_id, m.asset_id)
        if look is None:
            look_note = "printed look was asked for but no slice of this product has saved layer heights yet; slice the product (step 6) and render again. The images have no layer lines."
        else:
            look = dict(look, strength=float(params.get("printed_look_strength") or 1.0))
    out_dir = renders_dir(cfg, product_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = f"{_slug(cam_row.name) if cam_row else 'auto'}_{_slug(pose_name) if pose_name else 'rest'}" + ("_layers" if look else "")
    jobs, meta = [], {}
    for v in variants:
        slots, _of = scene_spec.slot_definitions(s, m, v.id if v else None)
        paint = scene_spec.paint_definitions(s, v.id if v else None, [int(x["number"]) for x in manifest.get("paint", [])], manifest.get("project_filaments", []))
        fname = f"{'v%d' % v.id if v else 'placeholders'}_{stamp}.png"
        job_id = fname
        jobs.append({"id": job_id, "out": str(out_dir / ("tmp_" + fname)), "slots": {x["name"]: x["material"] for x in slots}, "paint": {str(n): d["material"] for n, d in paint.items()}, "pose": pose, "camera": camera,
                     "width": width, "height": height, "samples": samples, "denoise": cfg.render.denoise, "background": background,
                     "layers": {"runs": look["runs"], "strength": look["strength"]} if look else None})
        meta[job_id] = {"file": fname, "variant_id": v.id if v else None, "variant_title": (v.title if v else None) or ("placeholders" if v is None else f"variant {v.id}"),
                        "slots": [{"name": x["name"], "source": x["source"], "filament": x["filament"]} for x in slots],
                        "paint": [{"number": n, "source": d["source"], "filament": d["filament"]} for n, d in paint.items()]}
    work = scene_spec.scene_dir(cfg, product_id) / "work"
    work.mkdir(exist_ok=True)
    spec_file = work / "render_spec.json"
    spec_file.write_text(json.dumps({"blend": str(blend), "use_gpu": cfg.render.use_gpu, "jobs": jobs}), encoding="utf-8")
    say(f"rendering image 1 of {len(jobs)}")

    def on_progress(p: dict[str, Any]) -> None:
        say(f"rendered {p.get('index')} of {p.get('of')}; " + (f"image {p['index'] + 1} of {p['of']} is next" if p.get("index", 0) < p.get("of", 0) else "finishing"))
    try:
        result = builder.run_blender(exe, spec_file, work / "render.log", cfg.render.timeout_minutes * 60, script=SCRIPT, on_progress=on_progress)
    except Exception:
        for left in out_dir.glob("tmp_*.png"):
            left.unlink(missing_ok=True)
        raise
    finally:
        spec_file.unlink(missing_ok=True)

    try:
        signature = scene_spec.inputs_signature(s, product_id, manifest.get("variant_id"))
        index = {i["file"]: i for i in read_index(cfg, product_id)}
        made = []
        for img in result["images"]:
            tmp = Path(img["out"])
            info = meta[img["id"]]
            if not tmp.is_file() or tmp.stat().st_size == 0:
                raise InvalidOperationError(f"Blender reported {info['file']} but the image file was not written")
            final = out_dir / info["file"]
            tmp.replace(final)
            entry = dict(info, camera=cam_row.name if cam_row else "automatic three-quarter view", camera_id=cam_row.id if cam_row else None, pose=pose_name,
                         width=width, height=height, samples=samples, background=background, denoise=cfg.render.denoise, device=result.get("device"),
                         blender=result.get("blender"), seconds=img["seconds"], size_bytes=final.stat().st_size, rendered_at=datetime.now(timezone.utc).isoformat(),
                         printed_look=({k: look[k] for k in ("statistics_id", "layers", "total_height_mm", "strength")} if look else None),
                     scene_built_at=manifest.get("built_at"), scene_out_of_date=signature != manifest.get("inputs_signature"))
            index[info["file"]] = entry
            made.append(entry)
        _write_index(cfg, product_id, list(index.values()))
    finally:
        for left in out_dir.glob("tmp_*.png"):             # images of a run that failed or was stopped half way
            left.unlink(missing_ok=True)
    warnings = list(result.get("warnings", []))
    if look_note:
        warnings.append(look_note)
    if made and made[0]["scene_out_of_date"]:
        warnings.append("the scene is older than your model: rebuild it (step 7) if you want the latest joints, slots and filament changes in the renders")
    return {"images": made, "device": result.get("device"), "warnings": warnings}
