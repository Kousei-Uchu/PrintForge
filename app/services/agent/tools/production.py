"""Printers/materials, slicing and production tools."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select

from app.core.exceptions import ForgeError
from app.models.agent import AgentJob
from app.models.asset import Asset
from app.models.product import Product
from app.models.production import Filament, PrintStatistics, Printer, ProductionCost, ProductRecommendation
from app.models.slicing import SLICERS, SliceJob, SlicerProfile
from app.services.agent import memory
from app.services.agent.tools.base import NoArgs, ToolContext, ToolError, ToolRegistry, tool
from app.services.environment import detect_slicers
from app.services.production import service as prod
from app.services.slicing import service as slicing

Page = Field(1, ge=1)


def default_slicer(cfg: Any, preferred: str | None = None) -> str:
    det = detect_slicers(cfg)
    if preferred and det.get(preferred, {}).get("enabled") and det[preferred]["found"]:
        return preferred
    ordered = sorted(SLICERS, key=lambda k: not getattr(cfg.slicers, k).default)
    for k in ordered:
        if det[k]["enabled"] and det[k]["found"]:
            return k
    raise ToolError("no slicer is installed and enabled; set slicers.<name>.executable in config.yaml")


def fill_slice_defaults(s: Any, cfg: Any, a: Any) -> dict[str, Any]:
    """Make a slice request explicit by filling anything unspecified from saved preferences. The job input is the record."""
    prefs = memory.get_preferences(s)
    slicer = a.slicer if a.slicer else default_slicer(cfg, prefs.get("default_slicer"))
    profile_ids = list(a.profile_ids) if a.profile_ids else [
        pid for pid in prefs.get("default_profile_ids", []) if (p := s.get(SlicerProfile, pid)) and p.slicer == slicer]
    return {"slicer": slicer, "profile_ids": profile_ids,
            "printer_id": a.printer_id if a.printer_id is not None else prefs.get("default_printer_id"),
            "filament_ids": list(a.filament_ids) if a.filament_ids else list(prefs.get("default_filament_ids", [])),
            "plate": a.plate, "units": a.units, "fresh": a.fresh}


def register(reg: ToolRegistry) -> None:
    # ------------------------------------------------------------------ printers and materials
    class ListPrinters(BaseModel):
        include_inactive: bool = False

    @tool(reg, "list_printers", "List the printers Forge knows (cost inputs included). Read-only.", ListPrinters, "equipment")
    def list_printers(ctx: ToolContext, a: ListPrinters) -> Any:
        with ctx.db() as s:
            q = select(Printer).order_by(Printer.name)
            if not a.include_inactive:
                q = q.where(Printer.is_active.is_(True))
            return {"items": [prod.printer_dict(p) for p in s.scalars(q)]}

    class PrinterId(BaseModel):
        printer_id: int = Field(..., ge=1)

    @tool(reg, "get_printer_profile", "Get one printer's details.", PrinterId, "equipment")
    def get_printer(ctx: ToolContext, a: PrinterId) -> Any:
        with ctx.db() as s:
            p = s.get(Printer, a.printer_id)
            if p is None:
                raise ToolError("printer not found")
            return prod.printer_dict(p)

    @tool(reg, "list_filaments", "List filaments (price per gram included). Read-only.", ListPrinters, "equipment")
    def list_filaments(ctx: ToolContext, a: ListPrinters) -> Any:
        with ctx.db() as s:
            q = select(Filament).order_by(Filament.name).where(Filament.is_hidden.is_(False))
            if not a.include_inactive:
                q = q.where(Filament.is_active.is_(True))
            return {"items": [prod.filament_dict(f) for f in s.scalars(q)]}

    class FilamentId(BaseModel):
        filament_id: int = Field(..., ge=1)

    @tool(reg, "get_filament_profile", "Get one filament's details.", FilamentId, "equipment")
    def get_filament(ctx: ToolContext, a: FilamentId) -> Any:
        with ctx.db() as s:
            f = s.get(Filament, a.filament_id)
            if f is None:
                raise ToolError("filament not found")
            return prod.filament_dict(f)

    class ListProfiles(BaseModel):
        slicer: Literal["orcaslicer", "bambu_studio"] | None = None
        kind: Literal["machine", "process", "filament"] | None = None

    @tool(reg, "list_print_profiles", "List registered slicer settings profiles (machine / process / filament).", ListProfiles, "equipment")
    def list_profiles(ctx: ToolContext, a: ListProfiles) -> Any:
        with ctx.db() as s:
            q = select(SlicerProfile).order_by(SlicerProfile.slicer, SlicerProfile.kind, SlicerProfile.name)
            if a.slicer:
                q = q.where(SlicerProfile.slicer == a.slicer)
            if a.kind:
                q = q.where(SlicerProfile.kind == a.kind)
            return {"items": [{k: v for k, v in slicing.profile_dict(p).items() if k != "path"} for p in s.scalars(q)]}

    # ------------------------------------------------------------------ preferences (agent memory)
    @tool(reg, "get_preferences", "Read the saved defaults (default printer, filaments, slicer, profiles).", NoArgs, "memory")
    def get_prefs(ctx: ToolContext, a: NoArgs) -> Any:
        with ctx.db() as s:
            return {"preferences": memory.get_preferences(s),
                    "allowed_keys": {k: v[0] for k, v in memory.PREFERENCE_KEYS.items()}}

    class SetPref(BaseModel):
        key: Literal["default_printer_id", "default_filament_ids", "default_slicer", "default_profile_ids"]
        value: int | str | list[int] = Field(..., description="printer id, list of filament/profile ids, or slicer name")

    @tool(reg, "set_preference", "Save a default so later requests can use it ('use my A1 and green PLA' becomes the default). Validated against existing records.",
          SetPref, "memory", mutates=True)
    def set_pref(ctx: ToolContext, a: SetPref) -> Any:
        with ctx.db() as s:
            val = memory.set_preference(s, a.key, a.value, actor=ctx.actor_id)
            s.commit()
            return {"saved": {a.key: val}}

    # ------------------------------------------------------------------ slicing
    class InspectSlicer(BaseModel):
        slicer: Literal["orcaslicer", "bambu_studio"] | None = None

    @tool(reg, "inspect_slicer", "Check the installed slicer: where it is, its version banner and which documented options it mentions.",
          InspectSlicer, "slicing")
    def inspect_slicer(ctx: ToolContext, a: InspectSlicer) -> Any:
        name = a.slicer or default_slicer(ctx.cfg)
        try:
            res = ctx.rt.slice_manager.probe(name)
        except ForgeError as exc:
            raise ToolError(str(exc)) from exc
        return {"slicer": name, **res}

    class SliceModel(BaseModel):
        asset_id: int | None = Field(None, ge=1, description="the model file to slice")
        product_id: int | None = Field(None, ge=1, description="slice this product's confirmed model file")
        slicer: Literal["orcaslicer", "bambu_studio"] | None = Field(None, description="defaults to the saved preference")
        profile_ids: list[int] = Field(default_factory=list, max_length=8, description="registered slicer profiles; defaults to saved preference")
        printer_id: int | None = Field(None, ge=1)
        filament_ids: list[int] = Field(default_factory=list, max_length=8, description="one per slicer slot, in order")
        plate: int = Field(0, ge=0, description="0 = all plates")
        units: int = Field(1, ge=1, le=10000, description="items per print job for cost per unit")
        fresh: bool = Field(False, description="slice again even if an identical valid result exists")
        export_project: bool = Field(False, description="also copy the sliced project into the product's library folder")

        @model_validator(mode="after")
        def _one(self) -> "SliceModel":
            if self.asset_id is None and self.product_id is None:
                raise ValueError("give asset_id or product_id")
            return self

    @tool(reg, "slice_model",
          "Slice one model and calculate its production cost. Runs as a background job (slice, validate statistics, cost). Reuses an identical earlier slice unless fresh=true. Returns the job id.",
          SliceModel, "slicing", mutates=True)
    def slice_model(ctx: ToolContext, a: SliceModel) -> Any:
        with ctx.db() as s:
            data = fill_slice_defaults(s, ctx.cfg, a)
        data.update(asset_id=a.asset_id, product_id=a.product_id, export_project=a.export_project)
        jid = ctx.rt.enqueue(ctx, "slice_and_cost", data)
        return {"job_id": jid, "inputs_used": data, "note": "use get_job_status to follow it; the result holds the statistics and cost"}

    class BulkSlice(BaseModel):
        query: str | None = Field(None, description="products whose title, tag or type contains this text, e.g. 'dragon'")
        product_ids: list[int] = Field(default_factory=list, max_length=500)
        slicer: Literal["orcaslicer", "bambu_studio"] | None = None
        profile_ids: list[int] = Field(default_factory=list, max_length=8)
        printer_id: int | None = Field(None, ge=1)
        filament_ids: list[int] = Field(default_factory=list, max_length=8)
        plate: int = Field(0, ge=0)
        units: int = Field(1, ge=1, le=10000)
        fresh: bool = False
        only_unprocessed: bool = Field(False, description="skip products that already have print statistics")
        dry_run: bool = Field(False, description="only report which products would be sliced")

        @model_validator(mode="after")
        def _one(self) -> "BulkSlice":
            if not self.query and not self.product_ids:
                raise ValueError("give query or product_ids")
            return self

    @tool(reg, "bulk_slice_products",
          "Slice and cost many products at once (for example every 'dragon' product). Plans first; asks the user to approve when it touches more products than the configured threshold. Returns the job id.",
          BulkSlice, "slicing", mutates=True)
    def bulk_slice(ctx: ToolContext, a: BulkSlice) -> Any:
        with ctx.db() as s:
            data = fill_slice_defaults(s, ctx.cfg, a)
        data.update(query=a.query, product_ids=a.product_ids, only_unprocessed=a.only_unprocessed, dry_run=a.dry_run)
        jid = ctx.rt.enqueue(ctx, "bulk_slice", data)
        return {"job_id": jid, "inputs_used": data}

    class SliceJobId(BaseModel):
        slice_job_id: int = Field(..., ge=1)

    @tool(reg, "get_slicing_job_status", "Status and result of one slicer run (not the agent job).", SliceJobId, "slicing")
    def get_slice_status(ctx: ToolContext, a: SliceJobId) -> Any:
        with ctx.db() as s:
            j = s.get(SliceJob, a.slice_job_id)
            if j is None:
                raise ToolError("slice job not found")
            d = slicing.job_dict(j)
            d.pop("output_3mf", None)
            return d

    class GetStats(BaseModel):
        statistics_id: int | None = Field(None, ge=1)
        slice_job_id: int | None = Field(None, ge=1)
        product_id: int | None = Field(None, ge=1, description="latest statistics for this product")

        @model_validator(mode="after")
        def _one(self) -> "GetStats":
            if not (self.statistics_id or self.slice_job_id or self.product_id):
                raise ValueError("give statistics_id, slice_job_id or product_id")
            return self

    @tool(reg, "get_print_statistics",
          "Get normalised print statistics (time, filament, provenance, validation warnings) and the latest cost. Figures are slicer estimates, not measurements.",
          GetStats, "slicing")
    def get_stats(ctx: ToolContext, a: GetStats) -> Any:
        with ctx.db() as s:
            q = select(PrintStatistics)
            if a.statistics_id:
                q = q.where(PrintStatistics.id == a.statistics_id)
            elif a.slice_job_id:
                q = q.where(PrintStatistics.slice_job_id == a.slice_job_id)
            else:
                q = q.where(PrintStatistics.product_id == a.product_id)
            st = s.scalars(q.order_by(PrintStatistics.id.desc())).first()
            if st is None:
                raise ToolError("no statistics found")
            d = prod.stats_dict(st, prod.latest_cost(s, st.id))
            d["label"] = "slicer estimate, not measured"
            return d

    class ExportProject(BaseModel):
        slice_job_id: int = Field(..., ge=1)

    @tool(reg, "export_sliced_project", "Copy a sliced project (3MF) into the product's folder in the Forge library. Never overwrites; never touches originals.",
          ExportProject, "slicing", mutates=True)
    def export_project(ctx: ToolContext, a: ExportProject) -> Any:
        from app.services.agent.tools.files import export_slice_output
        with ctx.db() as s:
            res = export_slice_output(ctx, s, a.slice_job_id)
            s.commit()
            return res

    # ------------------------------------------------------------------ production
    class CalcCost(BaseModel):
        statistics_id: int = Field(..., ge=1)
        units: int = Field(1, ge=1, le=10000)
        printer_id: int | None = Field(None, ge=1)
        labour_minutes: float | None = Field(None, ge=0)

    @tool(reg, "calculate_print_cost", "Calculate a new cost record for a statistics record using current filament prices and settings. Adds history; never overwrites. Unknown inputs are reported, never counted as zero.",
          CalcCost, "production", mutates=True)
    def calc_cost(ctx: ToolContext, a: CalcCost) -> Any:
        with ctx.db() as s:
            row = prod.calculate_for_statistics(s, ctx.cfg.production, a.statistics_id, units=a.units, printer_id=a.printer_id,
                                                labour_minutes=a.labour_minutes, actor=ctx.actor_id)
            s.commit()
            return prod.cost_dict(row, detail=True)

    class Recalc(BaseModel):
        product_ids: list[int] = Field(default_factory=list, max_length=500, description="empty = all products with statistics")

    @tool(reg, "recalculate_all_costs", "Recalculate costs for every statistics record (or the given products) with the current prices. Adds new cost records; history is kept. Runs as a background job.",
          Recalc, "production", mutates=True)
    def recalc_all(ctx: ToolContext, a: Recalc) -> Any:
        jid = ctx.rt.enqueue(ctx, "recalculate_costs", {"product_ids": a.product_ids})
        return {"job_id": jid}

    class SaveRecord(BaseModel):
        product_id: int = Field(..., ge=1)
        statistics_id: int = Field(..., ge=1, description="the statistics record to mark as the product's recommended configuration")
        note: str | None = Field(None, max_length=1000)

    @tool(reg, "save_production_record", "Mark one statistics record as a product's recommended production configuration (history is kept).",
          SaveRecord, "production", mutates=True)
    def save_record(ctx: ToolContext, a: SaveRecord) -> Any:
        with ctx.db() as s:
            prod.set_recommendation(s, a.product_id, a.statistics_id, a.note, actor=ctx.actor_id)
            s.commit()
            summary = prod.product_summary(s, a.product_id)
            return {"product_id": a.product_id, "recommended_statistics_id": summary["recommended_statistics_id"]}

    class History(BaseModel):
        product_id: int = Field(..., ge=1)

    @tool(reg, "get_production_history", "Statistics and cost history for a product, its recommended configuration and cost-to-price ratio.",
          History, "production", external_text=True)
    def history(ctx: ToolContext, a: History) -> Any:
        with ctx.db() as s:
            sm = prod.product_summary(s, a.product_id)
            sm["history"] = [{k: h[k] for k in ("id", "created_at", "estimated_time_seconds", "total_filament_weight_g", "printer_id", "latest_cost")
                              if k in h} for h in sm["history"][:15]]
            sm.pop("reference", None)
            return sm

    class Compare(BaseModel):
        statistics_ids: list[int] = Field(..., min_length=2, max_length=6)

    @tool(reg, "compare_production_configurations", "Compare two to six statistics records side by side (time, filament, cost) and say which is cheapest/fastest.",
          Compare, "production")
    def compare(ctx: ToolContext, a: Compare) -> Any:
        from decimal import Decimal
        with ctx.db() as s:
            rows = []
            for sid in a.statistics_ids:
                st = s.get(PrintStatistics, sid)
                if st is None:
                    raise ToolError(f"statistics record {sid} not found")
                c = prod.latest_cost(s, sid)
                unit = (c.total_cost / c.units) if c and c.total_cost is not None else None
                pr = s.get(Printer, st.printer_id) if st.printer_id else None
                rows.append({"statistics_id": sid, "product_id": st.product_id, "printer": pr.name if pr else None,
                             "time_s": st.estimated_time_seconds, "filament_g": st.total_filament_weight_g,
                             "unit_cost": None if unit is None else unit.quantize(Decimal("0.0001")),
                             "currency": c.currency if c else None, "cost_complete": c.is_complete if c else None})
            costs = [(r["unit_cost"], r["statistics_id"]) for r in rows if r["unit_cost"] is not None and r["cost_complete"]]
            times = [(r["time_s"], r["statistics_id"]) for r in rows if r["time_s"] is not None]
            return {"items": rows,
                    "cheapest_complete_unit_cost": min(costs)[1] if costs else None,
                    "fastest": min(times)[1] if times else None,
                    "note": "only complete cost calculations are ranked; figures are estimates"}

    @tool(reg, "get_production_analytics", "Overall production analytics: average time, material use, most expensive products, products with a model but no print data.",
          NoArgs, "production")
    def analytics(ctx: ToolContext, a: NoArgs) -> Any:
        with ctx.db() as s:
            return prod.analytics(s)
