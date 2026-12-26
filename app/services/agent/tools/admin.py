"""Job administration tools and the human-approval request."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.exceptions import ForgeError
from app.models.agent import AgentApproval, AgentJob
from app.services.agent.tools.base import ToolContext, ToolError, ToolRegistry, tool
from app.services.jobs.engine import job_to_dict


def register(reg: ToolRegistry) -> None:
    class JobId(BaseModel):
        job_id: int = Field(..., ge=1)

    @tool(reg, "get_job_status", "Status, progress, stage, result or error of a background job, with its child jobs and pending approvals.",
          JobId, "admin", external_text=True)
    def get_job_status(ctx: ToolContext, a: JobId) -> Any:
        with ctx.db() as s:
            j = s.get(AgentJob, a.job_id)
            if j is None:
                raise ToolError("job not found")
            d = job_to_dict(j)
            d["checkpoints"] = {k: (v or {}).get("state") for k, v in (j.checkpoints_json or {}).items()}
            kids = s.scalars(select(AgentJob).where(AgentJob.parent_job_id == j.id).order_by(AgentJob.id).limit(60)).all()
            d["children"] = [{"id": k.id, "status": k.status, "description": k.description[:100], "progress": k.progress,
                              "error": (k.error_json or {}).get("message")} for k in kids]
            d["pending_approvals"] = [{"id": ap.id, "summary": ap.summary} for ap in s.scalars(
                select(AgentApproval).where(AgentApproval.job_id == j.id, AgentApproval.status == "pending"))]
            if d.get("result") and len(str(d["result"])) > 3000:
                d["result"] = {"note": "result is large; see the summary fields", "summary": (d["result"] or {}).get("summary")}
            return d

    @tool(reg, "cancel_job", "Cancel a queued, paused or running job (and its child jobs). Cannot cancel the conversation turn that is running this call.",
          JobId, "admin", mutates=True)
    def cancel_job(ctx: ToolContext, a: JobId) -> Any:
        if a.job_id == ctx.job_id:
            raise ToolError("you cannot cancel the job that is running this conversation")
        try:
            return ctx.rt.engine.cancel(a.job_id, reason="cancelled by the agent at the user's request", actor="agent")
        except ForgeError as exc:
            raise ToolError(str(exc)) from exc

    @tool(reg, "retry_job", "Retry a failed job. Finished stages are kept, so it resumes at the stage that failed.",
          JobId, "admin", mutates=True)
    def retry_job(ctx: ToolContext, a: JobId) -> Any:
        try:
            j = ctx.rt.engine.retry(a.job_id)
        except ForgeError as exc:
            raise ToolError(str(exc)) from exc
        return {"job_id": j["id"], "status": j["status"], "retry_count": j["retry_count"]}

    class ApprovalAsk(BaseModel):
        summary: str = Field(..., min_length=5, max_length=600, description="what you want to do and why, in plain words")
        details: dict[str, Any] | None = Field(None, description="optional structured details shown to the user")

    @tool(reg, "request_user_approval",
          "Ask the user to approve a plan or an action before you go ahead. The conversation pauses until they decide; the result says whether they approved.",
          ApprovalAsk, "admin", default_level="approval", min_level="approval",
          summarise=lambda a: a.summary)
    def request_approval(ctx: ToolContext, a: ApprovalAsk) -> Any:
        return {"approved": True, "note": "The user approved. Continue with what you proposed."}

    class AskOwner(BaseModel):
        question: str = Field(..., min_length=5, max_length=600, description="one specific question, in plain words, with what you already tried or found")
        options: list[str] | None = Field(None, max_length=6, description="optional suggested answers the owner can type or pick")

    @tool(reg, "ask_owner",
          "When you are stuck or a choice is the owner's to make (which file, which slicer, which variant, what a part is), STOP and ask. The conversation pauses until the "
          "owner answers; the result holds their typed answer, or says they declined. Ask one specific question at a time; do not use it for things a tool can tell you.",
          AskOwner, "admin", default_level="approval", min_level="approval",
          summarise=lambda a: "QUESTION: " + a.question + ((" (suggestions: " + "; ".join(a.options) + ")") if a.options else ""))
    def ask_owner(ctx: ToolContext, a: AskOwner) -> Any:
        from app.models.agent import AgentApproval
        with ctx.db() as s:
            rows = s.scalars(select(AgentApproval).where(AgentApproval.job_id == ctx.job_id, AgentApproval.action == "ask_owner",
                                                         AgentApproval.status == "approved").order_by(AgentApproval.id.desc())).all()
            for ap in rows:
                if ((ap.details_json or {}).get("arguments") or {}).get("question") == a.question:
                    note = (ap.decision_note or "").strip()
                    return {"answer": note or "(the owner pressed Approve without typing an answer; treat that as yes / go ahead)"}
        return {"answer": "(no answer was recorded)"}

    class ListJobs(BaseModel):
        status: str | None = Field(None, description="e.g. failed, completed, awaiting_approval")
        limit: int = Field(15, ge=1, le=40)

    @tool(reg, "list_jobs", "List recent background jobs, newest first.", ListJobs, "admin")
    def list_jobs(ctx: ToolContext, a: ListJobs) -> Any:
        with ctx.db() as s:
            q = select(AgentJob).order_by(AgentJob.id.desc()).limit(a.limit)
            if a.status:
                q = q.where(AgentJob.status == a.status)
            return {"items": [{"id": j.id, "task_type": j.task_type, "status": j.status, "description": j.description[:100],
                               "progress": j.progress, "parent_job_id": j.parent_job_id} for j in s.scalars(q)]}

    class RunAutopilot(BaseModel):
        steps: list[str] | None = Field(None, description="subset of: presets, scan, analyse, shopify, match, models, joints, slice, render; omitted = all the steps set in the configuration")
        product_ids: list[int] = Field(default_factory=list, max_length=5000, description="only these products; empty = all products")

    @tool(reg, "run_autopilot",
          "Start the whole pipeline in the background: read the slicers' presets, scan the library folders, analyse files, sync Shopify, match files to products "
          "(confirming only clear matches), save product models, detect and confirm joints, slice, render, then write a report and notify the owner. "
          "Returns a job id at once; use get_autopilot_status to follow it.",
          RunAutopilot, "admin", mutates=True)
    def run_autopilot(ctx: ToolContext, a: RunAutopilot) -> Any:
        from app.services.autopilot import STEPS, AutopilotInput
        bad = [x for x in (a.steps or []) if x not in STEPS]
        if bad:
            raise ToolError(f"unknown step(s) {bad}; steps are {', '.join(STEPS)}")
        with ctx.db() as s:
            live = s.scalar(select(AgentJob.id).where(AgentJob.task_type == "autopilot", AgentJob.status.notin_(("completed", "failed", "cancelled"))))
        if live:
            raise ToolError(f"autopilot is already running (job {live})")
        data = AutopilotInput(steps=a.steps, product_ids=a.product_ids).model_dump()
        return {"job_id": ctx.rt.enqueue(ctx, "autopilot", data), "inputs_used": data}

    class NoArgs(BaseModel):
        pass

    @tool(reg, "get_autopilot_status", "Where the latest autopilot run is: step, progress, and, once finished, the headline numbers and what needs the owner.", NoArgs, "admin")
    def autopilot_status(ctx: ToolContext, a: NoArgs) -> Any:
        with ctx.db() as s:
            j = s.scalar(select(AgentJob).where(AgentJob.task_type == "autopilot").order_by(AgentJob.id.desc()).limit(1))
            if j is None:
                return {"job": None}
            r = j.result_json or {}
            return {"job_id": j.id, "status": j.status, "stage": j.current_stage, "progress": j.progress, "recent": (j.events_json or [])[-5:],
                    "summary": r.get("headline"), "counts": r.get("counts"), "needs_you": (r.get("needs_you") or [])[:20],
                    "problems": (r.get("problems") or [])[:20], "report_file": r.get("report_file")}
