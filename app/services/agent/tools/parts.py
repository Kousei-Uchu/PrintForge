"""Additional parts tools (milestone 2). Read-only: the assistant can look at parts, stock and what a product's part slots cost, but
cannot change stock. Stock changes and consuming parts stay with the owner (and the future "mark assembled" step)."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.models.parts import Part
from app.models.product import Product
from app.services.agent.tools.base import ToolContext, ToolError, ToolRegistry, tool
from app.services.parts import service as ps
from app.services.production.service import jsonable


def register(reg: ToolRegistry) -> None:
    class ListParts(BaseModel):
        include_inactive: bool = False

    @tool(reg, "list_parts", "List additional parts (bought from other stores) with stock and cost per unit. Read-only.", ListParts, "equipment")
    def list_parts(ctx: ToolContext, a: ListParts) -> Any:
        with ctx.db() as s:
            q = select(Part).order_by(Part.name)
            if not a.include_inactive:
                q = q.where(Part.is_active.is_(True))
            return jsonable({"items": [ps.part_dict(s, p) for p in s.scalars(q)]})

    class ProductId(BaseModel):
        product_id: int = Field(..., ge=1)

    @tool(reg, "get_product_parts_cost", "Show a product's part slots, which part prices each slot, and the parts cost per product. Read-only.",
          ProductId, "equipment")
    def get_product_parts_cost(ctx: ToolContext, a: ProductId) -> Any:
        with ctx.db() as s:
            if s.get(Product, a.product_id) is None:
                raise ToolError("product not found")
            return jsonable(ps.product_parts_cost(s, a.product_id, ctx.cfg.production.currency))
