"""Store catalogues (D73): search a cached catalogue, refresh it in the background, and turn a chosen item into a draft for the normal form.
Nothing here saves a filament, part or consumable: the owner reviews the draft and saves it through the usual form."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from app.api.dependencies import get_config
from app.core.config import AppConfig
from app.core.exceptions import ForgeError
from app.services.catalogue import draft as drafts
from app.services.catalogue.colour import ColourResolver
from app.services.catalogue.fetch import CatalogueError
from app.services.catalogue.store import CatalogueManager

router = APIRouter(tags=["catalogue"])


def _manager(request: Request) -> CatalogueManager:
    cm: CatalogueManager = request.app.state.catalogue
    if not cm.store.cfg.catalogue.enabled:
        raise CatalogueError("store catalogues are switched off (catalogue.enabled in config.yaml)")
    return cm


class RefreshIn(BaseModel):
    source: str | None = Field(None, description="one source's name; empty = all of them")
    force: bool = Field(False, description="ignore cached store responses and fetch everything again")


class DraftIn(BaseModel):
    for_: Literal["filament", "part", "consumable"] = Field(alias="for")
    source: str
    slug: str = Field(min_length=1, max_length=300)
    sku_id: str | None = Field(None, max_length=100, description="the variant picked; may be left out when the product has only one")

    model_config = {"populate_by_name": True}


@router.get("/api/catalogue/status")
def status(request: Request) -> dict:
    cm: CatalogueManager = request.app.state.catalogue
    if cm.store.cfg.catalogue.enabled:
        cm.maybe_auto_refresh()
    return cm.status()


@router.post("/api/catalogue/refresh", status_code=202)
def refresh(body: RefreshIn, request: Request) -> dict:
    """Start a background refresh. The first Bambu crawl takes several minutes (polite delays between about 800 requests)."""
    return _manager(request).refresh(body.source, body.force)


@router.get("/api/catalogue/search")
def search(request: Request, for_: Literal["filament", "part", "consumable"] = Query(alias="for"), q: str = "", limit: int = Query(20, ge=1, le=50),
           source: str | None = None) -> dict:
    cm = _manager(request)
    cm.maybe_auto_refresh()
    out = cm.store.search(for_, q, limit, [source] if source else None)
    out["refreshing"] = cm.running()
    return out


@router.get("/api/catalogue/item/{source}/{slug:path}")
def item(source: str, slug: str, request: Request) -> dict:
    return _manager(request).store.item(source, slug)


@router.post("/api/catalogue/draft")
def draft(body: DraftIn, request: Request, cfg: AppConfig = Depends(get_config)) -> dict:
    """A DRAFT for the New filament / part / consumable form from the item and variant picked. For a filament it also works out the colour hex
    (from the swatch picture or the hex printed in the variant picture), which can take a few seconds."""
    cm = _manager(request)
    try:
        if body.for_ == "filament":
            resolver = ColourResolver(cfg, request.app.state.ollama_factory, cfg.data_dir / "catalogue" / "colour_cache.json")
            return drafts.filament_draft(cm.store, resolver, body.source, body.slug, body.sku_id)
        return drafts.part_like_draft(cm.store, cfg, body.for_, body.source, body.slug, body.sku_id)
    except ForgeError:
        raise
