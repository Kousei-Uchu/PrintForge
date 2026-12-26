"""Exact-duplicate detection (identical SHA-256). Geometric similarity is a separate, later feature."""
from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.asset import Asset


def duplicate_sha_subquery():
    """SHA-256 values shared by two or more currently available assets."""
    return (
        select(Asset.sha256)
        .where(Asset.sha256.is_not(None), Asset.availability_status == "available")
        .group_by(Asset.sha256)
        .having(func.count(Asset.id) > 1)
    )


def duplicate_counts(session: Session, shas: list[str]) -> dict[str, int]:
    """Number of available assets per sha, for the given shas."""
    if not shas:
        return {}
    rows = session.execute(
        select(Asset.sha256, func.count(Asset.id))
        .where(Asset.sha256.in_(shas), Asset.availability_status == "available")
        .group_by(Asset.sha256)
    ).all()
    return {sha: n for sha, n in rows}


def duplicate_groups(session: Session, limit: int = 100, offset: int = 0) -> tuple[int, list[dict[str, Any]]]:
    """Return (total_group_count, groups) ordered by wasted bytes, descending."""
    base = (
        select(
            Asset.sha256,
            func.count(Asset.id).label("n"),
            func.max(Asset.file_size).label("size"),
        )
        .where(Asset.sha256.is_not(None), Asset.availability_status == "available")
        .group_by(Asset.sha256)
        .having(func.count(Asset.id) > 1)
    )
    total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = session.execute(
        base.order_by(((func.count(Asset.id) - 1) * func.max(Asset.file_size)).desc(), Asset.sha256)
        .limit(limit).offset(offset)
    ).all()
    groups = []
    for sha, n, size in rows:
        assets = session.scalars(
            select(Asset).where(Asset.sha256 == sha, Asset.availability_status == "available")
            .order_by(Asset.virtual_path)
        ).all()
        groups.append({
            "sha256": sha,
            "count": n,
            "file_size": size,
            "wasted_bytes": (n - 1) * (size or 0),
            "assets": [
                {"id": a.id, "filename": a.filename, "virtual_path": a.virtual_path,
                 "source_type": a.source_type}
                for a in assets
            ],
        })
    return total, groups
