"""Extensible file-format registry, loaded from config/file_formats.yaml."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml

from app.core.config import CONFIG_DIR
from app.core.exceptions import ConfigError


@dataclass(frozen=True)
class FormatInfo:
    extension: str  # lowercase, with leading dot
    category: str
    parser: str | None
    slicers: tuple[str, ...]


class FormatRegistry:
    def __init__(self, formats: dict[str, FormatInfo]):
        self._formats = formats

    @classmethod
    def from_yaml(cls, path: Path | None = None) -> "FormatRegistry":
        path = path or (CONFIG_DIR / "file_formats.yaml")
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            raise ConfigError(f"Cannot load format registry {path}: {exc}") from exc
        formats: dict[str, FormatInfo] = {}
        for category, body in (raw.get("categories") or {}).items():
            for ext, spec in (body.get("extensions") or {}).items():
                ext = str(ext).lower()
                if not ext.startswith("."):
                    raise ConfigError(f"Extension {ext!r} in {path} must start with a dot")
                spec = spec or {}
                formats[ext] = FormatInfo(
                    extension=ext,
                    category=category,
                    parser=spec.get("parser"),
                    slicers=tuple(spec.get("slicers") or ()),
                )
        if not formats:
            raise ConfigError(f"Format registry {path} defines no extensions")
        return cls(formats)

    def lookup(self, extension: str) -> FormatInfo | None:
        return self._formats.get(extension.lower())

    def lookup_filename(self, filename: str) -> FormatInfo | None:
        return self.lookup(os.path.splitext(filename)[1])

    @property
    def extensions(self) -> list[str]:
        return sorted(self._formats)

    @property
    def categories(self) -> list[str]:
        return sorted({f.category for f in self._formats.values()})
