"""The library analyser: classify every asset, read what is inside, group projects (DECISIONS D59).

Runs in one background thread with a small pool of readers (files are read in parallel, the database is written by one thread, a batch at a time),
reports progress, can be cancelled and is safe to run again: only assets not yet analysed are read (unless forced), groups the owner confirmed or
ignored are never changed, and nothing on disk is touched.
"""
from __future__ import annotations

import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Callable

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.core import notify
from app.core.config import AppConfig
from app.models.asset import Asset
from app.models.library import ProjectGroup
from app.services.asset_indexer.formats import FormatRegistry
from app.services.library import classify as C
from app.services.library import grouping as G
from app.services.vision.images import open_asset

log = logging.getLogger("forge.library")
KEEP_META = ("application", "origin_app", "origin_version", "filament_slots", "object_filaments", "max_filaments_in_object", "plate_count",
             "printer_settings_id", "designer", "has_embedded_gcode", "has_geometry")


def _workers(cfg: AppConfig) -> int:
    from app.services.resources import workers
    return workers(cfg, cfg.library.analyse_workers)


def analyse_one(cfg: AppConfig, registry: FormatRegistry, row: dict[str, Any]) -> dict[str, Any]:
    """Classify one asset, reading only what is needed (a G-code file's head, a JSON file's head, a 3MF's index and settings). Never raises."""
    ext = (row["extension"] or "").lower()
    sniff: dict[str, Any] = {}
    note = None
    wants = ext == ".3mf" or ext in C._TOOLPATH or ext == ".json"
    if wants and row["availability"] == "available" and not C.in_slicer_folder(row["physical_path"]):
        try:
            a = SimpleNamespace(source_type=row["source_type"], physical_path=row["physical_path"], internal_path=row["internal_path"], extension=ext)
            f, size = open_asset(cfg, registry, a)
            with closing(f):
                if ext == ".3mf":
                    if size <= cfg.library.max_light_3mf_bytes:
                        sniff["threemf"] = C.light_3mf_info(f)
                elif ext == ".json":
                    sniff["json_preset"] = C.sniff_json(f.read(16384))
                else:
                    sniff["gcode"] = C.sniff_gcode(f.read(cfg.library.sniff_bytes), size)
        except Exception as exc:                  # unreadable here (missing drive, locked, corrupt): judged by name only
            note = f"contents not checked ({type(exc).__name__})"
    role, why = C.classify(row["filename"], ext, row["category"], row["physical_path"], row["meta"], sniff)
    info = sniff.get("threemf") or {}
    return {"id": row["id"], "print_role": role, "role_note": (why + (f"; {note}" if note else ""))[:200], "origin_app": info.get("origin_app") or (row["meta"] or {}).get("origin_app"),
            "meta": {k: info[k] for k in KEEP_META if k in info}}


def run_classify(s: Session, cfg: AppConfig, registry: FormatRegistry, *, force: bool = False, progress: Callable[[int, int], None] | None = None,
                 cancelled: Callable[[], bool] = lambda: False) -> dict[str, int]:
    q = select(Asset.id, Asset.filename, Asset.extension, Asset.category, Asset.physical_path, Asset.internal_path, Asset.source_type, Asset.metadata_json,
               Asset.availability_status).where(Asset.availability_status != "excluded").order_by(Asset.id)
    if not force:
        q = q.where(Asset.analysed_at.is_(None))
    rows = [{"id": r[0], "filename": r[1], "extension": r[2], "category": r[3], "physical_path": r[4], "internal_path": r[5], "source_type": r[6],
             "meta": r[7], "availability": r[8]} for r in s.execute(q).all()]
    counts: dict[str, int] = {}
    done = 0
    size = cfg.library.batch_size
    with ThreadPoolExecutor(max_workers=_workers(cfg)) as pool:
        for i in range(0, len(rows), size):
            if cancelled():
                break
            chunk = rows[i:i + size]
            results = list(pool.map(lambda r: analyse_one(cfg, registry, r), chunk))
            now = datetime.now(timezone.utc)
            metas = {r["id"]: r["meta"] for r in chunk}
            for res in results:
                old = metas.get(res["id"]) or {}
                s.execute(update(Asset).where(Asset.id == res["id"]).values(
                    print_role=res["print_role"], role_note=res["role_note"], origin_app=res["origin_app"], analysed_at=now,
                    metadata_json={**old, **res["meta"]} if res["meta"] else (old or None)))
                counts[res["print_role"]] = counts.get(res["print_role"], 0) + 1
            s.commit()
            done += len(chunk)
            if progress:
                progress(done, len(rows))
    return counts


def run_group(s: Session, cfg: AppConfig) -> dict[str, int]:
    """Propose project groups for every print-source asset. Confirmed and ignored groups keep their members; new copies that match one join it."""
    roots = [r for r in cfg.filesystem.scan_roots if r]
    q = select(Asset.id, Asset.filename, Asset.physical_path, Asset.internal_path, Asset.source_type, Asset.sha256, Asset.modified_at, Asset.file_size,
               Asset.project_group_id, Asset.group_role, Asset.role_note, Asset.print_role).where(Asset.print_role.in_(C.PRINT_SOURCE_ROLES), Asset.availability_status != "excluded")
    recs = s.execute(q).all()
    rows = [G.Row(id=r[0], filename=r[1], path=r[2], internal=r[3], sha=r[5], modified=r[6].timestamp() if r[6] else None, size=r[7], is_entry=r[4] == "archive_entry", kind=r[11] or "")
            for r in recs]
    cur = {r[0]: (r[8], r[9], r[10]) for r in recs}
    groups = G.group_rows(rows, roots)
    existing = {g.id: g for g in s.scalars(select(ProjectGroup)).all()}
    by_key: dict[str, list[ProjectGroup]] = {}
    for g in existing.values():
        by_key.setdefault(g.key, []).append(g)
    fixed_status = {gid for gid, g in existing.items() if g.status in ("confirmed", "ignored")}
    updates: list[dict[str, Any]] = []
    touched: set[int] = set()
    for gr in groups:
        member_ids = [r.id for r, _i, _ro in gr.rows]
        fixed_to = [cur[m][0] for m in member_ids if cur[m][0] in fixed_status]
        target: ProjectGroup | None = None
        if fixed_to:
            target = existing[max(set(fixed_to), key=fixed_to.count)]
        else:
            target = next((g for g in by_key.get(gr.key, []) if g.status in ("confirmed", "ignored")), None) or next((g for g in by_key.get(gr.key, []) if g.status == "proposed"), None)
        if target is None:
            target = ProjectGroup(name=gr.name[:200], key=gr.key[:300], status="proposed", origin="auto")
            s.add(target)
            s.flush()
            existing[target.id] = target
            by_key.setdefault(target.key, []).append(target)
        touched.add(target.id)
        for r, _ident, role in gr.rows:
            gid, grole, note = cur[r.id]
            if gid in fixed_status and gid != target.id:
                continue                                    # the owner placed it in another confirmed group: leave it there
            if note == "chosen by you" and grole == "primary":
                role = "primary"
            updates.append({"id": r.id, "project_group_id": target.id, "group_role": role})
        if target.status == "proposed":
            target.name, target.primary_asset_id = gr.name[:200], gr.primary_id
    if updates:
        s.execute(update(Asset), updates)
    # assets that are no longer print sources lose their group
    s.execute(update(Asset).where(Asset.project_group_id.is_not(None), Asset.print_role.not_in(C.PRINT_SOURCE_ROLES)).values(project_group_id=None, group_role=None))
    s.flush()
    counts = dict(s.execute(select(Asset.project_group_id, func.count()).where(Asset.project_group_id.is_not(None)).group_by(Asset.project_group_id)).all())
    for gid, g in list(existing.items()):
        n = counts.get(gid, 0)
        if n == 0 and g.status == "proposed":
            s.execute(delete(ProjectGroup).where(ProjectGroup.id == gid))
            continue
        g.file_count = n
    s.commit()
    roles = dict(s.execute(select(Asset.group_role, func.count()).where(Asset.group_role.is_not(None)).group_by(Asset.group_role)).all())
    return {"groups": len(groups), "primary": roles.get("primary", 0), "older_version": roles.get("older_version", 0), "duplicate": roles.get("duplicate", 0),
            "assets_grouped": len(updates)}


class LibraryAnalyser:
    """Runs classify and group in the background; poll `status()`."""

    def __init__(self, session_factory: Callable[[], Session], cfg: AppConfig, registry: FormatRegistry):
        self._sf, self._cfg, self._reg = session_factory, cfg, registry
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._status: dict[str, Any] = {"state": "idle"}

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._status)

    def _set(self, **kw: Any) -> None:
        with self._lock:
            self._status.update(kw)

    def start(self, steps: tuple[str, ...] = ("classify", "group"), force: bool = False) -> bool:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            self._cancel.clear()
            self._status = {"state": "running", "step": None, "done": 0, "total": 0, "result": {}, "error": None,
                            "started_at": datetime.now(timezone.utc).isoformat(), "workers": _workers(self._cfg)}
            self._thread = threading.Thread(target=self._run, args=(steps, force), name="forge-library-analyse", daemon=True)
            self._thread.start()
        return True

    def cancel(self) -> None:
        self._cancel.set()

    def wait(self, timeout: float | None = None) -> None:
        t = self._thread
        if t:
            t.join(timeout)

    @notify.announces
    def _run(self, steps: tuple[str, ...], force: bool) -> None:
        result: dict[str, Any] = {}
        try:
            with self._sf() as s:
                if "classify" in steps:
                    self._set(step="classify", done=0, total=0)
                    result["roles"] = run_classify(s, self._cfg, self._reg, force=force, progress=lambda d, t: self._set(done=d, total=t), cancelled=self._cancel.is_set)
                if "group" in steps and not self._cancel.is_set():
                    self._set(step="group", done=0, total=0)
                    result["groups"] = run_group(s, self._cfg)
            self._set(state="cancelled" if self._cancel.is_set() else "done", result=result, step=None, finished_at=datetime.now(timezone.utc).isoformat())
        except Exception as exc:
            log.exception("library analysis failed")
            self._set(state="failed", error=f"{type(exc).__name__}: {exc}", result=result)
