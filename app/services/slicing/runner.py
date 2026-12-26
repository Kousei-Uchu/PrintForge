"""Run a slice job from an engine plan: plate by plate, first slicer, back-up slicer, switch rule (0.49.0, DECISIONS D80-D83).

The plan is stored on the job (`inputs_json["engine_plan"]`) by `assisted.slicing.start_slice`:
  primary / fallback   the slicers to try, in order (fallback None = the owner chose one slicer; never second-guessed)
  rule_applies / rule  after a Bambu Studio slice, redo it in OrcaSlicer when the owner's rule (Settings -> slicing.switch_rule) is true
  plates               plate numbers to slice, one run each ([0] = everything in one run, for files without plates)
  profiles             {slicer: {"machine": path|None, "process": path|None, "filaments": [paths]}} - passed with --load-settings / --load-filaments
  executables          {slicer: path}
  orca_fixes           Bambu "-1" values to replace in the copy handed to OrcaSlicer

What "plate by plate" means: a 3MF can hold several plates (build beds). `--slice 0` slices them all in one run, and one bad plate fails the whole run.
Here plate 1 is one run, plate 2 the next, and so on. A plate that works keeps its G-code; one that fails is reported by number, and only the failed
plates are handed to the back-up slicer.
"""
from __future__ import annotations

import logging
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any

from app.core import switch_rule
from app.services.slicing import cli, gcode, native

log = logging.getLogger("forge.slicing")
LABEL = {"bambu_studio": "Bambu Studio", "orcaslicer": "OrcaSlicer"}


class Cancelled(Exception):
    pass


class PlannedRun:
    """One job's attempts. `mgr` is the SliceManager (for its process table, cancel flags and timeout)."""

    def __init__(self, mgr: Any, job_id: int, inputs: dict[str, Any], work: Path, local: Path):
        self.mgr, self.job_id, self.inputs, self.work, self.local = mgr, job_id, inputs, work, local
        self.plan: dict[str, Any] = inputs["engine_plan"]
        self.timeout = mgr._cfg.jobs.slice_timeout_seconds
        self.log_tail = ""
        self.attempts: list[dict[str, Any]] = []       # one record per slicer run, kept in the result
        self._orca_copy: Path | None = None

    # ---------------------------------------------------------------- one process
    def _exec(self, argv: list[str], log_path: Path, cwd: Path) -> tuple[int | None, str | None]:
        with log_path.open("wb") as logf:
            try:
                proc = subprocess.Popen(argv, stdout=logf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=str(cwd), **cli.popen_kwargs())
            except OSError as exc:
                return None, f"could not start slicer: {exc}"
            with self.mgr._lock:
                self.mgr._procs[self.job_id] = proc
            if self.job_id in self.mgr._cancelled:
                cli.kill_tree(proc)
            try:
                code = proc.wait(timeout=self.timeout)
            except subprocess.TimeoutExpired:
                cli.kill_tree(proc)
                proc.wait()
                return None, f"slicer exceeded the {self.timeout}s time limit and was stopped"
        if self.job_id in self.mgr._cancelled:
            raise Cancelled()
        return code, None

    def _input_for(self, engine: str) -> Path:
        """The file handed to `engine`. OrcaSlicer gets a copy with Bambu Studio's "-1" (auto) values replaced where Orca refuses them."""
        if engine != "orcaslicer" or not self.plan.get("orca_fixes"):
            return self.local
        if self._orca_copy is None:
            dst = self.work / "in-orca" / self.local.name
            try:
                info = native.write_copy(self.local, dst, orca_fixes=self.plan["orca_fixes"])
                self._orca_copy = dst
                if info["orca_fixes"]:
                    self.attempts.append({"note": "values OrcaSlicer refuses were replaced in its copy: " + ", ".join(info["orca_fixes"])})
            except native.NativeError:
                self._orca_copy = self.local
        return self._orca_copy

    # ---------------------------------------------------------------- one plate in one slicer
    def run_plate(self, engine: str, plate: int) -> dict[str, Any]:
        prof = (self.plan.get("profiles") or {}).get(engine) or {}
        outdir = self.work / f"out-{engine}" / f"plate-{plate}"
        if outdir.exists():
            shutil.rmtree(outdir)
        outdir.mkdir(parents=True)
        out_name = f"{Path(self.local.name).stem}.sliced.3mf"
        argv = cli.build_command(self.plan["executables"][engine], input_path=str(self._input_for(engine)), outdir=str(outdir), out_name=out_name,
                                 plate=plate, machine=prof.get("machine"), process=prof.get("process"), filaments=list(prof.get("filaments") or []))
        log_path = self.work / f"slicer-{engine}-plate-{plate}.log"
        code, err = self._exec(argv, log_path, self.work)
        tail = log_path.read_bytes()[-6000:].decode("utf-8", errors="replace") if log_path.exists() else ""
        self.log_tail = tail
        rec: dict[str, Any] = {"slicer": engine, "plate": plate, "exit_code": code, "argv": argv, "ok": False, "error": None}
        if err:
            rec["error"] = err
            return rec
        if code != 0:
            rec["error"] = cli.explain_failure(str(outdir), code, tail)
            return rec
        produced = outdir / out_name
        if not produced.is_file():
            found = sorted(outdir.rglob("*.3mf"), key=lambda p: p.stat().st_mtime, reverse=True)
            if not found:
                rec["error"] = "slicer exited successfully but wrote no 3MF into the output folder"
                return rec
            produced = found[0]
        parsed = cli.parse_sliced_3mf(str(produced))
        rec.update(ok=True, output_3mf=str(produced), parsed=parsed, gcode=self._extract_gcode(produced, outdir))
        return rec

    @staticmethod
    def _extract_gcode(sliced: Path, outdir: Path) -> list[str]:
        """Write the plate's G-code out of the sliced 3MF (streamed, a plate can be hundreds of MB) so it can be measured."""
        paths: list[str] = []
        try:
            with zipfile.ZipFile(sliced) as zf:
                for info in zf.infolist():
                    if info.filename.lower().endswith(".gcode"):
                        dst = outdir / ("gcode-" + info.filename.rsplit("/", 1)[-1])
                        with zf.open(info) as fi, dst.open("wb") as fo:
                            shutil.copyfileobj(fi, fo, 1024 * 1024)
                        paths.append(str(dst))
        except (OSError, zipfile.BadZipFile):
            pass
        return paths

    def measure(self, results: dict[int, dict[str, Any]]) -> dict[str, Any]:
        files = [g for r in results.values() for g in r.get("gcode") or []]
        a = gcode.analyse_many(files) if files else {"total_mm": 0.0, "tower_mm": 0.0, "purged_mm": 0.0, "tool_changes": 0, "filaments_used": 0, "files": []}
        a["plates"] = len(results)
        return a

    # ---------------------------------------------------------------- the whole job
    def run(self) -> dict[str, Any]:
        plan = self.plan
        plates: list[int] = list(plan.get("plates") or [0]) if plan.get("per_plate", True) else [0]
        engines = [plan["primary"]] + ([plan["fallback"]] if plan.get("fallback") else [])
        good: dict[int, dict[str, Any]] = {}
        failures: dict[int, list[str]] = {}
        remaining = plates
        for n, engine in enumerate(engines):
            if not remaining:
                break
            if n:
                self.attempts.append({"note": f"{LABEL[engine]} is the back-up: it is tried for plate(s) "
                                              f"{', '.join(str(p) if p else 'all' for p in remaining)} that {LABEL[engines[0]]} could not slice"})
            still: list[int] = []
            for p in remaining:
                rec = self.run_plate(engine, p)
                self.attempts.append({k: v for k, v in rec.items() if k not in ("parsed", "argv")})
                if rec["ok"]:
                    good[p] = rec
                else:
                    failures.setdefault(p, []).append(f"{LABEL[engine]}: {rec['error']}")
                    still.append(p)
            remaining = still
        rule_info: dict[str, Any] | None = None
        if good and not remaining and plan.get("rule_applies") and engines[0] == "bambu_studio" and "orcaslicer" in (plan.get("executables") or {}):
            rule_info = self._apply_rule(good)
        return {"good": good, "failures": {p: failures[p] for p in remaining}, "rule": rule_info, "plates": plates}

    def _apply_rule(self, good: dict[int, dict[str, Any]]) -> dict[str, Any]:
        """After a clean Bambu Studio slice: measure purge + tower, evaluate the owner's rule, and redo the plates in OrcaSlicer when it is true.
        An Orca plate replaces the Bambu one only when it succeeded; a plate Orca cannot slice keeps its Bambu result."""
        a = self.measure(good)
        vals = switch_rule.measures(a["purged_mm"], a["tower_mm"], a["total_mm"], tool_changes=a["tool_changes"], filaments=a["filaments_used"], plates=len(good))
        info: dict[str, Any] = {"rule": self.plan["rule"], "values": {k: round(v, 3) for k, v in vals.items()}, "switched": False}
        if a["total_mm"] <= 0:
            info["note"] = "no filament was measured in the Bambu Studio G-code, so the rule was not applied"
            return info
        try:
            redo = switch_rule.evaluate(self.plan["rule"], vals)
        except switch_rule.RuleError as exc:
            info["note"] = f"the switch rule could not be applied ({exc}); the Bambu Studio slice was kept"
            return info
        info["result"] = redo
        if not redo:
            return info
        replaced: list[int] = []
        for p in list(good):
            rec = self.run_plate("orcaslicer", p)
            self.attempts.append({k: v for k, v in rec.items() if k not in ("parsed", "argv")})
            if rec["ok"]:
                good[p] = rec
                replaced.append(p)
        info["switched"] = bool(replaced)
        info["replaced_plates"] = replaced
        if len(replaced) < len(good):
            info["note"] = "OrcaSlicer could not slice every plate; those plates keep their Bambu Studio result"
        return info
