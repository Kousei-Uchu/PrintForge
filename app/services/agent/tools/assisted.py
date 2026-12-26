"""Assisted-flow tools (0.49.2): the agent can read a product's Assisted model, preview what a slice would do, and start it, all through the same
service functions as the Assisted page. Reading and previewing are automatic; STARTING a slice needs the owner's approval (the approval card shows the plan:
which slicer, back-up, native copy or built plate, plates). The agent can never choose to skip the approval for a start.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.core.exceptions import ForgeError
from app.services.agent.tools.base import ToolContext, ToolError, ToolRegistry, tool
from app.services.production.service import jsonable

SLICER_RE = "^(auto|bambu_studio|orcaslicer)$"


def _plan(ctx: ToolContext, a: Any) -> dict[str, Any]:
    from app.services.assisted import slicing as slice_svc
    with ctx.db() as s:
        try:
            return jsonable(slice_svc.plan(s, ctx.cfg, ctx.rt.registry, a.product_id, slicer=a.slicer, printer_id=a.printer_id,
                                           machine_profile_id=a.machine_profile_id, process_profile_id=a.process_profile_id,
                                           reference_variant_id=a.reference_variant_id, exclude_object_ids=a.exclude_object_ids))
        except ForgeError as exc:
            raise ToolError(str(exc)) from exc


def register(reg: ToolRegistry) -> None:
    class Prod(BaseModel):
        product_id: int = Field(..., ge=1)

    @tool(reg, "get_assisted_model",
          "Read a product's Assisted-mode model: which file and objects it uses, colour slots and variant filaments. Empty when nobody has set the product up in Assisted mode yet.",
          Prod, "assisted", external_text=True)
    def get_model(ctx: ToolContext, a: Prod) -> Any:
        from app.services.assisted import service as svc
        with ctx.db() as s:
            try:
                return jsonable(svc.model_dict(s, a.product_id))
            except ForgeError as exc:
                raise ToolError(str(exc)) from exc

    class Slice(BaseModel):
        product_id: int = Field(..., ge=1)
        slicer: str = Field("auto", pattern=SLICER_RE, description="auto = decide from the file (Orca file -> Orca, Bambu file -> Bambu Studio, unknown -> Bambu first, other as back-up)")
        printer_id: int | None = None
        machine_profile_id: int | None = Field(None, description="only when the owner chose one; otherwise the file's own settings are used")
        process_profile_id: int | None = None
        reference_variant_id: int | None = None
        exclude_object_ids: list[int] = Field(default_factory=list)

    @tool(reg, "plan_assisted_slice",
          "Preview an Assisted slice WITHOUT starting it: which slicer and back-up, whether the file's own 3MF is copied or a plate is built, which plates, filaments per slot, "
          "warnings. Call this before start_assisted_slice and read the warnings.",
          Slice, "assisted", external_text=True)
    def plan_slice(ctx: ToolContext, a: Slice) -> Any:
        return _plan(ctx, a)

    def _summary(a: Slice) -> str:
        return (f"Start an Assisted slice of product #{a.product_id} (slicer: {a.slicer}"
                + (f", printer #{a.printer_id}" if a.printer_id else "") + (f", leaving off objects {a.exclude_object_ids}" if a.exclude_object_ids else "") + ")")

    @tool(reg, "start_assisted_slice",
          "Start an Assisted slice as a background slicing job (it slices a copy of the product's own 3MF where it can, plate by plate). Needs the owner's approval. "
          "Returns the slice job id; follow it with get_slicing_job_status. Run plan_assisted_slice first.",
          Slice, "assisted", default_level="approval", min_level="approval", mutates=True, summarise=_summary)
    def start_slice(ctx: ToolContext, a: Slice) -> Any:
        from app.services.assisted import slicing as slice_svc
        from app.services.slicing.service import job_dict
        with ctx.db() as s:
            try:
                job = slice_svc.start_slice(s, ctx.cfg, ctx.rt.registry, a.product_id, slicer=a.slicer, printer_id=a.printer_id,
                                            machine_profile_id=a.machine_profile_id, process_profile_id=a.process_profile_id,
                                            reference_variant_id=a.reference_variant_id, exclude_object_ids=a.exclude_object_ids, actor=ctx.actor_id)
            except ForgeError as exc:
                raise ToolError(str(exc)) from exc
            s.commit()
            out = jsonable(job_dict(job))
        ctx.rt.slice_manager.submit(out["id"])
        return {**out, "next": "poll get_slicing_job_status with this job id"}
