"""Builds the full tool registry."""
from __future__ import annotations

from app.services.agent.tools import admin, assisted, catalogue, diagnostics, files, parts, plates, production, shopify_write
from app.services.agent.tools.base import ToolRegistry


def build_registry() -> ToolRegistry:
    reg = ToolRegistry()
    for mod in (catalogue, production, files, admin, shopify_write, plates, parts, diagnostics, assisted):
        mod.register(reg)
    return reg
