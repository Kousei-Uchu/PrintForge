"""The actions a script can take, in one place, validated, audited, with a dry-run mode (DECISIONS D60).

Every write a script makes is an *operation* (a name and arguments) sent here. With `dry_run` true an operation is only checked and described; nothing
changes. With it false the operation runs and is committed on its own, so one failing operation does not undo the others, and its error is reported beside it.
Most operations reuse the code the app's own screens use, so a script cannot do anything the app could not.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.core.exceptions import ForgeError, NotFoundError
from app.models.asset import Asset
from app.models.library import ProjectGroup
from app.models.product import Product
from app.models.slicing import SLICERS
from app.services.asset_indexer.formats import FormatRegistry
from app.services.library.classify import ROLES
from app.services.scripting import fileops


@dataclass
class Ctx:
    s: Session
    cfg: AppConfig
    registry: FormatRegistry
    state: Any
    dry_run: bool
    batch: str


def _asset(c: Ctx, aid: int) -> Asset:
    a = c.s.get(Asset, int(aid))
    if a is None:
        raise NotFoundError(f"asset {aid} not found")
    return a


def op_asset_set_role(c: Ctx, id: int, role: str, hidden: bool | None = None) -> dict[str, Any]:
    if role not in ROLES:
        raise ForgeError(f"role must be one of {', '.join(ROLES)}")
    a = _asset(c, id)
    if not c.dry_run:
        a.print_role, a.role_note = role, "set by you (script)"
        if hidden is not None:
            a.hidden = hidden
    return {"planned": f"{a.filename}: role {a.print_role} -> {role}" + (f", hidden={hidden}" if hidden is not None else "")}


def op_asset_hide(c: Ctx, id: int, hidden: bool = True) -> dict[str, Any]:
    a = _asset(c, id)
    if not c.dry_run:
        a.hidden = bool(hidden)
    return {"planned": f"{a.filename}: {'hide' if hidden else 'show'}"}


def op_asset_set_slicer(c: Ctx, id: int, slicer: str | None) -> dict[str, Any]:
    if slicer is not None and slicer not in SLICERS:
        raise ForgeError(f"slicer must be one of {', '.join(SLICERS)} (or None to go back to choosing from the file)")
    a = _asset(c, id)
    if not c.dry_run:
        a.preferred_slicer = slicer
    return {"planned": f"{a.filename}: slicer {a.preferred_slicer or 'from the file'} -> {slicer or 'from the file'}"}


def op_asset_move(c: Ctx, id: int, dest_dir: str, name: str | None = None) -> dict[str, Any]:
    r = fileops.move_asset(c.s, c.cfg, _asset(c, id), dest_dir, new_name=name, batch=c.batch, dry_run=c.dry_run)
    if r["status"] == "error":
        raise ForgeError(r["error"])
    return {"planned": f"move {r['from']} -> {r['to']}", **r}


def op_asset_quarantine(c: Ctx, id: int) -> dict[str, Any]:
    a = _asset(c, id)
    r = fileops.move_asset(c.s, c.cfg, a, fileops.quarantine_dir(c.cfg, c.batch), new_name=None, batch=c.batch, kind="quarantine", dry_run=c.dry_run)
    if r["status"] == "error":
        raise ForgeError(r["error"])
    return {"planned": f"quarantine {r['from']} -> {r['to']} (hidden, never deleted)", **r}


def op_files_undo(c: Ctx, batch: str) -> dict[str, Any]:
    res = fileops.undo_batch(c.s, c.cfg, batch, dry_run=c.dry_run)
    bad = [r for r in res if r["status"] == "error"]
    return {"planned": f"put back {len(res) - len(bad)} file(s) of batch {batch}" + (f"; {len(bad)} cannot be put back" if bad else ""), "moves": res}


def _lib() -> Any:
    from app.api.routes import library
    return library


def op_project_status(c: Ctx, id: int, status: str) -> dict[str, Any]:
    g = c.s.get(ProjectGroup, int(id))
    if g is None:
        raise NotFoundError(f"project {id} not found")
    if status not in ("proposed", "confirmed", "ignored"):
        raise ForgeError("status must be proposed, confirmed or ignored")
    if not c.dry_run:
        _lib().set_group_status(g.id, _lib().StatusIn(status=status), c.s)
    return {"planned": f"project '{g.name}': {g.status} -> {status}"}


def op_project_primary(c: Ctx, id: int, asset_id: int) -> dict[str, Any]:
    a = _asset(c, asset_id)
    if a.project_group_id != int(id):
        raise ForgeError("that asset is not in that project")
    if not c.dry_run:
        _lib().set_primary(int(id), _lib().PrimaryIn(asset_id=a.id), c.s)
    return {"planned": f"make {a.filename} the main copy of project {id}"}


def op_project_merge(c: Ctx, ids: list[int], into: int | None = None) -> dict[str, Any]:
    if len(set(ids)) < 2:
        raise ForgeError("merging needs at least two projects")
    if not c.dry_run:
        _lib().merge_groups(_lib().MergeIn(ids=list(ids), into=into), c.s)
    return {"planned": f"merge projects {sorted(set(ids))}" + (f" into {into}" if into else "")}


def op_project_move_asset(c: Ctx, asset_id: int, group_id: int | None) -> dict[str, Any]:
    a = _asset(c, asset_id)
    if group_id is not None and c.s.get(ProjectGroup, int(group_id)) is None:
        raise NotFoundError(f"project {group_id} not found")
    if not c.dry_run:
        _lib().move_asset(a.id, _lib().MoveIn(group_id=group_id), c.s)
    return {"planned": f"{a.filename}: project {a.project_group_id} -> {group_id}"}


def op_library_analyse(c: Ctx, steps: list[str] | None = None, force: bool = False) -> dict[str, Any]:
    steps = steps or ["classify", "group"]
    if any(x not in ("classify", "group") for x in steps):
        raise ForgeError("steps are 'classify' and 'group'")
    if not c.dry_run:
        c.state.library_analyser.start(tuple(steps), force)
    return {"planned": f"analyse the library ({', '.join(steps)}{', every file again' if force else ''})"}


def op_match_link(c: Ctx, product_id: int, asset_id: int, relationship: str | None = None, variant_id: int | None = None) -> dict[str, Any]:
    p, a = c.s.get(Product, int(product_id)), _asset(c, asset_id)
    if p is None:
        raise NotFoundError(f"product {product_id} not found")
    if not c.dry_run:
        from app.services.matching.confirmation import link_manual
        link_manual(c.s, p.id, a.id, relationship_type=relationship, variant_id=variant_id, actor="script")
    return {"planned": f"link {a.filename} to product '{p.title}'"}


def op_slice_queue(c: Ctx, product_id: int, slicer: str | None = None, printer_id: int | None = None, machine_profile_id: int | None = None,
                   process_profile_id: int | None = None, reference_variant_id: int | None = None) -> dict[str, Any]:
    from app.services.assisted import queue as queue_svc
    p = c.s.get(Product, int(product_id))
    if p is None:
        raise NotFoundError(f"product {product_id} not found")
    if c.dry_run:
        d = queue_svc.default_slicer(c.s, c.cfg, p.id) if not slicer else {"slicer": slicer, "reason": "given"}
        if not d["slicer"]:
            raise ForgeError(d["reason"])
        return {"planned": f"queue a slice of '{p.title}' with {d['slicer']} ({d['reason']})"}
    item = {"product_id": p.id, "slicer": slicer, "printer_id": printer_id, "machine_profile_id": machine_profile_id, "process_profile_id": process_profile_id,
            "reference_variant_id": reference_variant_id}
    res = queue_svc.enqueue(c.s, c.cfg, c.registry, c.state.slice_manager, [{k: v for k, v in item.items() if v is not None}], {})[0]
    if "error" in res:
        raise ForgeError(res["error"])
    return {"planned": f"queued slice of '{p.title}'", "job_id": res["job_id"], "slicer": res["slicer"]}


OPS: dict[str, Callable[..., dict[str, Any]]] = {
    "asset.set_role": op_asset_set_role, "asset.hide": op_asset_hide, "asset.set_slicer": op_asset_set_slicer, "asset.move": op_asset_move,
    "asset.quarantine": op_asset_quarantine, "files.undo": op_files_undo, "project.status": op_project_status, "project.primary": op_project_primary,
    "project.merge": op_project_merge, "project.move_asset": op_project_move_asset, "library.analyse": op_library_analyse, "match.link": op_match_link,
    "slice.queue": op_slice_queue,
}


def run_ops(s: Session, cfg: AppConfig, registry: FormatRegistry, state: Any, ops: list[dict[str, Any]], *, dry_run: bool, batch: str) -> list[dict[str, Any]]:
    c = Ctx(s, cfg, registry, state, dry_run, batch)
    out: list[dict[str, Any]] = []
    for i, op in enumerate(ops):
        name = op.get("op")
        res: dict[str, Any] = {"i": i, "op": name}
        h = OPS.get(name or "")
        try:
            if h is None:
                raise ForgeError(f"unknown action '{name}'. Known: {', '.join(sorted(OPS))}")
            r = h(c, **(op.get("args") or {}))
            res.update(ok=True, **r)
            s.rollback() if dry_run else s.commit()
        except TypeError as exc:
            s.rollback()
            res.update(ok=False, error=f"wrong arguments for {name}: {exc}")
        except HTTPException as exc:
            s.rollback()
            res.update(ok=False, error=str(exc.detail))
        except ForgeError as exc:
            s.rollback()
            res.update(ok=False, error=str(exc))
        out.append(res)
    return out
