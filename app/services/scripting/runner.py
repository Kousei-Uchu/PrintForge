"""Runs the owner's scripts, one separate Python process each (DECISIONS D60).

A script is the owner's own code running with the owner's permissions, in a fresh Python process: it can crash, hang or be stopped without touching Forge.
What Forge adds: a time limit (the process tree is killed), an output limit, an environment with Forge's own settings and secrets left out (only what Python
needs plus FORGE_URL, FORGE_MODE and FORGE_BATCH), a working folder of its own, and the `forge` module, which reaches Forge only through its web API.
The dry run only covers `forge` actions; ordinary Python in a script (open(), os.remove ...) is not sandboxed, so read a script before pressing Apply.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any

from app.core import notify
from app.core.config import AppConfig
from app.core.exceptions import ForgeError
from app.services.slicing import cli

log = logging.getLogger("forge.scripts")
MARK = "##FORGE## "
APP_DIR = Path(__file__).resolve().parents[2]
LIB_DIR = APP_DIR / "scripting" / "lib"
MAIN = APP_DIR / "scripting" / "runner_main.py"
MAX_LINES, MAX_CHARS, MAX_OPS = 20_000, 3_000_000, 50_000
_KEEP_ENV = {"PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "COMSPEC", "PATHEXT", "LANG", "LC_ALL", "TZ",
             "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "USERNAME", "USERDOMAIN", "OS", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
             # macOS / Linux
             "TMPDIR", "USER", "LOGNAME", "SHELL", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME"}


def script_env(base_url: str, mode: str, batch: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() in _KEEP_ENV}
    env.update(FORGE_URL=base_url.rstrip("/"), FORGE_MODE=mode, FORGE_BATCH=batch, FORGE_LIB=str(LIB_DIR), PYTHONPATH=str(LIB_DIR), PYTHONIOENCODING="utf-8",
               PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    return env


class Run:
    def __init__(self, run_id: str, name: str | None, mode: str, timeout: int):
        self.id, self.name, self.mode, self.timeout = run_id, name, mode, timeout
        self.state = "running"
        self.started_at = time.time()
        self.finished_at: float | None = None
        self.exit_code: int | None = None
        self.lines: list[str] = []
        self.chars = 0
        self.truncated = False
        self.progress: dict[str, Any] | None = None
        self.ops: list[dict[str, Any]] = []
        self.summary: dict[str, Any] | None = None
        self.error: dict[str, Any] | None = None
        self.proc: subprocess.Popen | None = None
        self.stop_reason: str | None = None

    def snapshot(self, since: int = 0) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "mode": self.mode, "state": self.state, "started_at": self.started_at, "finished_at": self.finished_at,
                "seconds": round((self.finished_at or time.time()) - self.started_at, 1), "exit_code": self.exit_code, "timeout": self.timeout, "lines": self.lines[since:],
                "next": len(self.lines), "truncated": self.truncated, "progress": self.progress, "ops": self.ops, "summary": self.summary, "error": self.error, "batch": self.id[:12]}


class ScriptRunner:
    def __init__(self, cfg: AppConfig, max_concurrent: int = 2, keep: int = 30):
        self.cfg, self.max_concurrent, self.keep = cfg, max_concurrent, keep
        self._runs: OrderedDict[str, Run] = OrderedDict()
        self._lock = threading.Lock()

    def start(self, code: str, mode: str, timeout: int, base_url: str, name: str | None = None) -> Run:
        if mode not in ("dry", "apply"):
            raise ForgeError("mode must be 'dry' or 'apply'")
        with self._lock:
            if sum(1 for r in self._runs.values() if r.state == "running") >= self.max_concurrent:
                raise ForgeError(f"{self.max_concurrent} scripts are already running; wait for one to finish or stop it")
            run = Run(uuid.uuid4().hex, name, mode, max(5, min(int(timeout), 6 * 3600)))
            self._runs[run.id] = run
            while len(self._runs) > self.keep:
                self._runs.popitem(last=False)
        work = self.cfg.data_dir / "script_runs" / run.id[:12]
        work.mkdir(parents=True, exist_ok=True)
        script = work / "script.py"
        script.write_text(code, encoding="utf-8")
        try:
            run.proc = subprocess.Popen([sys.executable, "-u", str(MAIN), str(script)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        cwd=str(work), env=script_env(base_url, mode, run.id[:12]), text=True, encoding="utf-8", errors="replace", **cli.popen_kwargs())
        except OSError as exc:
            run.state, run.finished_at, run.error = "failed", time.time(), {"message": f"could not start Python: {exc}"}
            return run
        threading.Thread(target=self._read, args=(run, work), name="forge-script-read", daemon=True).start()
        threading.Thread(target=self._watch, args=(run,), name="forge-script-watch", daemon=True).start()
        return run

    def _read(self, run: Run, work: Path) -> None:
        assert run.proc and run.proc.stdout
        for line in run.proc.stdout:
            line = line.rstrip("\n")
            if line.startswith(MARK):
                try:
                    m = json.loads(line[len(MARK):])
                except ValueError:
                    continue
                t = m.get("type")
                if t == "progress":
                    run.progress = m
                elif t == "ops":
                    room = MAX_OPS - len(run.ops)
                    run.ops.extend(m.get("results", [])[:max(0, room)])
                elif t == "summary":
                    run.summary = m
                elif t == "error":
                    run.error = m
                continue
            run.chars += len(line) + 1
            if len(run.lines) < MAX_LINES and run.chars <= MAX_CHARS:
                run.lines.append(line)
            elif not run.truncated:
                run.truncated = True
                run.lines.append("... output limit reached; the rest is not shown ...")
        run.exit_code = run.proc.wait()
        run.finished_at = time.time()
        run.state = run.stop_reason or ("done" if run.exit_code == 0 else "failed")
        try:
            (work / "run.log").write_text("\n".join(run.lines), encoding="utf-8")
        except OSError:
            pass

    @notify.announces
    def _watch(self, run: Run) -> None:
        deadline = run.started_at + run.timeout
        while run.proc and run.proc.poll() is None:
            if time.time() > deadline:
                run.stop_reason = "timeout"
                run.lines.append(f"Stopped: the script ran for more than {run.timeout} seconds.")
                cli.kill_tree(run.proc)
                return
            time.sleep(0.25)

    def get(self, run_id: str) -> Run | None:
        return self._runs.get(run_id)

    def list(self) -> list[dict[str, Any]]:
        return [{k: v for k, v in r.snapshot().items() if k not in ("lines", "ops")} for r in reversed(self._runs.values())]

    def cancel(self, run_id: str) -> bool:
        r = self._runs.get(run_id)
        if r is None or r.state != "running" or r.proc is None:
            return False
        r.stop_reason = "cancelled"
        cli.kill_tree(r.proc)
        return True

    def wait(self, run_id: str, timeout: float = 60) -> Run:
        r = self._runs[run_id]
        t0 = time.time()
        while r.state == "running" and time.time() - t0 < timeout:
            time.sleep(0.05)
        return r
