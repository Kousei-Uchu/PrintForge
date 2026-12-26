"""Plate-content tools. Analysing is read-mostly (it stores an analysis); confirming a plate is a person's decision and is not a tool."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.core.exceptions import InvalidOperationError, NotFoundError
from app.models.plates import PlateAnalysis
from app.services.agent.tools.base import ToolContext, ToolError, ToolRegistry, tool
from app.services.plates import service as svc


def _summary(r: PlateAnalysis) -> dict[str, Any]:
    a = r.analysis_json
    return {"analysis_id": r.id, "status": r.status, "needs_review": a["needs_review"], "review_reasons": a["review_reasons"][:6],
            "multi_product": a["multi_product"], "warnings": a["warnings"][:6],
            "groups": [{"key": g["key"], "names": g["names"][:4], "instances": g["instances"], "triangles": g["triangles"],
                        "product_id": (g["assignment"] or {}).get("product_id"), "method": (g["assignment"] or {}).get("method")}
                       for g in a["groups"]],
            "products": [{k: p.get(k) for k in ("product_id", "title", "sets", "status", "spare", "missing", "share")} for p in a["products"]],
            "unassigned": a["unassigned"],
            "note": "Rule-based reading of the project file; a person must confirm it before costs are calculated."}


def register(reg: ToolRegistry) -> None:
    class Analyse(BaseModel):
        source_kind: str = Field(..., pattern="^(slice_job|asset)$", description="slice_job or asset (a .3mf project or mesh file)")
        source_id: int = Field(..., ge=1)

    @tool(reg, "analyse_plate",
          "Work out what is on a plate: how many identical objects, which belong to one product instance, how many complete sets of "
          "each product, and whether several products share the plate. Stores the analysis; does not confirm it or create costs.",
          Analyse, "matching", external_text=True, mutates=True)
    def analyse_plate(ctx: ToolContext, a: Analyse) -> Any:
        with ctx.db() as s:
            try:
                row = svc.analyse_source(s, ctx.cfg, ctx.rt.registry, a.source_kind, a.source_id, actor=ctx.actor_id, actor_type="ai_tool_call")
            except (InvalidOperationError, NotFoundError) as exc:
                raise ToolError(str(exc)) from exc
            s.commit()
            return _summary(row)

    class GetPlate(BaseModel):
        analysis_id: int = Field(..., ge=1)

    @tool(reg, "get_plate_analysis", "Read a stored plate analysis. Read-only.", GetPlate, "matching", external_text=True)
    def get_plate_analysis(ctx: ToolContext, a: GetPlate) -> Any:
        with ctx.db() as s:
            r = s.get(PlateAnalysis, a.analysis_id)
            if r is None:
                raise ToolError("plate analysis not found")
            return _summary(r)
