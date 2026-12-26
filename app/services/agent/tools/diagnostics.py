"""Diagnostics tools (0.48.0): the agent can read Forge's own log and source (read only) and write a fix PROPOSAL as a Markdown file.

It can never change the source: `propose_source_fix` only creates a new .md file in the share folder (default ~/Shared/forge-share, changeable in Settings
as `export.share_dir`), with a generated name, so the owner (or Claude Code / OpenCode over MCP) applies the change by hand after reading it.
Source access is an allow-list: app/, tests/, scripts/, alembic/, the shipped config examples and the top-level docs. Never config.yaml, .env, data/, the
database or backups. Log lines are already secret-redacted when written.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.core.config import PROJECT_ROOT
from app.services.agent.tools.base import ToolContext, ToolError, tool

SOURCE_DIRS = ("app", "tests", "scripts", "alembic")
CONFIG_OK = {"config.example.yaml", "default_profiles.yaml", "file_formats.yaml", "folder_rules.yaml"}
ROOT_OK = {"DECISIONS.md", "IMPLEMENTATION_STATUS.md", "README.md", "ROADMAP.md", "pyproject.toml", "requirements.txt"}
TEXT_EXT = {".py", ".js", ".html", ".css", ".md", ".yaml", ".yml", ".toml", ".txt", ".json", ".bat", ".ps1", ".ini", ".mako"}
MAX_READ_LINES, MAX_BYTES = 400, 1_500_000


def share_dir(cfg: Any) -> Path:
    return Path(str(cfg.export.share_dir)).expanduser()


def _source_path(rel: str) -> Path:
    rel = rel.replace("\\", "/").lstrip("/")
    p = (PROJECT_ROOT / rel).resolve()
    try:
        parts = p.relative_to(PROJECT_ROOT.resolve()).parts
    except ValueError:
        raise ToolError("that path is outside the Forge source")
    ok = (len(parts) == 1 and parts[0] in ROOT_OK) or (parts and parts[0] in SOURCE_DIRS) or (len(parts) == 2 and parts[0] == "config" and parts[1] in CONFIG_OK)
    if not ok or "__pycache__" in parts or p.suffix.lower() not in TEXT_EXT:
        raise ToolError("that file is not readable here (only Forge's own source, tests, scripts, migrations, config examples and top-level docs are)")
    return p


def _log_lines(cfg: Any, max_files: int = 3) -> list[str]:
    """Newest last. Reads forge.log and up to `max_files - 1` rotated files."""
    base = cfg.log_dir / "forge.log"
    files = [base] + [base.with_name(f"forge.log.{i}") for i in range(1, max_files)]
    out: list[str] = []
    for f in reversed([f for f in files if f.is_file()]):
        try:
            out.extend(f.read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            continue
    return out


def _parse(line: str) -> dict[str, Any]:
    try:
        d = json.loads(line)
        return d if isinstance(d, dict) else {"message": line}
    except ValueError:
        return {"message": line, "level": "RAW"}


def _ts(d: dict[str, Any]) -> datetime | None:
    try:
        return datetime.fromisoformat(str(d.get("ts", "")).rstrip("Z")).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def register(reg: Any) -> None:
    class ReadLog(BaseModel):
        lines: int = Field(80, ge=1, le=300, description="how many matching lines to return (newest last)")
        level: str | None = Field(None, description="minimum level: DEBUG, INFO, WARNING, ERROR")
        contains: str | None = Field(None, max_length=200, description="only lines containing this text (case-insensitive)")
        logger: str | None = Field(None, max_length=100, description="only this logger name prefix, e.g. forge.autopilot")
        since_minutes: int | None = Field(None, ge=1, le=60 * 24 * 14)

    _RANK = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}

    @tool(reg, "read_forge_log", "Read recent lines of Forge's own log (secrets are already removed). Filter by level, text, logger name or age.", ReadLog, "diagnostics",
          external_text=True)
    def read_log(ctx: ToolContext, a: ReadLog) -> Any:
        floor = _RANK.get((a.level or "").upper(), 0)
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=a.since_minutes) if a.since_minutes else None
        needle = (a.contains or "").lower()
        hits: list[dict[str, Any]] = []
        for raw in _log_lines(ctx.cfg):
            d = _parse(raw)
            if _RANK.get(str(d.get("level", "")).upper(), 20) < floor:
                continue
            if a.logger and not str(d.get("logger", "")).startswith(a.logger):
                continue
            if needle and needle not in raw.lower():
                continue
            if cutoff and ((t := _ts(d)) is None or t < cutoff):
                continue
            hits.append({"ts": d.get("ts"), "level": d.get("level"), "logger": d.get("logger"), "message": str(d.get("message", ""))[:400],
                         **({"exception": str(d["exception"])[-1500:]} if d.get("exception") else {})})
        return {"matched": len(hits), "lines": hits[-a.lines:], "log_file": str(ctx.cfg.log_dir / "forge.log")}

    class Summ(BaseModel):
        since_hours: int = Field(24, ge=1, le=24 * 14)
        top: int = Field(10, ge=1, le=30)

    @tool(reg, "summarise_forge_errors", "Group the errors and warnings of the last hours by cause (logger, message, last exception line) with counts and one sample traceback each. Start here when something is wrong.",
          Summ, "diagnostics", external_text=True)
    def summarise_errors(ctx: ToolContext, a: Summ) -> Any:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=a.since_hours)
        groups: dict[tuple, dict[str, Any]] = {}
        counts: Counter = Counter()
        for raw in _log_lines(ctx.cfg):
            d = _parse(raw)
            lvl = str(d.get("level", "")).upper()
            t = _ts(d)
            if lvl not in ("ERROR", "CRITICAL", "WARNING") or (t is not None and t < cutoff):
                continue
            exc = str(d.get("exception") or "").strip().splitlines()
            key = (lvl, d.get("logger"), re.sub(r"\d+", "N", str(d.get("message", "")))[:120], (exc[-1][:160] if exc else ""))
            counts[key] += 1
            g = groups.setdefault(key, {"level": lvl, "logger": d.get("logger"), "message": str(d.get("message", ""))[:300], "last_exception_line": exc[-1][:300] if exc else None,
                                        "first_seen": d.get("ts"), "sample_traceback": "\n".join(exc[-14:])[:2000] if exc else None})
            g["last_seen"], g["count"] = d.get("ts"), counts[key]
        rows = sorted(groups.values(), key=lambda g: (g["level"] != "ERROR", -g["count"]))[:a.top]
        return {"window_hours": a.since_hours, "distinct_problems": len(groups), "problems": rows}

    class ListSrc(BaseModel):
        folder: str = Field("app", max_length=200, description="a folder under the project, e.g. app/services/assisted")
        contains: str | None = Field(None, max_length=100, description="only file names containing this")

    @tool(reg, "list_source_files", "List Forge's own source files in a folder (read only).", ListSrc, "diagnostics")
    def list_src(ctx: ToolContext, a: ListSrc) -> Any:
        base = (PROJECT_ROOT / a.folder.replace("\\", "/").lstrip("/")).resolve()
        try:
            top = base.relative_to(PROJECT_ROOT.resolve()).parts
        except ValueError:
            raise ToolError("that folder is outside the Forge source")
        if not top or top[0] not in SOURCE_DIRS or not base.is_dir():
            raise ToolError(f"choose a folder under {', '.join(SOURCE_DIRS)}")
        files = [p for p in sorted(base.rglob("*")) if p.is_file() and "__pycache__" not in p.parts and p.suffix.lower() in TEXT_EXT
                 and (not a.contains or a.contains.lower() in p.name.lower())]
        return {"folder": a.folder, "count": len(files), "files": [{"path": str(p.relative_to(PROJECT_ROOT)).replace("\\", "/"), "lines": sum(1 for _ in p.open("rb"))}
                                                                    for p in files[:200]]}

    class ReadSrc(BaseModel):
        path: str = Field(..., max_length=300, description="e.g. app/services/assisted/plate.py")
        start: int = Field(1, ge=1)
        end: int | None = Field(None, ge=1, description=f"last line (at most {MAX_READ_LINES} lines per call)")

    @tool(reg, "read_source_file", "Read lines of one Forge source file (read only, line numbers included).", ReadSrc, "diagnostics", external_text=True)
    def read_src(ctx: ToolContext, a: ReadSrc) -> Any:
        p = _source_path(a.path)
        if not p.is_file():
            raise ToolError("no such file")
        if p.stat().st_size > MAX_BYTES:
            raise ToolError("file is too large to read here")
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        end = min(a.end or a.start + MAX_READ_LINES - 1, a.start + MAX_READ_LINES - 1, len(lines))
        return {"path": a.path.replace("\\", "/"), "total_lines": len(lines), "start": a.start, "end": end,
                "text": "\n".join(f"{i + 1}: {lines[i]}" for i in range(a.start - 1, end))}

    class SearchSrc(BaseModel):
        pattern: str = Field(..., min_length=2, max_length=200, description="a regular expression")
        folder: str = Field("app", max_length=200)
        max_hits: int = Field(40, ge=1, le=100)

    @tool(reg, "search_source", "Search Forge's source with a regular expression (read only). Returns file, line number and the line.", SearchSrc, "diagnostics", external_text=True)
    def search_src(ctx: ToolContext, a: SearchSrc) -> Any:
        try:
            rx = re.compile(a.pattern, re.I)
        except re.error as exc:
            raise ToolError(f"bad regular expression: {exc}")
        base = (PROJECT_ROOT / a.folder.replace("\\", "/").lstrip("/")).resolve()
        try:
            top = base.relative_to(PROJECT_ROOT.resolve()).parts
        except ValueError:
            raise ToolError("that folder is outside the Forge source")
        if not top or top[0] not in SOURCE_DIRS or not base.is_dir():
            raise ToolError(f"choose a folder under {', '.join(SOURCE_DIRS)}")
        hits: list[dict[str, Any]] = []
        for p in sorted(base.rglob("*")):
            if not p.is_file() or "__pycache__" in p.parts or p.suffix.lower() not in TEXT_EXT or p.stat().st_size > MAX_BYTES:
                continue
            for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if rx.search(line):
                    hits.append({"path": str(p.relative_to(PROJECT_ROOT)).replace("\\", "/"), "line": n, "text": line.strip()[:220]})
                    if len(hits) >= a.max_hits:
                        return {"hits": hits, "truncated": True}
        return {"hits": hits, "truncated": False}

    class Propose(BaseModel):
        title: str = Field(..., min_length=5, max_length=120, description="short name of the problem")
        problem: str = Field(..., min_length=20, max_length=4000, description="what goes wrong, in plain words, and how to reproduce it")
        evidence: str = Field(..., min_length=5, max_length=6000, description="log lines or traceback that show it (copy them from read_forge_log)")
        root_cause: str = Field(..., min_length=10, max_length=4000, description="why it happens, citing file and line numbers you actually read")
        proposed_change: str = Field(..., min_length=10, max_length=12000, description="the change: a unified diff or the exact replacement code per file")
        files: list[str] = Field(default_factory=list, max_length=30, description="source files the change touches")
        risk: str = Field("", max_length=1500, description="what could break, what you could not verify")
        test_plan: str = Field("", max_length=2000, description="how to check the fix worked")
        severity: str = Field("medium", pattern="^(low|medium|high|critical)$")

    @tool(reg, "propose_source_fix",
          "Write a bug report with a proposed source fix to a Markdown file in the share folder (default ~/Shared/forge-share). It NEVER edits Forge's source: the owner or a coding agent applies it after reading. "
          "Only call it after summarise_forge_errors / read_forge_log and read_source_file, and quote real log lines and real line numbers.",
          Propose, "diagnostics", mutates=True, summarise=lambda a: f"Write a fix proposal: {a.title}")
    def propose_fix(ctx: ToolContext, a: Propose) -> Any:
        from app import __version__
        d = share_dir(ctx.cfg)
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ToolError(f"cannot create the share folder {d}: {exc}. Set export.share_dir in Settings")
        now = datetime.now()
        slug = re.sub(r"[^a-z0-9]+", "-", a.title.lower()).strip("-")[:50] or "fix"
        f = d / f"fix-{now:%Y%m%d-%H%M%S}-{slug}.md"
        fence = lambda s, lang="": f"```{lang}\n{s.strip()}\n```"
        body = [f"# {a.title}", "", f"- Forge version: {__version__}", f"- Written: {now:%Y-%m-%d %H:%M}", f"- Severity: {a.severity}", f"- Written by: Forge agent (proposal only, nothing was changed)", "",
                "## Problem", a.problem.strip(), "", "## Evidence", fence(a.evidence), "", "## Root cause", a.root_cause.strip(), "",
                "## Proposed change", *( [fence(a.proposed_change, "diff" if a.proposed_change.lstrip().startswith(("---", "diff", "@@")) else "")] ),
                "", "## Files", *([f"- `{x}`" for x in a.files] or ["- (not listed)"]), "", "## Risk and what was not verified", a.risk.strip() or "(none stated)", "",
                "## How to check it", a.test_plan.strip() or "(none stated)", ""]
        f.write_text("\n".join(body), encoding="utf-8")
        idx = d / "INDEX.md"
        line = f"- {now:%Y-%m-%d %H:%M} [{a.severity}] [{a.title}]({f.name})\n"
        idx.write_text((idx.read_text(encoding="utf-8") if idx.is_file() else "# Forge fix proposals\n\n") + line, encoding="utf-8")
        return {"written": str(f), "index": str(idx)}
