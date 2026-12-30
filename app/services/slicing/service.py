"""Profile registration, job creation and the interim slice runner (one subprocess per job, never a shell)."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core import notify
from app.core.config import AppConfig
from app.core.database import utcnow
from app.core.exceptions import ForgeError, InvalidOperationError, NotFoundError
from app.models.asset import Asset
from app.models.audit_log import record_audit
from app.models.matching import ProductAsset
from app.models.product import Product
from app.models.production import Filament, Printer
from app.models.slicing import PROFILE_KINDS, SLICERS, SliceJob, SlicerProfile
from app.services.environment import detect_slicers
from app.services.slicing import cli
from app.services.slicing.runner import Cancelled, LABEL, PlannedRun

log = logging.getLogger("forge.slicing")
SLICEABLE_EXTENSIONS = {"stl", "obj", "3mf", "step", "stp"}  # inputs the slicers accept; others are refused
LOG_TAIL = 6000


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# ----------------------------------------------------------------------------- profiles

def register_profile(s: Session, *, slicer: str, kind: str, name: str, path: str, note: str | None,
                     actor: str = "local") -> SlicerProfile:
    if slicer not in SLICERS:
        raise InvalidOperationError(f"slicer must be one of {', '.join(SLICERS)}")
    if kind not in PROFILE_KINDS:
        raise InvalidOperationError(f"kind must be one of {', '.join(PROFILE_KINDS)}")
    if not name.strip():
        raise InvalidOperationError("name is required")
    p = Path(path)
    if not p.is_file():
        raise InvalidOperationError(f"profile file not found: {path}")
    if p.stat().st_size > 5 * 1024 * 1024:
        raise InvalidOperationError("profile file is larger than 5 MB; this does not look like a slicer profile")
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise InvalidOperationError(f"profile is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or len(data) < 3:
        raise InvalidOperationError(
            "profile JSON is empty or too small. The slicers require a *full* settings file, not a fragment")
    row = SlicerProfile(slicer=slicer, kind=kind, name=name.strip(), path=str(p.resolve()), sha256=_sha256(p), note=note)
    s.add(row)
    s.flush()
    record_audit(s, actor_type="user", actor_id=actor, action="slicing.profile_register", resource_type="slicer_profile",
                 resource_id=row.id, operation={"slicer": slicer, "kind": kind, "path": row.path})
    return row


def delete_profile(s: Session, profile_id: int, actor: str = "local") -> None:
    row = s.get(SlicerProfile, profile_id)
    if row is None:
        raise NotFoundError("profile not found")
    record_audit(s, actor_type="user", actor_id=actor, action="slicing.profile_unregister",
                 resource_type="slicer_profile", resource_id=row.id, operation={"path": row.path})
    s.delete(row)  # only the registration; the settings file on disk is untouched


def profile_dict(p: SlicerProfile) -> dict[str, Any]:
    return {"id": p.id, "slicer": p.slicer, "kind": p.kind, "name": p.name, "path": p.path, "sha256": p.sha256,
            "note": p.note, "file_exists": Path(p.path).is_file(), "created_at": p.created_at}


# ----------------------------------------------------------------------------- jobs

def create_job(s: Session, cfg: AppConfig, *, asset_id: int, slicer: str, profile_ids: list[int], plate: int = 0,
               product_id: int | None = None, printer_id: int | None = None,
               filament_ids: list[int] | None = None, actor: str = "local") -> SliceJob:
    if slicer not in SLICERS:
        raise InvalidOperationError(f"slicer must be one of {', '.join(SLICERS)}")
    det = detect_slicers(cfg)[slicer]
    if not det["enabled"]:
        raise InvalidOperationError(f"{slicer} is disabled in the configuration")
    if not det["found"]:
        raise InvalidOperationError(f"{slicer} executable was not found. Set slicers.{slicer}.executable in config.yaml")
    asset = s.get(Asset, asset_id)
    if asset is None:
        raise NotFoundError("asset not found")
    if asset.source_type != "file":
        raise InvalidOperationError("this file is inside an archive; Forge does not extract archives, so extract it first")
    if asset.availability_status != "available":
        raise InvalidOperationError(f"asset is {asset.availability_status}; re-scan or restore the file")
    if asset.extension.lower().lstrip(".") not in SLICEABLE_EXTENSIONS:
        raise InvalidOperationError(f"{asset.extension} files cannot be sliced (accepted: {', '.join(sorted(SLICEABLE_EXTENSIONS))})")
    src = Path(asset.physical_path)
    if not src.is_file():
        raise InvalidOperationError("file is no longer on disk; run a scan")
    if asset.file_size is not None and src.stat().st_size != asset.file_size:
        raise InvalidOperationError("file changed since it was indexed; re-scan before slicing")
    if plate < 0:
        raise InvalidOperationError("plate must be 0 (all) or >= 1")
    if product_id is not None and s.get(Product, product_id) is None:
        raise NotFoundError("product not found")

    notes: list[str] = []
    if product_id is None:  # one confirmed product for this file: link the result to it, and say so
        linked = set(s.scalars(select(ProductAsset.product_id).where(
            ProductAsset.asset_id == asset.id, ProductAsset.status == "confirmed")))
        if len(linked) == 1:
            product_id = linked.pop()
            notes.append(f"linked to product #{product_id} because it is the file's only confirmed product")
    printer = None
    if printer_id is not None:
        printer = s.get(Printer, printer_id)
        if printer is None:
            raise NotFoundError("printer not found")
    fil_ids = list(filament_ids or [])
    for fid in fil_ids:
        if s.get(Filament, fid) is None:
            raise NotFoundError(f"filament {fid} not found")

    profiles = [s.get(SlicerProfile, pid) for pid in dict.fromkeys(profile_ids)]
    if any(p is None for p in profiles):
        raise NotFoundError("a selected profile does not exist")
    for p in profiles:
        if p.slicer != slicer:
            raise InvalidOperationError(f"profile '{p.name}' belongs to {p.slicer}, not {slicer}")
        if not Path(p.path).is_file():
            raise InvalidOperationError(f"profile file is missing on disk: {p.path}")
        if _sha256(Path(p.path)) != p.sha256:
            raise InvalidOperationError(f"profile '{p.name}' changed on disk since it was registered; re-register it")
    machine = [p for p in profiles if p.kind == "machine"]
    process = [p for p in profiles if p.kind == "process"]
    if len(machine) > 1 or len(process) > 1:
        raise InvalidOperationError("the slicers accept at most one machine and one process profile")

    if asset.extension.lower().lstrip(".") != "3mf" and not (machine and process):
        notes.append("input is not a project 3MF and no machine+process profile pair was chosen, "
                     "so the slicer will use its own defaults; the statistics may not match your real settings")
    job = SliceJob(
        status="queued", asset_id=asset.id, product_id=product_id, slicer=slicer, plate=plate,
        profile_ids_json=[p.id for p in profiles],
        inputs_json={
            "executable": det["path"], "input_path": str(src), "input_sha256": asset.sha256,
            "input_size": asset.file_size,
            "profiles": [{"id": p.id, "kind": p.kind, "name": p.name, "path": p.path, "sha256": p.sha256} for p in profiles],
            "notes": notes,
            "production": {"printer_id": printer.id if printer else None, "filament_ids": fil_ids},
        })
    s.add(job)
    s.flush()
    record_audit(s, actor_type="user", actor_id=actor, action="slicing.job_create", resource_type="slice_job",
                 resource_id=job.id, operation={"asset_id": asset.id, "slicer": slicer, "plate": plate,
                                                "profile_ids": job.profile_ids_json, "printer_id": printer_id,
                                                "filament_ids": fil_ids})
    return job


def job_dict(j: SliceJob, detail: bool = False) -> dict[str, Any]:
    d = {"id": j.id, "status": j.status, "asset_id": j.asset_id, "product_id": j.product_id, "slicer": j.slicer,
         "plate": j.plate, "exit_code": j.exit_code, "error": j.error_text,
         "print_time_seconds": j.print_time_seconds, "filament_grams": j.filament_grams,
         "filament_meters": j.filament_meters, "output_3mf": j.output_3mf,
         "started_at": j.started_at, "finished_at": j.finished_at, "created_at": j.created_at,
         "notes": (j.inputs_json or {}).get("notes", []),
         "warnings": (j.result_json or {}).get("warnings", [])}
    if detail:
        d.update(command=j.command_json, inputs=j.inputs_json, result=j.result_json, log_tail=j.log_tail,
                 output_dir=j.output_dir, profile_ids=j.profile_ids_json)
    return d


class SliceManager:
    """Runs slice jobs on a small thread pool (jobs.max_concurrent_slices). Interim until the Phase 6 job engine."""

    def __init__(self, session_factory: sessionmaker[Session], cfg: AppConfig):
        self._sf = session_factory
        self._cfg = cfg
        self._pool = ThreadPoolExecutor(max_workers=max(1, cfg.jobs.max_concurrent_slices), thread_name_prefix="slice")
        self._procs: dict[int, subprocess.Popen] = {}
        self._cancelled: set[int] = set()
        self._lock = threading.Lock()
        self._futures: list = []
        self.probes: dict[str, dict] = {}

    # -- lifecycle
    def recover_interrupted(self) -> int:
        with self._sf() as s:
            rows = s.scalars(select(SliceJob).where(SliceJob.status.in_(("running", "queued")))).all()
            for j in rows:
                j.status, j.finished_at = "interrupted", utcnow()
                j.error_text = "Forge stopped before this job finished; start a new job to retry"
            s.commit()
            return len(rows)

    def shutdown(self) -> None:
        with self._lock:
            procs = list(self._procs.values())
        for p in procs:
            cli.kill_tree(p)
        self._pool.shutdown(wait=True, cancel_futures=True)

    def wait(self, timeout: float = 60) -> None:
        for f in list(self._futures):
            f.result(timeout=timeout)

    def submit(self, job_id: int) -> None:
        self._futures.append(self._pool.submit(self._run, job_id))

    def cancel(self, job_id: int) -> bool:
        with self._sf() as s:
            j = s.get(SliceJob, job_id)
            if j is None:
                raise NotFoundError("job not found")
            if j.status not in ("queued", "running"):
                return False
            self._cancelled.add(job_id)
            if j.status == "queued":
                j.status, j.finished_at, j.error_text = "cancelled", utcnow(), "cancelled before it started"
                record_audit(s, actor_type="user", action="slicing.job_cancel", resource_type="slice_job", resource_id=j.id)
                s.commit()
        with self._lock:
            proc = self._procs.get(job_id)
        if proc:
            cli.kill_tree(proc)
        return True

    def probe(self, slicer: str) -> dict:
        det = detect_slicers(self._cfg).get(slicer)
        if det is None:
            raise NotFoundError("unknown slicer")
        if not det["found"]:
            raise InvalidOperationError(f"{slicer} executable was not found")
        res = cli.probe(det["path"], self._cfg.jobs.probe_timeout_seconds)
        self.probes[slicer] = res
        return res

    # -- the run
    def _finish(self, job_id: int, status: str, error: str | None = None, **fields: Any) -> None:
        with self._sf() as s:
            j = s.get(SliceJob, job_id)
            j.status, j.error_text, j.finished_at = status, error, utcnow()
            for k, v in fields.items():
                setattr(j, k, v)
            record_audit(s, actor_type="background_worker", action=f"slicing.job_{status}", resource_type="slice_job",
                         resource_id=job_id, result={"error": error, "exit_code": j.exit_code})
            if status == "completed":
                # Same transaction: a job is never visible as completed without its historical statistics record (spec 10.5).
                try:
                    from app.services.production.statistics import build_statistics
                    with s.begin_nested():
                        banner = (self.probes.get(j.slicer) or {}).get("banner") or []
                        build_statistics(s, j, self._cfg.production, banner[0] if banner else None)
                except Exception:
                    log.exception("could not record statistics for slice job %s", job_id)
            s.commit()

    @notify.announces
    def _run(self, job_id: int) -> None:
        try:
            self._run_inner(job_id)
        except Exception as exc:  # never let a worker die silently
            log.exception("slice job %s crashed", job_id)
            self._finish(job_id, "failed", f"internal error: {type(exc).__name__}: {exc}"[:500])
        finally:
            with self._lock:
                self._procs.pop(job_id, None)
            self._cancelled.discard(job_id)

    def _run_inner(self, job_id: int) -> None:
        with self._sf() as s:
            j = s.get(SliceJob, job_id)
            if j is None or j.status != "queued":
                return
            inputs = dict(j.inputs_json or {})
            plate = j.plate
            j.status, j.started_at = "running", utcnow()
            s.commit()

        src = Path(inputs["input_path"])
        work = self._cfg.data_dir / "slices" / str(job_id)
        outdir = work / "out"
        try:
            if work.exists():
                shutil.rmtree(work)
            outdir.mkdir(parents=True)
            (work / "in").mkdir()
            local = work / "in" / src.name  # work on a copy; the original is never handed to the slicer
            shutil.copy2(src, local)
        except OSError as exc:
            self._finish(job_id, "failed", f"could not prepare work folder: {exc}")
            return
        if inputs.get("input_sha256") and _sha256(local) != inputs["input_sha256"]:
            self._finish(job_id, "failed", "file content differs from the indexed hash; re-scan before slicing")
            return

        if inputs.get("engine_plan"):
            self._run_planned(job_id, inputs, work, local)
            return
        profs = inputs.get("profiles", [])
        by_kind = {k: [p["path"] for p in profs if p["kind"] == k] for k in PROFILE_KINDS}
        out_name = f"{src.stem}.sliced.3mf"
        argv = cli.build_command(inputs["executable"], input_path=str(local), outdir=str(outdir), out_name=out_name,
                                 plate=plate, machine=(by_kind["machine"] or [None])[0],
                                 process=(by_kind["process"] or [None])[0], filaments=by_kind["filament"])
        with self._sf() as s:
            j = s.get(SliceJob, job_id)
            j.command_json, j.output_dir = argv, str(outdir)
            s.commit()

        log_path = work / "slicer.log"
        timeout = self._cfg.jobs.slice_timeout_seconds
        status_err: str | None = None
        with log_path.open("wb") as logf:
            try:
                proc = subprocess.Popen(argv, stdout=logf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                        cwd=str(work), **cli.popen_kwargs())
            except OSError as exc:
                self._finish(job_id, "failed", f"could not start slicer: {exc}")
                return
            with self._lock:
                self._procs[job_id] = proc
            if job_id in self._cancelled:
                cli.kill_tree(proc)
            try:
                code = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                cli.kill_tree(proc)
                proc.wait()
                code, status_err = None, f"slicer exceeded the {timeout}s time limit and was stopped"
        tail = log_path.read_bytes()[-LOG_TAIL:].decode("utf-8", errors="replace")

        if job_id in self._cancelled:
            self._finish(job_id, "cancelled", "cancelled by user", exit_code=code, log_tail=tail)
            return
        if status_err:
            self._finish(job_id, "failed", status_err, log_tail=tail)
            return
        if code != 0:
            msg = f"slicer exited with code {code}"
            try:                    # a crash after the G-code was written: say what the slicer actually sliced with (0.45.1)
                used, model = cli.gcode_filament_count(str(outdir))
                want = len(((inputs.get("production") or {}).get("slots")) or [])
                if used is not None:
                    msg += f". It had already written G-code, using {used} filament(s)" + (f" and printer '{model}'" if model else " and no printer model")
                    if want > used:
                        msg += (f", but the plate needs {want}: the slicer did not apply the 3MF's own print settings. Pick a machine, process and filament "
                                "profile in Forge, or slice with the slicer that saved the file")
            except Exception:       # diagnostics only
                log.exception("could not read the G-code header of failed job %s", job_id)
            self._finish(job_id, "failed", msg[:500], exit_code=code, log_tail=tail)
            return

        produced = outdir / out_name
        note = None
        if not produced.is_file():
            found = sorted(outdir.rglob("*.3mf"), key=lambda p: p.stat().st_mtime, reverse=True)
            if not found:
                self._finish(job_id, "failed", "slicer exited successfully but wrote no 3MF into the output folder",
                             exit_code=code, log_tail=tail)
                return
            produced, note = found[0], f"expected {out_name} but found {found[0].name}"
        parsed = cli.parse_sliced_3mf(str(produced))
        if note:
            parsed["warnings"].append(note)
        t = parsed["totals"]
        if not parsed["plates"]:
            parsed["warnings"].append("no statistics were reported by the slicer; nothing is recorded as a result")
        self._finish(job_id, "completed", None, exit_code=code, log_tail=tail, output_3mf=str(produced),
                     result_json={**parsed, "statistics_source": "slicer output (Metadata/slice_info.config)"},
                     print_time_seconds=t.get("print_time_seconds"), filament_grams=t.get("filament_grams"),
                     filament_meters=t.get("filament_meters"))

    def _run_planned(self, job_id: int, inputs: dict[str, Any], work: Path, local: Path) -> None:
        """0.49.0: plate by plate, first slicer, back-up slicer, switch rule (see `runner`)."""
        run = PlannedRun(self, job_id, inputs, work, local)
        try:
            out = run.run()
        except Cancelled:
            self._finish(job_id, "cancelled", "cancelled by user", log_tail=run.log_tail)
            return
        good, failures = out["good"], out["failures"]
        attempts = run.attempts
        last_code = next((a.get("exit_code") for a in reversed(attempts) if "exit_code" in a), None)
        if failures:
            bits = []
            for p, why in sorted(failures.items()):
                bits.append(f"plate {p}: " + " | ".join(why) if p else "all plates: " + " | ".join(why))
            ok_bits = f". Plate(s) {', '.join(str(p) for p in sorted(good))} sliced fine" if good else ""
            partial = None
            if good:
                partial = {"sliced_plates": sorted(good), "outputs": {str(p): r["output_3mf"] for p, r in good.items()}}
            self._finish(job_id, "failed", ("; ".join(bits) + ok_bits)[:500], exit_code=last_code, log_tail=run.log_tail,
                         result_json={"engine_plan": _plan_public(run.plan), "attempts": attempts, "partial": partial})
            return
        order = sorted(good)
        merged = cli.merge_parsed([(f"plate {p}" if p else "all plates", good[p]["parsed"]) for p in order])
        if not merged["plates"]:
            merged["warnings"].append("no statistics were reported by the slicer; nothing is recorded as a result")
        used = sorted({good[p]["slicer"] for p in order})
        slicer_used = used[0] if len(used) == 1 else good[order[0]]["slicer"]
        notes = [f"{LABEL[good[p]['slicer']]} sliced plate {p}" for p in order] if len(used) > 1 else []
        t = merged["totals"]
        with self._sf() as s:
            j = s.get(SliceJob, job_id)
            j.slicer = slicer_used
            j.command_json = (good[order[0]].get("argv")) or None
            j.output_dir = str(work)
            s.commit()
        self._finish(job_id, "completed", None, exit_code=0, log_tail=run.log_tail, output_3mf=good[order[0]]["output_3mf"],
                     result_json={**merged, "statistics_source": "slicer output (Metadata/slice_info.config)", "slicer_used": slicer_used,
                                  "outputs": {str(p): good[p]["output_3mf"] for p in order}, "notes": notes,
                                  "switch_rule": out["rule"], "waste": run.measure(good), "attempts": attempts, "engine_plan": _plan_public(run.plan)},
                     print_time_seconds=t.get("print_time_seconds"), filament_grams=t.get("filament_grams"), filament_meters=t.get("filament_meters"))


def _plan_public(plan: dict[str, Any]) -> dict[str, Any]:
    """The plan as shown in results: no executable paths or profile contents."""
    return {k: plan.get(k) for k in ("primary", "fallback", "rule_applies", "rule", "plates", "per_plate", "native", "reason", "owner_choice")}
