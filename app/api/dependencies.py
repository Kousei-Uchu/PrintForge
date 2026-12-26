"""FastAPI dependencies. Shared state lives on app.state (set in the lifespan), not in module globals."""
from __future__ import annotations

from typing import Iterator

from fastapi import Request
from sqlalchemy.orm import Session

from app.core.config import AppConfig
from app.services.asset_indexer.formats import FormatRegistry
from app.services.asset_indexer.scanner import ScanManager


def get_db(request: Request) -> Iterator[Session]:
    with request.app.state.session_factory() as session:
        yield session


def get_config(request: Request) -> AppConfig:
    return request.app.state.config


def get_registry(request: Request) -> FormatRegistry:
    return request.app.state.registry


def get_scan_manager(request: Request) -> ScanManager:
    return request.app.state.scan_manager
