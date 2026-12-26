"""Open a product's plate in the owner's slicer, and bring the slicer's own numbers back (DECISIONS D57).

Open: Forge builds the same plate it would slice (colour slots as extruders, loose parts, holes), asks the slicer's command line to write it out as a
project with the chosen printer, process and filament presets loaded (the same arguments as a slice, minus `--slice`), then starts the slicer's
window on that project. For Orca every colour slot uses the owner's Orca Master Filament Preset; for Bambu Studio each slot uses its filament's
registered profile. If the command line cannot write the project, the plain plate is opened and the owner is told to pick presets by hand.
Import: the owner slices in the window, exports the plate's sliced file, and Forge reads its statistics (the same reader a Forge slice uses) into the
product's results and costs. Nothing here has been run against a real slicer.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.core.exceptions import InvalidOperationError
from app.models.audit_log import record_audit
from app.models.product import Product
from app.models.slicing import SliceJob
from app.services.assisted import plate
from app.services.assisted import slicing as aslice
from app.services.asset_indexer.formats import FormatRegistry
from app.services.environment import detect_slicers, orca_master_path
from app.services.library.usage import touch_opened
from app.services.slicing import cli

log = logging.getLogger("forge.open_slicer")
MAX_IMPORT_BYTES = 600 * 1024 * 1024


def _launch_detached(executable: str, path: str) -> None:
    """Start the slicer's window on a file and let go of it (it keeps running if Forge stops)."""
    kw: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "close_fds": True}
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200          # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    subprocess.Popen([executable, path], **kw)


LAUNCH: Callable[[str, str], None] = _launch_detached          # tests replace this so no window opens


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._") or "product"


def _check_profile_files(profiles: list[Any]) -> None:
    for p in profiles:
        if not Path(p.path).is_file():
            raise InvalidOperationError(f"profile file is missing on disk: {p.path}")
        if aslice.slicing._sha256(Path(p.path)) != p.sha256:
            raise InvalidOperationError(f"profile '{p.name}' changed on disk since it was registered; re-register it")


def open_in_slicer(s: Session, cfg: AppConfig, registry: FormatRegistry, product_id: int, *, slicer: str, printer_id: int | None,
                   machine_profile_id: int | None, process_profile_id: int | None, reference_variant_id: int | None,
                   exclude_object_ids: list[int], launch: bool = True, actor: str = "local") -> dict[str, Any]:
    slicer = aslice.resolve_slicer(s, cfg, product_id, slicer)
    det = aslice._check_slicer(cfg, slicer)
    from app.models.production import Printer
    printer = s.get(Printer, printer_id) if printer_id else None
    if printer_id and printer is None:
        raise InvalidOperationError("printer not found")
    machine = aslice._get_profile(s, machine_profile_id, "machine", slicer)
    process = aslice._get_profile(s, process_profile_id, "process", slicer)
    prep = aslice._prepare(s, cfg, registry, product_id, printer, reference_variant_id, set(exclude_object_ids))
    groups, items, lay = prep["groups"], prep["items"], prep["layout"]
    warnings = list(prep["warnings"])
    chosen = [p for p in (machine, process) if p is not None]
    fs = prep["file_settings"]
    if machine is None or process is None:
        warnings.append("no machine+process profile chosen: the project opens with the print settings saved inside the original file" if fs["used"]
                        else "no machine+process profile pair: the slicer opens with its own current choice of printer and process")
    filament_files: list[str] = []
    info: dict[str, Any] = {"orca_master_preset": None}
    if slicer == "orcaslicer":
        master = orca_master_path(cfg)
        if not master or not Path(master).expanduser().is_file():
            raise InvalidOperationError("Orca needs your Orca Master Filament Preset: use 'Find my Orca preset' on this page, or set "
                                        "slicers.orca_master_filament_preset in config.yaml")
        try:
            data = json.loads(Path(master).expanduser().read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict):
                raise ValueError("not a JSON object")
        except (OSError, ValueError) as exc:
            raise InvalidOperationError(f"the Orca Master Filament Preset cannot be read: {exc}") from exc
        filament_files = [str(Path(master).expanduser())] * max(1, len(groups))
        info["orca_master_preset"] = {"path": filament_files[0], "name": data.get("name")}
        warnings.append("Orca: every colour slot uses your Orca Master Filament Preset (colours come from the slots, not the preset)")
    else:
        profs, _fils = aslice._slot_profiles(s, slicer, groups)
        if all(p is not None for p in profs):
            chosen += [p for p in profs if p is not None]
            filament_files = [p.path for p in profs if p is not None]
        else:
            warnings.append("not every colour slot's filament has a registered Bambu Studio profile, so no filament profiles are loaded and the slicer's own "
                            "filament choice applies; set the filament profiles on the Filaments page")
    _check_profile_files(chosen)

    data = plate.write_3mf(items, lay, f"{s.get(Product, product_id).title} (Forge plate)", fs["raw"])
    h = plate.sha256_hex(data)
    folder = cfg.data_dir / "open_in_slicer" / str(product_id)
    work = folder / h[:12]
    outdir = work / "out"
    if work.exists():
        shutil.rmtree(work)
    outdir.mkdir(parents=True)
    plate_path = work / f"plate-{h[:12]}.3mf"
    plate_path.write_bytes(data)
    out_name = f"{_safe(s.get(Product, product_id).title)}-forge-project.3mf"
    argv = cli.build_export_command(det["path"], input_path=str(plate_path), outdir=str(outdir), out_name=out_name,
                                    machine=machine.path if machine else None, process=process.path if process else None, filaments=filament_files)
    prepared, cli_note, project = False, None, plate_path
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, cwd=str(work),
                           timeout=min(300, cfg.jobs.slice_timeout_seconds), **cli.popen_kwargs())
        produced = outdir / out_name
        if r.returncode == 0 and produced.is_file() and zipfile.is_zipfile(produced):
            prepared, project = True, produced
        else:
            cli_note = f"the slicer's command line did not write a project (exit {r.returncode}); " + ((r.stdout or "") + (r.stderr or ""))[-300:].strip()
    except subprocess.TimeoutExpired:
        cli_note = "the slicer's command line took too long and was stopped"
    except OSError as exc:
        cli_note = f"could not run the slicer's command line: {exc}"
    if not prepared:
        warnings.append("Forge could not embed the presets in the project, so the plain plate is opened: choose the printer, process and filaments "
                        "in the slicer yourself. " + (cli_note or ""))
    launched, launch_error = False, None
    if launch:
        try:
            LAUNCH(det["path"], str(project))
            launched = True
        except OSError as exc:
            launch_error = f"could not open the slicer: {exc}"
    touch_opened(s, prep["asset"].id)
    record_audit(s, actor_type="user", actor_id=actor, action="assisted.open_in_slicer", resource_type="product", resource_id=product_id,
                 operation={"slicer": slicer, "printer_id": printer_id, "profile_ids": [p.id for p in chosen], "project": str(project),
                            "prepared": prepared, "launched": launched, "reference_variant_id": reference_variant_id})
    return {"project": str(project), "plate": str(plate_path), "folder": str(work), "prepared": prepared, "launched": launched, "launch_error": launch_error,
            "argv": argv, "slicer": slicer, "printer": None if printer is None else {"id": printer.id, "name": printer.name},
            "slots": [{"slot": g["extruder"], "name": g["name"], "filament_id": g["filament_id"]} for g in groups],
            "filament_files": filament_files, "orca_master_preset": info["orca_master_preset"], "warnings": warnings,
            "next": "Slice it in the slicer, then use File > Export > Export plate sliced file and import that file here to keep the slicer's own numbers."}


def import_sliced(s: Session, cfg: AppConfig, registry: FormatRegistry, product_id: int, *, path: str, slicer: str, printer_id: int | None,
                  reference_variant_id: int | None, exclude_object_ids: list[int], actor: str = "local") -> dict[str, Any]:
    """Read the statistics out of a sliced 3MF the owner exported and record them as a result for this product (same records a Forge slice makes)."""
    slicer = aslice.resolve_slicer(s, cfg, product_id, slicer)
    if slicer not in aslice.SLICERS:
        raise InvalidOperationError(f"slicer must be one of {', '.join(aslice.SLICERS)}")
    p = Path(path).expanduser()
    if p.suffix.lower() != ".3mf" or not p.is_file():
        raise InvalidOperationError("that is not a .3mf file that exists (use the sliced file the slicer exports: 'Export plate sliced file')")
    if p.stat().st_size > MAX_IMPORT_BYTES:
        raise InvalidOperationError("that file is too large to read")
    if not zipfile.is_zipfile(p):
        raise InvalidOperationError("that file is not a valid 3MF (not a zip)")
    from app.models.production import Printer
    printer = s.get(Printer, printer_id) if printer_id else None
    if printer_id and printer is None:
        raise InvalidOperationError("printer not found")
    parsed = cli.parse_sliced_3mf(str(p))
    if not parsed.get("plates"):
        raise InvalidOperationError("that file has no slicer statistics: it is not sliced. In the slicer press Slice plate, then File > Export > "
                                    "Export plate sliced file, and import that file")
    exclude = set(exclude_object_ids)
    prep = aslice._prepare(s, cfg, registry, product_id, printer, reference_variant_id, exclude)
    m, a, groups, lay = prep["model"], prep["asset"], prep["groups"], prep["layout"]
    data = p.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    folder = cfg.data_dir / "imported_slices" / str(product_id)
    folder.mkdir(parents=True, exist_ok=True)
    kept = folder / f"{sha[:12]}.gcode.3mf"
    kept.write_bytes(data)
    slots_meta = [{"slot": str(g["extruder"]), "name": g["name"], "colour_slot_id": g["colour_slot_id"], "filament_id": g["filament_id"],
                   "filament_source": g["filament_source"], "object_ids": g["object_ids"], "paint_filament": g.get("paint_filament")} for g in groups]
    assisted = {"product_model_id": m.id, "fingerprint": aslice.fingerprint(s, m, exclude), "reference_variant_id": reference_variant_id,
                "excluded_object_ids": sorted(exclude), "source_asset_id": a.id, "source_sha256": a.sha256, "imported": True,
                "plate": {"bed_mm": list(lay.bed), "bed_assumed": lay.bed_assumed, "pieces": len(lay.placements), "items": lay.placements}, "slots": slots_meta}
    now = datetime.now(timezone.utc)
    parsed["warnings"].append("imported: this file was sliced by you in the slicer, not by Forge. Forge cannot check that it holds the same plate as the "
                              "one it generated, so check the slots and weights against the plan")
    t = parsed["totals"]
    job = SliceJob(status="completed", asset_id=a.id, product_id=product_id, slicer=slicer, plate=1, profile_ids_json=[],
                   inputs_json={"executable": "imported", "input_path": str(kept), "input_sha256": sha, "input_size": len(data), "profiles": [], "imported": True,
                                "notes": ["imported sliced file: " + p.name],
                                "production": {"printer_id": printer.id if printer else None,
                                               "filament_ids": [g["filament_id"] for g in groups if g["filament_id"]], "slots": slots_meta, "assisted": assisted}},
                   output_dir=str(folder), output_3mf=str(kept), exit_code=0,
                   result_json={**parsed, "statistics_source": "imported sliced file (Metadata/slice_info.config), sliced by the owner in their slicer"},
                   print_time_seconds=t.get("print_time_seconds"), filament_grams=t.get("filament_grams"), filament_meters=t.get("filament_meters"),
                   started_at=now, finished_at=now)
    s.add(job)
    s.flush()
    from app.services.production.statistics import build_statistics
    st = build_statistics(s, job, cfg.production, None)
    record_audit(s, actor_type="user", actor_id=actor, action="assisted.import_sliced", resource_type="slice_job", resource_id=job.id,
                 operation={"product_id": product_id, "file": str(p), "kept_as": str(kept), "sha256": sha})
    return {"job_id": job.id, "statistics_id": getattr(st, "id", None), "totals": t, "plates": len(parsed["plates"]), "warnings": parsed["warnings"]}
