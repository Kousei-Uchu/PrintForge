"""File-organisation tools (spec 12). Copy-only, inside the allowed write roots, never overwriting, never touching originals."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import ForgeError
from app.models.asset import Asset
from app.models.matching import ProductAsset
from app.models.product import Product, Variant
from app.models.production import Filament, PrintStatistics, Printer, ProductRecommendation
from app.models.slicing import SliceJob
from app.services.agent.serialize import to_jsonable
from app.services.agent.tools.base import ToolContext, ToolError, ToolRegistry, tool
from app.services.files.manager import PRODUCT_SUBDIRS, sanitize_component, sanitize_stem
from app.services.production import service as prod

SUBDIR_BY_CATEGORY = {"mesh": "Source", "cad": "Source", "print": "GCode", "project": "Projects"}


def _first_sku(s: Session, product: Product) -> str | None:
    return s.scalar(select(Variant.sku).where(Variant.product_id == product.id, Variant.sku.is_not(None), Variant.sku != "")
                    .order_by(Variant.position).limit(1))


def product_dir_name(s: Session, product: Product) -> str:
    """Folder name for a product: its SKU, else its handle, else its id. A SKU shared with another product gets the id appended."""
    sku = _first_sku(s, product)
    base = sanitize_component(sku or product.handle or f"product-{product.id}")
    if sku:
        clash = s.scalar(select(func.count(func.distinct(Variant.product_id))).where(Variant.sku == sku)) or 0
        if clash > 1:
            base = sanitize_component(f"{sku}-p{product.id}")
    return base


def product_dir(ctx: ToolContext, s: Session, product: Product) -> Path:
    return ctx.rt.files.library_root() / "Products" / product_dir_name(s, product)


def ensure_product_dirs(ctx: ToolContext, s: Session, product: Product) -> Path:
    base = product_dir(ctx, s, product)
    ctx.rt.files.ensure_dir(s, base, actor_id=ctx.actor_id)
    for sub in PRODUCT_SUBDIRS:
        ctx.rt.files.ensure_dir(s, base / sub, actor_id=ctx.actor_id)
    return base


def conventional_name(s: Session, product: Product | None, job: SliceJob, ext: str = ".3mf") -> str:
    """{SKU}_{ProductName}_{Variant}_{Printer}_{Profile}.ext  (spec 12.3)."""
    inputs = job.inputs_json or {}
    prod_in = inputs.get("production") or {}
    printer = s.get(Printer, prod_in["printer_id"]) if prod_in.get("printer_id") else None
    fil = s.get(Filament, (prod_in.get("filament_ids") or [None])[0]) if prod_in.get("filament_ids") else None
    process = next((p["name"] for p in inputs.get("profiles", []) if p.get("kind") == "process"), None)
    sku = _first_sku(s, product) if product else None
    parts = [sanitize_stem(sku, "NOSKU") if sku else (f"P{product.id}" if product else "UNMATCHED"),
             sanitize_stem(product.title if product else Path(inputs.get("input_path", "model")).stem, "Model"),
             sanitize_stem(fil.colour_name if fil and fil.colour_name else "Default", "Default"),
             sanitize_stem(printer.name if printer else None, "Printer"),
             sanitize_stem(process, "Profile")]
    return "_".join(parts) + ext


def export_slice_output(ctx: ToolContext, s: Session, slice_job_id: int) -> dict[str, Any]:
    job = s.get(SliceJob, slice_job_id)
    if job is None:
        raise ToolError("slice job not found")
    if job.status != "completed" or not job.output_3mf or not Path(job.output_3mf).is_file():
        raise ToolError("that slice has no output file to export (it did not complete, or the file is gone)")
    product = s.get(Product, job.product_id) if job.product_id else None
    if product is not None:
        base = ensure_product_dirs(ctx, s, product)
        dest = base / "Projects"
    else:
        dest = ctx.rt.files.library_root() / "Unmatched"
    name = conventional_name(s, product, job)
    res = ctx.rt.files.copy_file(s, job.output_3mf, dest, name, actor_id=ctx.actor_id, purpose="export_slice")
    return {"slice_job_id": slice_job_id, "product_id": job.product_id, **res}


def register(reg: ToolRegistry) -> None:
    class ProductIdIn(BaseModel):
        product_id: int = Field(..., ge=1)

    @tool(reg, "create_product_directory", "Create the standard library folder tree for a product (Source, Projects, GCode, Statistics, Thumbnails) inside the allowed write location.",
          ProductIdIn, "files", mutates=True)
    def create_dir(ctx: ToolContext, a: ProductIdIn) -> Any:
        with ctx.db() as s:
            p = s.get(Product, a.product_id)
            if p is None:
                raise ToolError("product not found")
            try:
                base = ensure_product_dirs(ctx, s, p)
            except ForgeError as exc:
                raise ToolError(str(exc)) from exc
            s.commit()
            return {"product_id": p.id, "directory": str(base), "subfolders": list(PRODUCT_SUBDIRS)}

    class CopyAsset(BaseModel):
        asset_id: int = Field(..., ge=1)
        product_id: int | None = Field(None, ge=1, description="copy into this product's folder; omit for the Unmatched folder")
        subfolder: Literal["Source", "Projects", "GCode", "Statistics", "Thumbnails"] | None = Field(
            None, description="defaults by file type (models -> Source)")

    @tool(reg, "copy_asset", "Copy one catalogued file into the Forge library. The original is never moved, changed or deleted; an existing file is never overwritten. Files inside archives cannot be copied (Forge does not extract archives).",
          CopyAsset, "files", mutates=True)
    def copy_asset(ctx: ToolContext, a: CopyAsset) -> Any:
        with ctx.db() as s:
            asset = s.get(Asset, a.asset_id)
            if asset is None:
                raise ToolError("asset not found")
            if asset.source_type != "file":
                raise ToolError("this file is inside an archive; Forge does not extract archives")
            if asset.availability_status != "available":
                raise ToolError(f"asset is {asset.availability_status}")
            try:
                if a.product_id is not None:
                    p = s.get(Product, a.product_id)
                    if p is None:
                        raise ToolError("product not found")
                    base = ensure_product_dirs(ctx, s, p)
                    dest = base / (a.subfolder or SUBDIR_BY_CATEGORY.get(asset.category, "Source"))
                else:
                    dest = ctx.rt.files.library_root() / "Unmatched"
                res = ctx.rt.files.copy_file(s, asset.physical_path, dest, expected_sha256=asset.sha256,
                                             actor_id=ctx.actor_id, purpose="copy_asset")
            except ToolError:
                raise
            except ForgeError as exc:
                raise ToolError(str(exc)) from exc
            s.commit()
            return {"asset_id": asset.id, **res}

    def _organise_summary(a: ProductIdIn) -> str:
        return f"Copy product #{a.product_id}'s confirmed files and latest sliced project into the Forge library (copies only; originals untouched)"

    @tool(reg, "organise_project", "Organise one product in the library: create its folders, copy its confirmed model files, its sliced project and a statistics summary. Copies only. Needs user approval.",
          ProductIdIn, "files", default_level="approval", min_level="approval", mutates=True, summarise=_organise_summary)
    def organise_project(ctx: ToolContext, a: ProductIdIn) -> Any:
        with ctx.db() as s:
            p = s.get(Product, a.product_id)
            if p is None:
                raise ToolError("product not found")
            try:
                base = ensure_product_dirs(ctx, s, p)
                copied: list[dict[str, Any]] = []
                skipped: list[dict[str, Any]] = []
                links = s.execute(select(ProductAsset, Asset).join(Asset, Asset.id == ProductAsset.asset_id)
                                  .where(ProductAsset.product_id == p.id, ProductAsset.status == "confirmed")).all()
                for link, asset in links:
                    if asset.source_type != "file" or asset.availability_status != "available":
                        skipped.append({"asset_id": asset.id, "reason": "inside an archive or not available"})
                        continue
                    sub = SUBDIR_BY_CATEGORY.get(asset.category, "Source")
                    try:
                        res = ctx.rt.files.copy_file(s, asset.physical_path, base / sub, expected_sha256=asset.sha256,
                                                     actor_id=ctx.actor_id, purpose="organise")
                        copied.append({"asset_id": asset.id, "folder": sub, **res})
                    except ForgeError as exc:
                        skipped.append({"asset_id": asset.id, "reason": str(exc)})
                rec = s.get(ProductRecommendation, p.id)
                st = s.get(PrintStatistics, rec.statistics_id) if rec else s.scalars(
                    select(PrintStatistics).where(PrintStatistics.product_id == p.id).order_by(PrintStatistics.id.desc())).first()
                if st is not None:
                    try:
                        copied.append({"slice_job_id": st.slice_job_id, "folder": "Projects",
                                       **export_slice_output(ctx, s, st.slice_job_id)})
                    except ForgeError as exc:
                        skipped.append({"slice_job_id": st.slice_job_id, "reason": str(exc)})
                    summary = json.dumps(to_jsonable(prod.product_summary(s, p.id)), indent=2)
                    res = ctx.rt.files.write_text(s, base / "Statistics", f"{base.name}_statistics.json", summary,
                                                  actor_id=ctx.actor_id, purpose="organise")
                    copied.append({"folder": "Statistics", **res})
            except ToolError:
                raise
            except ForgeError as exc:
                raise ToolError(str(exc)) from exc
            s.commit()
            return {"product_id": p.id, "directory": str(base), "copied": copied, "skipped": skipped}

    class Report(BaseModel):
        format: Literal["csv", "json"] = "csv"
        product_id: int | None = Field(None, ge=1, description="limit to one product")

    @tool(reg, "export_production_report", "Write the production statistics and costs report (CSV or JSON) into the library's Reports folder.",
          Report, "files", mutates=True)
    def export_report(ctx: ToolContext, a: Report) -> Any:
        with ctx.db() as s:
            rows = prod.export_rows(s, a.product_id)
            text = prod.export_csv(rows) if a.format == "csv" else json.dumps(to_jsonable(rows), indent=2)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            try:
                res = ctx.rt.files.write_text(s, ctx.rt.files.library_root() / "Reports", f"forge-production-{stamp}.{a.format}", text,
                                              actor_id=ctx.actor_id, purpose="report")
            except ForgeError as exc:
                raise ToolError(str(exc)) from exc
            s.commit()
            return {"rows": len(rows), **res}
