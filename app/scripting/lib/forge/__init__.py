"""forge: your library and everything Forge can do, as plain Python.

Scripts start with `forge`, `assets`, `projects`, `products`, `filaments`, `printers`, `queue`, `files`, `sql`, `log`, `table` and `dry_run` already in
scope. Reading is always real; every ACTION (hide, set a slicer, move a file, queue a slice ...) is only checked in a dry run (the default) and is
carried out when the script is run with Apply. An action never stops the script: a refused action is reported and the script goes on.

    for a in assets.where(ext="3mf", origin_app="orcaslicer"):
        a.set_slicer("orcaslicer")

    heavy = assets.sources().where(lambda a: (a.filaments or 0) >= 3)
    table(heavy, "filename", "filaments", "folder")
"""
from __future__ import annotations

import datetime as _dt
import json as _json
import os as _os
import re as _re
import sys as _sys
import time as _time
import urllib.error as _uerr
import urllib.parse as _uparse
import urllib.request as _ureq
import uuid as _uuid
from typing import Any, Callable, Iterable

BASE_URL = _os.environ.get("FORGE_URL", "http://127.0.0.1:8765").rstrip("/")
MODE = _os.environ.get("FORGE_MODE", "dry")
BATCH = _os.environ.get("FORGE_BATCH") or _uuid.uuid4().hex[:12]
MARK = "##FORGE## "
SLICERS = ("orcaslicer", "bambu_studio")
ROLES = ("model", "cad_source", "sliced_project", "toolpath", "slicer_config", "image", "document", "other")

dry_run: bool = MODE != "apply"
"""True while the script is only being checked (nothing is changed); False when it was run with Apply."""


class ForgeError(Exception):
    """Something Forge refused or could not do."""


def _call(method: str, path: str, body: Any = None, params: dict[str, Any] | None = None, timeout: float = 600) -> Any:
    url = BASE_URL + path
    if params:
        url += "?" + _uparse.urlencode({k: v for k, v in params.items() if v is not None}, doseq=True)
    data = None if body is None else _json.dumps(body).encode()
    req = _ureq.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with _ureq.urlopen(req, timeout=timeout) as r:
            return _json.loads(r.read().decode() or "null")
    except _uerr.HTTPError as e:
        try:
            msg = _json.loads(e.read().decode()).get("detail")
        except Exception:
            msg = None
        raise ForgeError(str(msg or f"Forge answered {e.code} for {path}")) from None
    except _uerr.URLError as e:
        raise ForgeError(f"cannot reach Forge at {BASE_URL}: {e.reason}") from None


def log(*parts: Any) -> None:
    """Print a line in the output panel."""
    print(*parts, flush=True)


def progress(done: int, total: int, label: str = "") -> None:
    """Show progress for a long loop in the output panel."""
    print(MARK + _json.dumps({"type": "progress", "done": done, "total": total, "label": label}), flush=True)


def table(rows: Iterable[Any], *columns: str, limit: int = 200) -> None:
    """Print rows (assets, projects, dicts) as a table with the chosen columns."""
    rows = list(rows)
    if not columns and rows:
        first = rows[0]
        columns = tuple((first._d if hasattr(first, "_d") else first).keys())[:8]
    def cell(r: Any, c: str) -> str:
        v = getattr(r, c, None) if not isinstance(r, dict) else r.get(c)
        return "" if v is None else str(v)
    shown = rows[:limit]
    width = [max([len(c)] + [len(cell(r, c)) for r in shown]) for c in columns]
    width = [min(w, 60) for w in width]
    print("  ".join(c.ljust(w) for c, w in zip(columns, width)))
    print("  ".join("-" * w for w in width))
    for r in shown:
        print("  ".join(cell(r, c)[:60].ljust(w) for c, w in zip(columns, width)))
    print(f"({len(rows)} row(s)" + (f", first {limit} shown" if len(rows) > limit else "") + ")", flush=True)


# --- actions: recorded, checked, and carried out in batches ---------------------------------------------------------------------------------
class Op:
    """One action. After the script flushes (at the end, or `forge.flush()`), `ok`, `planned`, `error` and any extra result fields are filled in."""

    def __init__(self, name: str, args: dict[str, Any]):
        self.name, self.args = name, args
        self.done = False
        self.ok: bool | None = None
        self.planned: str | None = None
        self.error: str | None = None
        self.result: dict[str, Any] = {}

    def __getattr__(self, k: str) -> Any:
        if k.startswith("_") or k not in self.__dict__.get("result", {}):
            raise AttributeError(k)
        return self.result[k]

    def __repr__(self) -> str:
        return f"<{self.name} {'pending' if not self.done else ('ok' if self.ok else 'REFUSED: ' + str(self.error))}>"


_pending: list[Op] = []
_all_ops: list[Op] = []


def _op(op_name: str, /, **args: Any) -> Op:
    o = Op(op_name, args)
    _pending.append(o)
    _all_ops.append(o)
    if len(_pending) >= 200:
        flush()
    return o


def flush() -> None:
    """Send the waiting actions now. Happens by itself every 200 actions and when the script ends."""
    while _pending:
        chunk, _pending[:] = _pending[:200], _pending[200:]
        res = _call("POST", "/api/scripting/ops", {"ops": [{"op": o.name, "args": o.args} for o in chunk], "dry_run": dry_run, "batch": BATCH})
        out = []
        for o, r in zip(chunk, res["results"]):
            o.done, o.ok, o.planned, o.error = True, bool(r.get("ok")), r.get("planned"), r.get("error")
            o.result = {k: v for k, v in r.items() if k not in ("i", "op", "ok", "planned", "error")}
            out.append({"op": o.name, "ok": o.ok, "text": o.planned or o.error, **({"to": r["to"]} if "to" in r else {})})
        print(MARK + _json.dumps({"type": "ops", "dry_run": dry_run, "batch": BATCH, "results": out}), flush=True)


def _finish() -> dict[str, Any]:
    flush()
    ok = sum(1 for o in _all_ops if o.ok)
    summary = {"actions": len(_all_ops), "ok": ok, "refused": len(_all_ops) - ok, "dry_run": dry_run, "batch": BATCH}
    print(MARK + _json.dumps({"type": "summary", **summary}), flush=True)
    return summary


def require_apply(what: str = "this script") -> None:
    """Stop the script unless it was run with Apply (use before anything slow or risky that is not a normal action)."""
    if dry_run:
        raise ForgeError(f"{what} changes things, so it only runs with Apply")


# --- records ---------------------------------------------------------------------------------------------------------------------------------
ASSET_FIELDS: dict[str, str] = {
    "id": "database id", "filename": "file name with extension", "ext": "extension with the dot, lower case (.stl, .3mf)", "category": "mesh, cad, print or project",
    "source_host": "website the file was downloaded from, e.g. makerworld.com (stored when the file was indexed; None if unknown)", "source_url": "address of the file it was downloaded from, or None",
    "referrer_url": "page it was downloaded from, or None",
    "path": "full path of the file on disk (the zip itself for a file inside a zip)", "internal_path": "path inside the zip, or None", "in_zip": "True if the file is inside a zip",
    "zip_path": "the zip file it is inside, or None", "folder": "folder of a loose file, or None", "size": "bytes", "sha256": "content hash (identical files share it)",
    "modified": "last modified, ISO text", "created": "created, ISO text", "available": "False if the drive or file is missing now",
    "role": "model, cad_source, sliced_project, toolpath, slicer_config, image, document or other (after Analyse library)", "role_note": "why it got that role",
    "origin_app": "for a 3MF: orcaslicer, bambu_studio, prusaslicer ... (the app that saved it)", "origin_version": "that app's version, e.g. 02.07.01.62 or 2.2.0",
    "application": "the raw Application text from the 3MF", "filaments": "most filaments used by one object (from the slicer's settings), else the project's filament slots",
    "filament_slots": "filaments in the 3MF project", "max_filaments_in_object": "most distinct filaments one object uses (painted colours not counted)",
    "plate_count": "plates in the 3MF project", "printer_settings_id": "printer preset named in the 3MF", "triangle_count": "triangles in the mesh",
    "has_embedded_gcode": "3MF holds G-code (it has been sliced)", "has_geometry": "3MF holds a model", "group_id": "id of its project", "group_role": "primary, older_version, duplicate or member",
    "hidden": "hidden from the lists", "preferred_slicer": "slicer you set for this file, or None", "open_count": "times opened in Forge", "last_opened": "when it was last opened in Forge (ISO) or None",
    "analysed": "True once Analyse library has looked at it",
}


class Asset:
    """A file in your library. Read its fields (see ASSET_FIELDS), or act on it: set_slicer, hide, set_role, move_to, quarantine, link_to, move_to_project."""

    def __init__(self, d: dict[str, Any], owner: "AssetList | None" = None):
        self._d, self._owner = d, owner

    def __getattr__(self, k: str) -> Any:
        d = self.__dict__.get("_d", {})
        if k in d:
            return d[k]
        if k in ASSET_FIELDS:
            return None
        import difflib
        near = difflib.get_close_matches(k, list(ASSET_FIELDS), n=1)
        raise AttributeError(f"an asset has no '{k}'" + (f" (did you mean '{near[0]}'?)" if near else "") + ". See forge.ASSET_FIELDS")

    def __repr__(self) -> str:
        return f"<Asset {self._d.get('id')} {self._d.get('filename')}>"

    @property
    def stem(self) -> str:
        """file name without the extension"""
        return self._d["filename"].rsplit(".", 1)[0]

    @property
    def size_mb(self) -> float:
        return round((self._d.get("size") or 0) / 1048576, 2)

    @property
    def modified_at(self) -> _dt.datetime | None:
        """last modified as a datetime (UTC), or None"""
        m = self._d.get("modified")
        return _dt.datetime.fromisoformat(m) if m else None

    @property
    def days_old(self) -> float | None:
        """days since it was last modified"""
        m = self.modified_at
        return None if m is None else (_dt.datetime.now(_dt.timezone.utc) - m.astimezone(_dt.timezone.utc)).total_seconds() / 86400

    @property
    def never_opened(self) -> bool:
        """True if you have never opened it in Forge (viewed, opened in a slicer, or sliced)"""
        return not self._d.get("open_count")

    @property
    def downloaded_from(self) -> str | None:
        """The website it was downloaded from (Windows only; for a file in a zip, the zip's), or None. Fetched for the whole list at once."""
        if self._d.get("source_host"):
            return self._d["source_host"]                       # stored at indexing, so it works on any system and for files that moved
        z = self.zone
        return z.get("host") if z else None

    @property
    def zone(self) -> dict[str, Any] | None:
        """Windows 'Mark of the Web' details: host, host_url, referrer_url, zone_id; None if unknown"""
        owner = self._owner or AssetList([self])
        return owner._zone_for(self._d["id"])

    def set_slicer(self, slicer: str | None) -> Op:
        """Prefer this slicer for the file ('orcaslicer' or 'bambu_studio'; None goes back to choosing from the file)."""
        return _op("asset.set_slicer", id=self.id, slicer=slicer)

    def hide(self, hidden: bool = True) -> Op:
        """Hide it from the lists (or show it again with hide(False)). Nothing on disk changes."""
        return _op("asset.hide", id=self.id, hidden=hidden)

    def set_role(self, role: str, hidden: bool | None = None) -> Op:
        """Say what the file really is: model, cad_source, sliced_project, toolpath, slicer_config, image, document or other."""
        return _op("asset.set_role", id=self.id, role=role, hidden=hidden)

    def move_to(self, folder: str, name: str | None = None) -> Op:
        """Move the file into a folder inside a write location (filesystem.allowed_write_roots), optionally renaming it. Never overwrites; undo with files.undo()."""
        return _op("asset.move", id=self.id, dest_dir=str(folder), name=name)

    def quarantine(self) -> Op:
        """'Remove' the file safely: move it into the quarantine folder and hide it. Nothing is ever deleted; files.undo() puts it back."""
        return _op("asset.quarantine", id=self.id)

    def link_to(self, product: "Product | int", relationship: str | None = None, variant: int | None = None) -> Op:
        """Link the file to a product (a confirmed match)."""
        return _op("match.link", product_id=getattr(product, "id", product), asset_id=self.id, relationship=relationship, variant_id=variant)

    def move_to_project(self, project: "Project | int | None") -> Op:
        """Put the file in a project group (None takes it out of its group)."""
        return _op("project.move_asset", asset_id=self.id, group_id=getattr(project, "id", project))


_LOOKUPS = {
    "ne": lambda v, x: v != x, "lt": lambda v, x: v is not None and v < x, "lte": lambda v, x: v is not None and v <= x, "gt": lambda v, x: v is not None and v > x,
    "gte": lambda v, x: v is not None and v >= x, "in": lambda v, x: v in x, "contains": lambda v, x: v is not None and x in v,
    "icontains": lambda v, x: v is not None and str(x).lower() in str(v).lower(), "startswith": lambda v, x: v is not None and str(v).startswith(x),
    "endswith": lambda v, x: v is not None and str(v).endswith(x), "regex": lambda v, x: v is not None and _re.search(x, str(v)) is not None,
    "isnull": lambda v, x: (v is None) == bool(x),
}


class AssetList(list):
    """A list of assets with filters and bulk actions. where() keeps what matches: where(ext='3mf', filaments__gte=3) or where(lambda a: ...).
    Field lookups: field=value, field__ne, __lt, __lte, __gt, __gte, __in, __contains, __icontains, __startswith, __endswith, __regex, __isnull."""

    def __init__(self, items: Iterable[Asset] = ()):
        super().__init__(items)
        self._zones: dict[int, Any] | None = None
        for a in self:
            a._owner = self

    def where(self, fn: Callable[[Asset], Any] | None = None, **fields: Any) -> "AssetList":
        out = list(self)
        if fn is not None:
            out = [a for a in out if fn(a)]
        for key, want in fields.items():
            field, _, op = key.partition("__")
            if op and op not in _LOOKUPS:
                raise ForgeError(f"unknown lookup '__{op}'. Use one of: " + ", ".join("__" + k for k in _LOOKUPS))
            test = _LOOKUPS[op] if op else (lambda v, x: v == x)
            if field == "ext" and isinstance(want, str) and not op:
                want = "." + want.lstrip(".").lower()
            out = [a for a in out if test(getattr(a, field) if field in ASSET_FIELDS or field in a._d else _missing(field), want)]
        return AssetList(out)

    def exclude(self, fn: Callable[[Asset], Any] | None = None, **fields: Any) -> "AssetList":
        """The opposite of where()."""
        keep = {a.id for a in self.where(fn, **fields)}
        return AssetList(a for a in self if a.id not in keep)

    def sort(self, key: str | Callable[[Asset], Any] = "filename", reverse: bool = False) -> "AssetList":  # type: ignore[override]
        k = (lambda a: (getattr(a, key) is None, getattr(a, key))) if isinstance(key, str) else key
        return AssetList(sorted(self, key=k, reverse=reverse))

    def group_by(self, key: str | Callable[[Asset], Any]) -> "dict[Any, AssetList]":
        out: dict[Any, list[Asset]] = {}
        for a in self:
            out.setdefault(getattr(a, key) if isinstance(key, str) else key(a), []).append(a)
        return {k: AssetList(v) for k, v in out.items()}

    def first(self) -> Asset | None:
        return self[0] if self else None

    def count(self) -> int:  # type: ignore[override]
        return len(self)

    @property
    def ids(self) -> list[int]:
        return [a.id for a in self]

    @property
    def paths(self) -> list[str]:
        return [a.path for a in self]

    @property
    def total_mb(self) -> float:
        return round(sum((a.size or 0) for a in self) / 1048576, 1)

    def _zone_for(self, aid: int) -> Any:
        if self._zones is None:
            r = _call("POST", "/api/scripting/zone", {"ids": self.ids})
            self._zones = {int(k): v for k, v in r["zones"].items()}
            if not r["supported"]:
                log("note: 'downloaded from' needs Windows; every answer is None here")
        return self._zones.get(aid)

    # bulk actions
    def set_slicer(self, slicer: str | None) -> list[Op]:
        return [a.set_slicer(slicer) for a in self]

    def hide(self, hidden: bool = True) -> list[Op]:
        return [a.hide(hidden) for a in self]

    def set_role(self, role: str, hidden: bool | None = None) -> list[Op]:
        return [a.set_role(role, hidden) for a in self]

    def move_to(self, folder: str) -> list[Op]:
        return [a.move_to(folder) for a in self]

    def quarantine(self) -> list[Op]:
        return [a.quarantine() for a in self]


def _missing(field: str) -> Any:
    raise ForgeError(f"an asset has no field '{field}'. See forge.ASSET_FIELDS")


class _Record:
    _FIELDS: tuple[str, ...] = ()

    def __init__(self, d: dict[str, Any]):
        self._d = d

    def __getattr__(self, k: str) -> Any:
        d = self.__dict__.get("_d", {})
        if k in d:
            return d[k]
        raise AttributeError(f"{type(self).__name__} has no '{k}'. It has: " + ", ".join(sorted(d)))

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self._d.get('id')} {self._d.get('name') or self._d.get('title') or ''}>"


class Project(_Record):
    """A group of files that are one project (loose files, folders, zips). Fields: id, name, status (proposed, confirmed, ignored), file_count, primary_asset_id."""

    def assets(self) -> AssetList:
        """every file of the project"""
        return assets.where(group_id=self.id, availability=None)

    def confirm(self) -> Op:
        return _op("project.status", id=self.id, status="confirmed")

    def ignore(self) -> Op:
        """say this is not one project (Forge leaves its files alone from now on)"""
        return _op("project.status", id=self.id, status="ignored")

    def make_main(self, asset: Asset | int) -> Op:
        """use this copy as the main one instead of the newest"""
        return _op("project.primary", id=self.id, asset_id=getattr(asset, "id", asset))

    def merge(self, *others: "Project | int") -> Op:
        """merge other projects into this one"""
        return _op("project.merge", ids=[self.id] + [getattr(o, "id", o) for o in others], into=self.id)


class Product(_Record):
    """A product from your shop. Fields as in the database (id, title, vendor, status ...)."""

    def queue_slice(self, slicer: str | None = None, printer: "Printer | int | None" = None, reference_variant: int | None = None) -> Op:
        """Add a slice of this product to the slice queue (the slicer is chosen from its file if you give none)."""
        return _op("slice.queue", product_id=self.id, slicer=slicer, printer_id=getattr(printer, "id", printer), reference_variant_id=reference_variant)

    def link(self, asset: Asset | int, relationship: str | None = None) -> Op:
        """link a file to this product"""
        return _op("match.link", product_id=self.id, asset_id=getattr(asset, "id", asset), relationship=relationship)


class Filament(_Record):
    """A filament from your library."""


class Printer(_Record):
    """A printer from your library."""


# --- namespaces ------------------------------------------------------------------------------------------------------------------------------
class _Assets:
    """Your files. all(), sources() (print files, newest copy of each), weeded_out(), where(...), get(id), search(text)."""

    def where(self, fn: Callable[[Asset], Any] | None = None, *, view: str = "all", role: str | None = None, origin_app: str | None = None, ext: str | None = None,
              source_type: str | None = None, group_id: int | None = None, q: str | None = None, availability: str | None = "available", **fields: Any) -> AssetList:
        """Load files, pre-filtered on the server by view, role, origin_app, ext, source_type, group_id, q (text in name or path), availability (None = also missing
        files); anything else (lambda, field__lookups) is applied here."""
        r = _call("GET", "/api/scripting/assets", params={"view": view, "role": role, "origin_app": origin_app, "ext": ext, "source_type": source_type,
                                                          "group_id": group_id, "q": q, "availability": availability or ""})
        lst = AssetList(Asset(d) for d in r["items"])
        return lst.where(fn, **fields) if (fn or fields) else lst

    def all(self) -> AssetList:
        """every available file"""
        return self.where()

    def sources(self) -> AssetList:
        """print files only, the newest copy of each (what the Assets page shows by default)"""
        return self.where(view="sources")

    def source_hosts(self) -> dict[str, int]:
        """Websites these files were downloaded from, with how many files each (files whose source is unknown are not counted)"""
        out: dict[str, int] = {}
        for a in self:
            if a.source_host:
                out[a.source_host] = out.get(a.source_host, 0) + 1
        return dict(sorted(out.items(), key=lambda kv: -kv[1]))

    def from_site(self, site: str) -> AssetList:
        """files downloaded from a website, e.g. assets.from_site("makerworld.com") (also matches its sub-domains)"""
        s = site.lower().removeprefix("www.")
        return self.where(lambda a: bool(a.source_host) and (a.source_host == s or a.source_host.endswith("." + s)))

    def weeded_out(self) -> AssetList:
        """what the clean-up set aside: non-print files, older copies, duplicates, hidden files"""
        return self.where(view="other")

    def search(self, text: str) -> AssetList:
        """files whose name or path contains the text"""
        return self.where(q=text)

    def get(self, asset_id: int) -> Asset | None:
        return next(iter(self.where(availability=None).where(id=asset_id)), None)


class _Projects:
    """Project groups. all(status=None), get(id), analyse() to (re)group."""

    def all(self, status: str | None = None) -> list[Project]:
        """projects, optionally only 'proposed', 'confirmed' or 'ignored'"""
        r = _call("GET", "/api/scripting/projects")["items"]
        return [Project(d) for d in r if status is None or d["status"] == status]

    def get(self, project_id: int) -> Project | None:
        return next((p for p in self.all() if p.id == project_id), None)

    def analyse(self, steps: Iterable[str] = ("classify", "group"), force: bool = False) -> Op:
        """Run Analyse library (classify files, group projects) in the background."""
        return _op("library.analyse", steps=list(steps), force=force)


class _Products:
    """Your shop products. all(), get(id), find(text)."""

    def all(self) -> list[Product]:
        return [Product(d) for d in _call("GET", "/api/scripting/products")["items"]]

    def get(self, product_id: int) -> Product | None:
        return next((p for p in self.all() if p.id == product_id), None)

    def find(self, text: str) -> list[Product]:
        """products whose title contains the text (any case)"""
        t = text.lower()
        return [p for p in self.all() if t in str(p._d.get("title", "")).lower()]


class _Filaments:
    """Your filament library."""

    def all(self) -> list[Filament]:
        return [Filament(d) for d in _call("GET", "/api/scripting/filaments")["items"]]


class _Printers:
    """Your printers."""

    def all(self) -> list[Printer]:
        return [Printer(d) for d in _call("GET", "/api/scripting/printers")["items"]]


class _Queue:
    """The slice queue. list(), slice(product, ...), wait()."""

    def list(self) -> dict[str, Any]:
        """{'items': [...], 'counts': {...}} of assisted slices, newest first"""
        return _call("GET", "/api/scripting/queue")

    def slice(self, product: Product | int, slicer: str | None = None, printer: Printer | int | None = None, reference_variant: int | None = None) -> Op:
        """queue a slice of a product (slicer chosen from its file when None)"""
        return _op("slice.queue", product_id=getattr(product, "id", product), slicer=slicer, printer_id=getattr(printer, "id", printer), reference_variant_id=reference_variant)

    def wait(self, timeout: float = 3600, every: float = 5) -> dict[str, Any]:
        """wait until nothing is queued or running (Apply runs only)"""
        require_apply("waiting for slices")
        flush()
        t0 = _time.time()
        while _time.time() - t0 < timeout:
            q = self.list()
            if not (q["counts"].get("queued") or q["counts"].get("running")):
                return q
            _time.sleep(every)
        raise ForgeError("the slices did not finish in time")


class _Files:
    """File actions: move(asset, folder), quarantine(asset), undo(batch). Moves stay inside write locations and are always undoable."""

    def move(self, asset: Asset | int, folder: str, name: str | None = None) -> Op:
        return _op("asset.move", id=getattr(asset, "id", asset), dest_dir=str(folder), name=name)

    def quarantine(self, asset: Asset | int) -> Op:
        return _op("asset.quarantine", id=getattr(asset, "id", asset))

    def undo(self, batch: str | None = None) -> Op:
        """put back the files moved by an earlier run (its batch id is shown after the run); None = this run's own moves"""
        return _op("files.undo", batch=batch or BATCH)

    def duplicates(self, items: Iterable[Asset] | None = None) -> dict[str, AssetList]:
        """groups of identical files (same content): {sha256: AssetList}, only groups of two or more"""
        lst = AssetList(items) if items is not None else assets.all()
        return {k: v for k, v in lst.where(sha256__isnull=False).group_by("sha256").items() if len(v) > 1}


def sql(query: str, *params: Any) -> list[dict[str, Any]]:
    """Run a read-only SELECT on the Forge database and get rows as dicts. Example: sql('select extension, count(*) n from assets group by 1')"""
    r = _call("POST", "/api/scripting/sql", {"sql": query, "params": list(params)})
    return [dict(zip(r["columns"], row)) for row in r["rows"]]


assets = _Assets()
projects = _Projects()
products = _Products()
filaments = _Filaments()
printers = _Printers()
queue = _Queue()
files = _Files()

__all__ = ["assets", "projects", "products", "filaments", "printers", "queue", "files", "sql", "log", "progress", "table", "flush", "dry_run", "require_apply",
           "ForgeError", "Asset", "AssetList", "Project", "Product", "Filament", "Printer", "Op", "ASSET_FIELDS", "BATCH"]
