"""History and reports (Phase 8): synchronisation and scan history, the audit trail, and a printable production report."""
from __future__ import annotations

from html import escape
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import get_config, get_db
from app.core.config import AppConfig
from app.core.database import utcnow
from app.models.audit_log import AuditLog
from app.models.product import ShopifySyncRun
from app.models.scan import ScanRun
from app.services.production import service as prod

router = APIRouter(prefix="/api", tags=["history"])


def _sync(r: ShopifySyncRun) -> dict[str, Any]:
    return {"kind": "shopify_sync", "id": r.id, "status": r.status, "mode": r.mode, "started_at": r.started_at, "finished_at": r.finished_at,
            "summary": r.stats_json or {}, "error": r.error_text, "detail": f"shop {r.shop or '-'}, API {r.api_version or '-'}"}


def _scan(r: ScanRun) -> dict[str, Any]:
    return {"kind": "scan", "id": r.id, "status": r.status, "mode": r.mode, "started_at": r.started_at, "finished_at": r.finished_at,
            "summary": r.stats_json or {}, "error": r.error_text, "detail": ""}


@router.get("/history")
def history(kind: str = Query("all", pattern="^(all|shopify_sync|scan)$"), limit: int = Query(50, ge=1, le=200),
            db: Session = Depends(get_db)) -> dict:
    """Synchronisation and scan runs, newest first. Failed and interrupted runs are included, with the reason."""
    items: list[dict[str, Any]] = []
    if kind in ("all", "shopify_sync"):
        items += [_sync(r) for r in db.scalars(select(ShopifySyncRun).order_by(ShopifySyncRun.id.desc()).limit(limit))]
    if kind in ("all", "scan"):
        items += [_scan(r) for r in db.scalars(select(ScanRun).order_by(ScanRun.id.desc()).limit(limit))]
    items.sort(key=lambda x: x["started_at"].isoformat() if x["started_at"] else "", reverse=True)
    return {"items": items[:limit]}


@router.get("/audit")
def audit(db: Session = Depends(get_db), action: str | None = None, actor_type: str | None = None, limit: int = Query(100, ge=1, le=500)) -> dict:
    q = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
    if action:
        q = q.where(AuditLog.action.like(action.replace("*", "%")))
    if actor_type:
        q = q.where(AuditLog.actor_type == actor_type)
    return {"items": [{"id": a.id, "at": a.timestamp, "actor_type": a.actor_type, "actor_id": a.actor_id, "action": a.action,
                       "resource": f"{a.resource_type}:{a.resource_id}" if a.resource_type else None, "operation": a.operation_json,
                       "result": a.result_json} for a in db.scalars(q)]}


@router.get("/reports/production", response_class=HTMLResponse)
def production_report(db: Session = Depends(get_db), cfg: AppConfig = Depends(get_config)) -> HTMLResponse:
    """A self-contained, printable HTML report of production statistics and costs (print it to PDF from the browser)."""
    rows = prod.export_rows(db, None)
    a = prod.analytics(db)
    cols = ["product_title", "slicer", "printer", "estimated_time_seconds", "filament_weight_g", "units", "total_cost", "unit_cost", "currency",
            "cost_complete", "statistics_verified"]
    head = {"product_title": "Product", "slicer": "Slicer", "printer": "Printer", "estimated_time_seconds": "Est. time (h)", "filament_weight_g": "Est. filament (g)",
            "units": "Units", "total_cost": "Total cost", "unit_cost": "Unit cost", "currency": "Cur.", "cost_complete": "Complete?", "statistics_verified": "Stats verified?"}

    def cell(r: dict[str, Any], c: str) -> str:
        v = r.get(c)
        if c == "estimated_time_seconds" and v is not None:
            v = f"{float(v) / 3600:.2f}"
        if c in ("cost_complete", "statistics_verified"):
            v = "yes" if v else "NO"
        return escape("" if v is None else str(v))

    body = "".join("<tr>" + "".join(f"<td>{cell(r, c)}</td>" for c in cols) + "</tr>" for r in rows)
    mats = "".join(f"<li>{escape(k)}: {v} g</li>" for k, v in list(a["material_consumption_g"].items())[:15])
    unverified = not cfg.production.slicer_mapping_confirmed
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Forge production report</title>
<style>body{{font:14px system-ui,sans-serif;margin:24px;color:#111}}table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #ccc;padding:4px 6px;text-align:left;font-size:12px}}
th{{background:#f0f0f0}}.warn{{border:1px solid #c80;background:#fff6e0;padding:8px;margin:12px 0}}</style></head><body>
<h1>Forge production report</h1><p>Generated {utcnow().strftime('%Y-%m-%d %H:%M')} UTC. {escape(a['label'])}</p>
{'<div class="warn"><b>Statistics are unverified:</b> production.slicer_mapping_confirmed is false, so slicer fields have not been checked against a real slice.</div>' if unverified else ''}
<p>{a['statistics_records']} statistics record(s) for {a['products_with_statistics']} product(s). Average estimated print time:
{'-' if a['average_estimated_time_seconds'] is None else f"{a['average_estimated_time_seconds'] / 3600:.2f} h"}. Total estimated filament: {a['total_estimated_filament_g']} g.</p>
<h2>Estimated filament by material</h2><ul>{mats or '<li>none</li>'}</ul>
<h2>Records</h2><table><thead><tr>{''.join(f'<th>{head[c]}</th>' for c in cols)}</tr></thead><tbody>{body}</tbody></table>
<p>A cost marked NO is partial: a required input was missing, so its total is not a full cost.</p></body></html>"""
    return HTMLResponse(html)
