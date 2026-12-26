"""Library clean-up: classify, group projects, review groups (DECISIONS D59). Nothing here moves or deletes a file."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.api.dependencies import get_db
from app.core.exceptions import ForgeError
from app.models.asset import Asset
from app.models.audit_log import record_audit
from app.models.library import ProjectGroup
from app.services.library import grouping
from app.services.library.classify import PRINT_SOURCE_ROLES, ROLES

router = APIRouter(prefix="/api/library", tags=["library"])


class AnalyseIn(BaseModel):
    steps: list[Literal["classify", "group"]] = Field(default_factory=lambda: ["classify", "group"])
    force: bool = Field(False, description="read every asset again, not only the ones not analysed yet")


@router.post("/analyse", status_code=202)
def start_analyse(body: AnalyseIn, request: Request) -> dict[str, Any]:
    started = request.app.state.library_analyser.start(tuple(body.steps), body.force)
    return {"started": started, "status": request.app.state.library_analyser.status()}


@router.get("/analyse")
def analyse_status(request: Request) -> dict[str, Any]:
    return request.app.state.library_analyser.status()


@router.post("/analyse/cancel")
def analyse_cancel(request: Request) -> dict[str, Any]:
    request.app.state.library_analyser.cancel()
    return request.app.state.library_analyser.status()


@router.get("/summary")
def summary(db: Session = Depends(get_db)) -> dict[str, Any]:
    total = db.scalar(select(func.count(Asset.id))) or 0
    roles = dict(db.execute(select(Asset.print_role, func.count()).group_by(Asset.print_role)).all())
    unanalysed = db.scalar(select(func.count(Asset.id)).where(Asset.analysed_at.is_(None))) or 0
    gstat = dict(db.execute(select(ProjectGroup.status, func.count()).group_by(ProjectGroup.status)).all())
    grole = dict(db.execute(select(Asset.group_role, func.count()).where(Asset.group_role.is_not(None)).group_by(Asset.group_role)).all())
    visible = db.scalar(select(func.count(Asset.id)).where(
        or_(Asset.print_role.is_(None), Asset.print_role.in_(PRINT_SOURCE_ROLES)), Asset.hidden.is_(False),
        or_(Asset.group_role.is_(None), Asset.group_role.in_(("primary", "member"))))) or 0
    return {"assets": total, "unanalysed": unanalysed, "roles": {k or "not analysed": v for k, v in roles.items()}, "groups": gstat,
            "group_roles": grole, "shown_as_sources": visible, "weeded_out": total - visible}


def _group_dict(db: Session, g: ProjectGroup, with_counts: bool = True) -> dict[str, Any]:
    out: dict[str, Any] = {"id": g.id, "name": g.name, "key": g.key, "status": g.status, "origin": g.origin, "file_count": g.file_count,
                           "primary_asset_id": g.primary_asset_id, "notes": g.notes}
    if with_counts:
        roles = dict(db.execute(select(Asset.group_role, func.count()).where(Asset.project_group_id == g.id).group_by(Asset.group_role)).all())
        kinds = dict(db.execute(select(Asset.source_type, func.count()).where(Asset.project_group_id == g.id).group_by(Asset.source_type)).all())
        newest = db.scalar(select(func.max(Asset.modified_at)).where(Asset.project_group_id == g.id))
        out.update(roles=roles, locations=kinds, newest_modified=newest)
        if g.primary_asset_id:
            p = db.get(Asset, g.primary_asset_id)
            out["primary_name"] = p.filename if p else None
    return out


@router.get("/groups")
def list_groups(status: Literal["proposed", "confirmed", "ignored"] | None = None, q: str | None = None, min_files: int = Query(1, ge=1),
                sort: Literal["name", "files", "newest"] = "name", page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
                db: Session = Depends(get_db)) -> dict[str, Any]:
    stmt = select(ProjectGroup).where(ProjectGroup.file_count >= min_files)
    if status:
        stmt = stmt.where(ProjectGroup.status == status)
    if q:
        stmt = stmt.where(ProjectGroup.name.icontains(q, autoescape=True))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    order = {"name": func.lower(ProjectGroup.name).asc(), "files": ProjectGroup.file_count.desc(), "newest": ProjectGroup.updated_at.desc()}[sort]
    rows = db.scalars(stmt.order_by(order, ProjectGroup.id).limit(page_size).offset((page - 1) * page_size)).all()
    return {"total": total, "page": page, "page_size": page_size, "items": [_group_dict(db, g) for g in rows]}


@router.get("/groups/{group_id}")
def get_group(group_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    g = db.get(ProjectGroup, group_id)
    if g is None:
        raise HTTPException(404, "group not found")
    members = db.scalars(select(Asset).where(Asset.project_group_id == g.id).order_by(
        func.coalesce(Asset.group_role, "z"), Asset.filename)).all()
    return {**_group_dict(db, g), "members": [
        {"id": a.id, "filename": a.filename, "extension": a.extension, "group_role": a.group_role, "role_note": a.role_note, "physical_path": a.physical_path,
         "internal_path": a.internal_path, "source_type": a.source_type, "file_size": a.file_size, "modified_at": a.modified_at, "sha256": (a.sha256 or "")[:12],
         "origin_app": a.origin_app, "print_role": a.print_role} for a in members]}


class StatusIn(BaseModel):
    status: Literal["proposed", "confirmed", "ignored"]


@router.post("/groups/{group_id}/status")
def set_group_status(group_id: int, body: StatusIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    g = db.get(ProjectGroup, group_id)
    if g is None:
        raise HTTPException(404, "group not found")
    g.status = body.status
    if body.status != "proposed":
        g.origin = "user"
    record_audit(db, actor_type="user", action="library.group_status", resource_type="project_group", resource_id=g.id, operation={"status": body.status})
    db.commit()
    return _group_dict(db, g)


class ConfirmAllIn(BaseModel):
    ids: list[int] | None = Field(None, description="only these groups; empty = every proposed group")
    min_files: int = 1


@router.post("/groups/confirm-all")
def confirm_all(body: ConfirmAllIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    stmt = update(ProjectGroup).where(ProjectGroup.status == "proposed", ProjectGroup.file_count >= body.min_files)
    if body.ids:
        stmt = stmt.where(ProjectGroup.id.in_(body.ids))
    n = db.execute(stmt.values(status="confirmed", origin="user")).rowcount
    record_audit(db, actor_type="user", action="library.confirm_all", resource_type="project_group", resource_id=None, operation={"confirmed": n, "ids": body.ids})
    db.commit()
    return {"confirmed": n}


class PrimaryIn(BaseModel):
    asset_id: int


@router.post("/groups/{group_id}/primary")
def set_primary(group_id: int, body: PrimaryIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Make this copy the main one, instead of the newest. Other copies of the same file become older versions or duplicates."""
    g = db.get(ProjectGroup, group_id)
    a = db.get(Asset, body.asset_id)
    if g is None or a is None or a.project_group_id != g.id:
        raise HTTPException(404, "that asset is not in this group")
    ident = grouping.norm_key(a.filename.rsplit(".", 1)[0]) + a.extension.lower()
    for o in db.scalars(select(Asset).where(Asset.project_group_id == g.id)).all():
        if o.id == a.id:
            o.group_role, o.role_note = "primary", "chosen by you"
        elif grouping.norm_key(o.filename.rsplit(".", 1)[0]) + o.extension.lower() == ident:
            o.group_role = "duplicate" if (o.sha256 and o.sha256 == a.sha256) else "older_version"
            if o.role_note == "chosen by you":
                o.role_note = None
    g.primary_asset_id = a.id
    record_audit(db, actor_type="user", action="library.set_primary", resource_type="project_group", resource_id=g.id, operation={"asset_id": a.id})
    db.commit()
    return get_group(g.id, db)


class MoveIn(BaseModel):
    group_id: int | None = Field(None, description="the group to put it in; null takes it out of any group")


@router.post("/assets/{asset_id}/group")
def move_asset(asset_id: int, body: MoveIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    a = db.get(Asset, asset_id)
    if a is None:
        raise HTTPException(404, "asset not found")
    old = a.project_group_id
    if body.group_id is not None and db.get(ProjectGroup, body.group_id) is None:
        raise HTTPException(404, "group not found")
    a.project_group_id = body.group_id
    a.group_role, a.role_note = ("member", "placed by you") if body.group_id is not None else (None, a.role_note)
    for gid in {old, body.group_id} - {None}:
        n = db.scalar(select(func.count(Asset.id)).where(Asset.project_group_id == gid, Asset.id != (a.id if gid != body.group_id else -1))) or 0
        g = db.get(ProjectGroup, gid)
        if g is not None:
            g.file_count = n + (1 if gid == body.group_id else 0)
    record_audit(db, actor_type="user", action="library.move_asset", resource_type="asset", resource_id=a.id, operation={"from": old, "to": body.group_id})
    db.commit()
    return {"asset_id": a.id, "group_id": a.project_group_id, "group_role": a.group_role}


class MergeIn(BaseModel):
    ids: list[int] = Field(min_length=2)
    into: int | None = None


@router.post("/groups/merge")
def merge_groups(body: MergeIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    ids = sorted(set(body.ids))
    groups = {g.id: g for g in db.scalars(select(ProjectGroup).where(ProjectGroup.id.in_(ids))).all()}
    if len(groups) != len(ids):
        raise HTTPException(404, "a group was not found")
    target = body.into if body.into in groups else ids[0]
    others = [i for i in ids if i != target]
    db.execute(update(Asset).where(Asset.project_group_id.in_(others)).values(project_group_id=target))
    for i in others:
        db.delete(groups[i])
    db.flush()
    groups[target].file_count = db.scalar(select(func.count(Asset.id)).where(Asset.project_group_id == target)) or 0
    groups[target].status, groups[target].origin = "confirmed", "user"
    record_audit(db, actor_type="user", action="library.merge_groups", resource_type="project_group", resource_id=target, operation={"merged": others})
    db.commit()
    return _group_dict(db, groups[target])


class RoleIn(BaseModel):
    role: str
    hidden: bool | None = None


@router.post("/assets/{asset_id}/role")
def set_role(asset_id: int, body: RoleIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Overrule the guess: say what a file really is (or hide it)."""
    if body.role not in ROLES:
        raise ForgeError(f"role must be one of {', '.join(ROLES)}")
    a = db.get(Asset, asset_id)
    if a is None:
        raise HTTPException(404, "asset not found")
    a.print_role, a.role_note = body.role, "set by you"
    if body.hidden is not None:
        a.hidden = body.hidden
    record_audit(db, actor_type="user", action="library.set_role", resource_type="asset", resource_id=a.id, operation={"role": body.role, "hidden": body.hidden})
    db.commit()
    return {"id": a.id, "print_role": a.print_role, "hidden": bool(a.hidden)}
