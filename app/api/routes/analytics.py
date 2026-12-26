"""Analytics overview (Phase 7): how far the catalogue has got, what production looks like, how jobs are doing.
Everything production-related is a slicer ESTIMATE or a calculated cost; nothing here is measured."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.dependencies import get_db
from app.core.database import utcnow
from app.models.agent import AgentApproval, AgentJob
from app.models.asset import Asset
from app.models.matching import ProductAsset
from app.models.product import Product
from app.models.production import PrintStatistics, ProductionCost, Printer, Filament
from app.services.production import service as prod

router = APIRouter(prefix="/api/analytics", tags=["analytics"])

TIME_BUCKETS = [("under 1 h", 0, 3600), ("1-3 h", 3600, 10800), ("3-6 h", 10800, 21600), ("6-12 h", 21600, 43200), ("over 12 h", 43200, None)]


@router.get("/overview")
def overview(db: Session = Depends(get_db)) -> dict[str, Any]:
    n = lambda q: db.scalar(q) or 0  # noqa: E731
    products = n(select(func.count()).select_from(Product))
    with_model = n(select(func.count(func.distinct(ProductAsset.product_id))).where(ProductAsset.status == "confirmed"))
    with_stats = n(select(func.count(func.distinct(PrintStatistics.product_id))).where(PrintStatistics.product_id.is_not(None)))
    costed = n(select(func.count(func.distinct(PrintStatistics.product_id))).join(ProductionCost, ProductionCost.statistics_id == PrintStatistics.id)
               .where(PrintStatistics.product_id.is_not(None), ProductionCost.is_complete.is_(True)))
    funnel = [{"step": "Products in the Shopify copy", "count": products}, {"step": "with a confirmed model file", "count": with_model},
              {"step": "sliced (statistics recorded)", "count": with_stats}, {"step": "with a complete cost", "count": costed}]
    times = [t for t in db.scalars(select(PrintStatistics.estimated_time_seconds)) if t is not None]
    hist = [{"label": lab, "count": sum(1 for t in times if t >= lo and (hi is None or t < hi))} for lab, lo, hi in TIME_BUCKETS]
    since = utcnow() - timedelta(days=30)
    by_status = dict(db.execute(select(AgentJob.status, func.count()).where(AgentJob.created_at >= since, AgentJob.task_type != "agent_run")
                                .group_by(AgentJob.status)).all())
    by_type = dict(db.execute(select(AgentJob.task_type, func.count()).where(AgentJob.created_at >= since, AgentJob.task_type != "agent_run")
                              .group_by(AgentJob.task_type)).all())
    failures = [{"id": j.id, "task_type": j.task_type, "message": (j.error_json or {}).get("message"), "at": j.updated_at}
                for j in db.scalars(select(AgentJob).where(AgentJob.status == "failed").order_by(AgentJob.id.desc()).limit(5))]
    return {
        "label": "Slicer estimates and calculated costs only; nothing is measured from a printer.",
        "funnel": funnel,
        "matching": dict(db.execute(select(ProductAsset.status, func.count()).group_by(ProductAsset.status)).all()),
        "assets": {"total": n(select(func.count()).select_from(Asset)),
                   "by_availability": dict(db.execute(select(Asset.availability_status, func.count()).group_by(Asset.availability_status)).all())},
        "print_time_buckets": hist,
        "production": prod.analytics(db),
        "equipment": {"printers": n(select(func.count()).select_from(Printer).where(Printer.is_active.is_(True))),
                      "filaments": n(select(func.count()).select_from(Filament).where(Filament.is_active.is_(True)))},
        "jobs_last_30_days": {"by_status": by_status, "by_task_type": by_type, "recent_failures": failures},
        "pending_approvals": n(select(func.count()).select_from(AgentApproval).where(AgentApproval.status == "pending")),
    }
