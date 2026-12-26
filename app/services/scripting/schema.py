"""What the editor knows about the `forge` module: names, signatures, docs and return types, read from the module itself so it can never drift (D60)."""
from __future__ import annotations

import importlib.util
import inspect
import re
from pathlib import Path
from types import ModuleType
from typing import Any

LIB = Path(__file__).resolve().parents[2] / "scripting" / "lib" / "forge" / "__init__.py"
NAMESPACES = ("assets", "projects", "products", "filaments", "printers", "queue", "files")
TYPES = ("Asset", "AssetList", "Project", "Product", "Filament", "Printer", "Op")
FUNCTIONS = ("sql", "log", "progress", "table", "flush", "require_apply")
_mod: ModuleType | None = None


def forge_module() -> ModuleType:
    global _mod
    if _mod is None:
        spec = importlib.util.spec_from_file_location("forge_schema_copy", LIB)
        m = importlib.util.module_from_spec(spec)           # type: ignore[arg-type]
        spec.loader.exec_module(m)                          # type: ignore[union-attr]
        _mod = m
    return _mod


def norm_return(ann: str | None) -> str:
    """A return annotation as 'Type', 'list:Type' or 'dict:Type' or '' when it is not one of ours."""
    if not ann:
        return ""
    a = ann.replace(" | None", "").replace("None | ", "")
    m = re.match(r"^(list|List)\[(\w+)\]$", a)
    if m and m.group(2) in TYPES:
        return "list:" + m.group(2)
    m = re.match(r"^dict\[[^,]+,\s*(\w+)\]$", a)
    if m and m.group(1) in TYPES:
        return "dict:" + m.group(1)
    return a if a in TYPES else ""


def _doc(obj: Any) -> str:
    return inspect.cleandoc(obj.__doc__ or "").strip()


def _member(name: str, fn: Any, kind: str) -> dict[str, Any]:
    try:
        sig = inspect.signature(fn)
        params = [p for p in sig.parameters.values() if p.name != "self"]
        text = "(" + ", ".join(str(p).replace("'", "") for p in params) + ")"
        ret = sig.return_annotation if sig.return_annotation is not inspect.Signature.empty else None
    except (TypeError, ValueError):
        text, ret = "()", None
    ann = ret if isinstance(ret, str) else (getattr(ret, "__name__", None) if ret else None)
    return {"name": name, "kind": kind, "signature": text, "doc": _doc(fn), "returns": norm_return(ann)}


def _members(cls: Any) -> list[dict[str, Any]]:
    out = []
    for name, v in inspect.getmembers(cls):
        if name.startswith("_") or name not in cls.__dict__:          # only what the module itself defines, not the list or object built-ins
            continue
        if isinstance(v, property):
            ann = getattr(v.fget, "__annotations__", {}).get("return")
            out.append({"name": name, "kind": "property", "signature": "", "doc": _doc(v.fget), "returns": norm_return(ann if isinstance(ann, str) else None)})
        elif callable(v):
            out.append(_member(name, v, "method"))
    return out


_RECORD_FIELDS = {"Project": "ProjectGroup", "Product": "Product", "Filament": "Filament", "Printer": "Printer"}
_PROJECT_DOCS = {"id": "database id", "name": "project name", "key": "the normalised name used for grouping", "status": "proposed, confirmed or ignored", "origin": "auto or user",
                 "primary_asset_id": "the main (newest) file", "file_count": "files in the project", "notes": "notes", "created_at": "created", "updated_at": "last changed"}


def _record_fields(type_name: str) -> dict[str, str]:
    """Field names of a record: the database columns of the thing it wraps."""
    if type_name == "Project":
        return dict(_PROJECT_DOCS)
    from app.models.product import Product
    from app.models.production import Filament, Printer
    model = {"Product": Product, "Filament": Filament, "Printer": Printer}[type_name]
    return {c.name: "" for c in model.__table__.columns}


def api_schema() -> dict[str, Any]:
    m = forge_module()
    types: dict[str, Any] = {}
    for t in TYPES:
        cls = getattr(m, t)
        members = _members(cls)
        if t == "Asset":
            have = {x["name"] for x in members}
            members += [{"name": k, "kind": "field", "signature": "", "doc": d, "returns": ""} for k, d in m.ASSET_FIELDS.items() if k not in have]
        if t in _RECORD_FIELDS:                         # records that carry the database columns as plain fields
            have = {x["name"] for x in members}
            members += [{"name": k, "kind": "field", "signature": "", "doc": d, "returns": ""} for k, d in _record_fields(t).items() if k not in have]
        types[t] = {"doc": _doc(cls), "members": sorted(members, key=lambda x: (x["kind"] != "field", x["name"]))}
    spaces = {}
    for n in NAMESPACES:
        obj = getattr(m, n)
        spaces[n] = {"doc": _doc(type(obj)), "members": _members(type(obj))}
    funcs = [_member(n, getattr(m, n), "function") for n in FUNCTIONS]
    return {"types": types, "namespaces": spaces, "functions": funcs, "globals": ["forge", *NAMESPACES, *FUNCTIONS, "dry_run"],
            "constants": {"dry_run": "True while the script is only being checked (nothing is changed)"}, "asset_fields": m.ASSET_FIELDS,
            "lookups": ["ne", "lt", "lte", "gt", "gte", "in", "contains", "icontains", "startswith", "endswith", "regex", "isnull"],
            "slicers": list(m.SLICERS), "roles": list(m.ROLES)}
