"""Shopify write-back tools (spec 7.5, 17.4: updating Shopify metafields requires approval).

The agent can PREVIEW a plan (local only, writes nothing) and ask to APPLY one. Applying always needs the user's approval
(built-in minimum level) and only works when the operator and the user have already enabled write-back; the agent cannot
enable it. Only the forge.* metafields are ever written.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.models.writeback import ShopifyWritebackRun
from app.services.agent.tools.base import NoArgs, ToolContext, ToolError, ToolRegistry, tool
from app.services.shopify import writeback as wb
from app.core.exceptions import ForgeError


def _brief(item: dict[str, Any]) -> dict[str, Any]:
    return {"product_id": item["product_id"], "title": item["title"][:100], "status": item["status"],
            "fields": [{"key": f["key"], "action": f["action"], "value": f["value"], "reason": f.get("reason")} for f in item["fields"]
                       if f["action"] != "unchanged"][:8]}


def register(reg: ToolRegistry) -> None:
    @tool(reg, "get_shopify_writeback_status",
          "Whether writing Forge data to Shopify is enabled and approved, the metafields involved, and the latest plan/run. Read-only.",
          NoArgs, "shopify")
    def status(ctx: ToolContext, a: NoArgs) -> Any:
        with ctx.db() as s:
            ok, why = wb.writes_allowed(ctx.cfg, s)
            last = s.query(ShopifyWritebackRun).order_by(ShopifyWritebackRun.id.desc()).first()
            if last is not None:
                wb.reconcile_run(s, last)
            return {"writes_allowed": ok, "why_not": why, "namespace": wb.NAMESPACE,
                    "metafields": [{"key": f.key, "type": f.type} for f in wb.FIELDS],
                    "slicer_numbers_confirmed": ctx.cfg.production.slicer_mapping_confirmed,
                    "latest_run": None if last is None else {"id": last.id, "status": last.status, "summary": last.summary_json,
                                                             "error": last.error_text}}

    class Preview(BaseModel):
        product_ids: list[int] = Field(default_factory=list, max_length=200, description="limit the plan to these products; empty = every product with a recommended configuration")

    @tool(reg, "preview_shopify_writeback",
          "Work out which product metafields Forge WOULD write to Shopify and show the values. Uses local data only and writes nothing; "
          "works even while write-back is disabled. Returns a plan id that apply_shopify_writeback can use.",
          Preview, "shopify", external_text=True)
    def preview(ctx: ToolContext, a: Preview) -> Any:
        with ctx.db() as s:
            run = wb.create_plan(s, ctx.cfg, a.product_ids or None, actor_type="ai_tool_call", actor_id=ctx.actor_id)
            s.commit()
            items = run.plan_json["items"]
            ok, why = wb.writes_allowed(ctx.cfg, s)
            return {"plan_id": run.id, "summary": run.summary_json, "writes_currently_allowed": ok, "why_not": why,
                    "items": [_brief(i) for i in items if i["status"] != "nothing_to_do"][:20],
                    "note": "Nothing has been sent to Shopify. Applying needs the user's approval."}

    class Apply(BaseModel):
        plan_id: int = Field(..., ge=1, description="a plan id returned by preview_shopify_writeback")

    @tool(reg, "apply_shopify_writeback",
          "Write the values in a previewed plan to Shopify product metafields (namespace forge). Needs the user's approval. "
          "Existing values changed in Shopify since Forge last wrote them are never overwritten. Runs as a background job.",
          Apply, "shopify", default_level="approval", min_level="approval", mutates=True,
          summarise=lambda a: f"Write the Forge production data in plan #{a.plan_id} to Shopify product metafields (namespace 'forge'). "
                              "Review the plan on the Products page first.")
    def apply(ctx: ToolContext, a: Apply) -> Any:
        try:
            job_id = wb.start_run(ctx.rt.engine, ctx.rt.sf, ctx.cfg, a.plan_id, approved_by=f"user (approved AI request, {ctx.actor_id})",
                                  actor_type="ai_tool_call", origin="ai_tool_call", session_id=ctx.session_id, parent_job_id=ctx.job_id)
        except ForgeError as exc:
            raise ToolError(str(exc)) from exc
        return {"job_id": job_id, "run_id": a.plan_id, "status": "queued", "next": "Use get_job_status to follow progress."}
