"""Slicer command-line construction, probing and output parsing.

Only flags that the slicers' own documentation lists are ever used (verified 2026-11-17, see DECISIONS D18):
OrcaSlicer wiki `cli_actions` and the Bambu Studio wiki "Command Line Usage". Nothing here invents a flag.
"""
from __future__ import annotations

import os
import subprocess
import xml.etree.ElementTree as ET
import io
import zipfile
from datetime import datetime, timezone
from typing import Any

# Flags documented for both slicers and used by Forge. G-code export is NOT among them: neither wiki documents it,
# so statistics come from the sliced 3MF that `--export-3mf` writes.
USED_FLAGS = ("--load-settings", "--load-filaments", "--slice", "--outputdir", "--export-3mf")
PROBE_FLAGS = USED_FLAGS + ("--info",)

MAX_SLICE_INFO_BYTES = 8 * 1024 * 1024


def build_command(executable: str, *, input_path: str, outdir: str, out_name: str, plate: int,
                  machine: str | None, process: str | None, filaments: list[str]) -> list[str]:
    """Argument vector (never a shell string). `--load-settings` takes up to one machine and one process file,
    `--load-filaments` any number, both as ';'-separated lists (documented)."""
    if plate < 0:
        raise ValueError("plate must be 0 (all plates) or a plate number >= 1")
    argv = [executable]
    settings = [p for p in (machine, process) if p]
    if settings:
        argv += ["--load-settings", ";".join(settings)]
    if filaments:
        argv += ["--load-filaments", ";".join(filaments)]
    argv += ["--slice", str(plate), "--outputdir", outdir, "--export-3mf", out_name, input_path]
    return argv


def build_export_command(executable: str, *, input_path: str, outdir: str, out_name: str,
                         machine: str | None, process: str | None, filaments: list[str]) -> list[str]:
    """Like `build_command` but WITHOUT `--slice`: load the settings and write the project out (`--export-3mf`), so a GUI can open a project
    that already has the chosen printer, process and filament presets (D57). Whether a slicer writes a usable project this way is unverified."""
    argv = [executable]
    settings = [p for p in (machine, process) if p]
    if settings:
        argv += ["--load-settings", ";".join(settings)]
    if filaments:
        argv += ["--load-filaments", ";".join(filaments)]
    argv += ["--outputdir", outdir, "--export-3mf", out_name, input_path]
    return argv


def kill_tree(proc: subprocess.Popen) -> None:
    """Terminate the slicer and anything it spawned."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=10)
        else:
            import signal
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def popen_kwargs() -> dict[str, Any]:
    return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)} if os.name == "nt" \
        else {"start_new_session": True}


def probe(executable: str, timeout: int) -> dict[str, Any]:
    """Run `<exe> --help` (documented by both slicers) and report which of the flags Forge uses it mentions.

    This checks the *installed* binary rather than trusting documentation. If nothing is printed (some Windows
    GUI-subsystem builds attach no console) the capabilities stay unverified; they are not assumed present.
    """
    out: dict[str, Any] = {"checked_at": datetime.now(timezone.utc).isoformat(), "executable": executable,
                           "ok": False, "exit_code": None, "banner": [], "flags": {}, "verified": False, "error": None}
    try:
        proc = subprocess.Popen([executable, "--help"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, **popen_kwargs())
        try:
            data, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            proc.communicate()
            out["error"] = f"--help did not finish within {timeout}s"
            return out
    except OSError as exc:
        out["error"] = f"could not start: {exc}"
        return out
    text = data.decode("utf-8", errors="replace")
    out["exit_code"] = proc.returncode
    out["banner"] = [ln.strip() for ln in text.splitlines() if ln.strip()][:4]
    if not text.strip():
        out["error"] = "no output captured; capabilities unverified (a Windows GUI build may not print to a console)"
        return out
    out["flags"] = {f: f in text for f in PROBE_FLAGS}
    out["verified"] = True
    out["ok"] = all(out["flags"][f] for f in USED_FLAGS)
    if not out["ok"]:
        missing = [f for f in USED_FLAGS if not out["flags"][f]]
        out["error"] = "installed slicer's --help does not mention: " + ", ".join(missing)
    return out


# ----------------------------------------------------------------------------- output parsing

def _f(value: str | None) -> float | None:
    try:
        return None if value is None or value == "" else float(value)
    except ValueError:
        return None


MAX_GCODE_BYTES = 600 * 1024 * 1024     # stop reading a G-code member after this much text (a guard, not a limit on normal files)
MAX_LAYERS = 100_000


def parse_layer_heights(zf: zipfile.ZipFile, names: list[str]) -> tuple[dict[str, Any], list[str]]:
    """Per-layer heights from the G-code members of a sliced 3MF, read from the slicer's own layer-change comments
    (`; CHANGE_LAYER`, `; Z_HEIGHT: <top of layer>`, `; LAYER_HEIGHT: <layer thickness>` as written by Bambu Studio 02.09, CONFIRMED on a real
    sliced file; the older `;LAYER_CHANGE`, `;Z:`, `;HEIGHT:` form is also read, but that form is NOT confirmed against a real Orca file).

    Stored as runs of equal heights, [[height_mm, layers], ...], so adaptive layer heights cost a few entries and a 500-layer
    print stays small; the layer tops are the running sum. Format confirmed from the slicers' documented/typical output only, not
    against a live install: if a slicer writes the comments differently, the plate is simply left out and a warning says so."""
    out: dict[str, Any] = {}
    warnings: list[str] = []
    for name in sorted(n for n in names if n.lower().endswith(".gcode"))[:50]:
        heights: list[float] = []
        pending_z = pending_h = None
        in_layer = False
        prev_z = 0.0
        read = 0
        truncated = False

        def close_layer() -> None:
            nonlocal prev_z
            if not in_layer or pending_z is None:
                return
            h = pending_h if pending_h is not None else pending_z - prev_z
            if h > 0:
                heights.append(round(h, 4))
            prev_z = pending_z

        try:
            with zf.open(name) as raw:
                for line in io.TextIOWrapper(raw, encoding="utf-8", errors="ignore"):
                    read += len(line)
                    if read > MAX_GCODE_BYTES or len(heights) >= MAX_LAYERS:
                        truncated = True
                        break
                    if not line.startswith(";"):
                        continue
                    body = line[1:].lstrip()
                    if body.startswith("LAYER_CHANGE") or body.startswith("CHANGE_LAYER"):
                        close_layer()
                        in_layer, pending_z, pending_h = True, None, None
                    elif in_layer and (body.startswith("Z:") or body.startswith("Z_HEIGHT:")):
                        pending_z = _f(body.split(":", 1)[1].strip())
                    elif in_layer and pending_h is None and (body.startswith("HEIGHT:") or body.startswith("LAYER_HEIGHT:")):
                        # the first one after the layer change is the layer's own thickness (Bambu Studio repeats LAYER_HEIGHT per feature)
                        pending_h = _f(body.split(":", 1)[1].strip())
                close_layer()
        except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
            warnings.append(f"{name}: could not read layer heights ({exc})")
            continue
        if truncated:
            warnings.append(f"{name}: layer heights read only partly (size/layer guard)")
        if not heights:
            warnings.append(f"{name}: no layer-change comments found, so no layer heights were saved")
            continue
        runs: list[list[float]] = []
        for h in heights:
            if runs and runs[-1][0] == h:
                runs[-1][1] += 1
            else:
                runs.append([h, 1])
        out[name.rsplit("/", 1)[-1]] = {"layers": len(heights), "runs": runs, "total_height_mm": round(sum(heights), 4), "source": "gcode_layer_change"}
    return out, warnings


def expand_layer_heights(entry: dict[str, Any]) -> tuple[list[float], list[float]]:
    """(heights, layer tops) for one plate's saved entry, for drawing layer lines and stepped slopes."""
    heights = [h for h, n in entry["runs"] for _ in range(int(n))]
    tops, z = [], 0.0
    for h in heights:
        z += h
        tops.append(round(z, 4))
    return heights, tops


def parse_sliced_3mf(path: str) -> dict[str, Any]:
    """Read slicer-reported statistics from the exported project's `Metadata/slice_info.config`.

    Values are copied from the slicer's own output (verified in the sense that Forge ran the slicer and did not
    estimate them) but the *key names* (`prediction` = seconds, `weight` = grams, filament `used_m`/`used_g`) come from
    the Bambu/Orca file format as commonly produced and have not been confirmed against a live install (D18). Anything
    absent stays None; nothing is defaulted to zero. Raw metadata is retained so a wrong mapping is visible.
    """
    res: dict[str, Any] = {"plates": [], "warnings": [], "has_gcode": [], "totals": {}}
    try:
        zf = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as exc:
        res["warnings"].append(f"output is not a readable 3MF: {exc}")
        return res
    with zf:
        names = zf.namelist()
        res["has_gcode"] = sorted(n for n in names if n.lower().endswith(".gcode"))[:50]
        res["layer_heights"], lh_warn = parse_layer_heights(zf, names)
        res["warnings"].extend(lh_warn)
        if "Metadata/slice_info.config" not in names:
            res["warnings"].append("output 3MF has no Metadata/slice_info.config; no statistics available")
            return res
        info = zf.getinfo("Metadata/slice_info.config")
        if info.file_size > MAX_SLICE_INFO_BYTES:
            res["warnings"].append("slice_info.config is unexpectedly large; not parsed")
            return res
        try:
            root = ET.fromstring(zf.read("Metadata/slice_info.config"))
        except ET.ParseError as exc:
            res["warnings"].append(f"slice_info.config is not valid XML: {exc}")
            return res
    for plate in root.iter("plate"):
        meta = {m.get("key"): m.get("value") for m in plate.findall("metadata") if m.get("key")}
        fils = [{"id": f.get("id"), "type": f.get("type"), "color": f.get("color"),
                 "used_m": _f(f.get("used_m")), "used_g": _f(f.get("used_g"))} for f in plate.findall("filament")]
        res["plates"].append({"index": meta.get("index"), "print_time_seconds": _f(meta.get("prediction")),
                              "weight_g": _f(meta.get("weight")), "filaments": fils, "raw_metadata": meta})
    if not res["plates"]:
        res["warnings"].append("slice_info.config contains no <plate> entries")
        return res

    def total(values: list[float | None], label: str) -> float | None:
        if any(v is None for v in values):
            res["warnings"].append(f"{label} not reported for every plate; total left empty")
            return None
        return round(sum(values), 3)  # type: ignore[arg-type]

    plates = res["plates"]
    t = res["totals"]
    t["print_time_seconds"] = total([p["print_time_seconds"] for p in plates], "print time")
    t["filament_grams"] = total([p["weight_g"] for p in plates], "filament weight")
    meters = [f["used_m"] for p in plates for f in p["filaments"]]
    t["filament_meters"] = total(meters, "filament length") if meters else None
    return res


def gcode_filament_count(outdir: str) -> tuple[int | None, str | None]:
    """(filaments the slicer actually used settings for, printer model it reported) read from the header of a G-code file the slicer left in `outdir`
    (`; filament_colour = #a;#b` and `; printer_model = ...` are written by both slicers). (None, None) when there is no readable G-code.
    Used to explain a crash AFTER slicing: a slicer that ignored the file's own settings reports one default filament (0.45.1)."""
    try:
        files = sorted((p for p in os.scandir(outdir) if p.name.lower().endswith(".gcode")), key=lambda e: e.stat().st_mtime, reverse=True)
        if not files:
            return None, None
        with open(files[0].path, "rb") as f:
            head = f.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
    except OSError:
        return None, None
    n = model = None
    for line in head.splitlines():
        if line.startswith("; filament_colour ="):
            n = len([c for c in line.split("=", 1)[1].strip().split(";") if c.strip()])
        elif line.startswith("; printer_model ="):
            model = line.split("=", 1)[1].strip() or None
    return n, model


# ----------------------------------------------------------------------------- several runs, one result (0.49.0)

# Exit codes whose meaning is CONFIRMED by a real run: the console said "Param values in 3mf/config error ... not in range" and the process
# returned -18 (Windows shows the signed value; a shell shows 238). Other codes are not guessed at: the slicer's own words are shown instead.
_KNOWN_CODES = {238: "Invalid parameter value(s) included in the 3mf file."}
_ERR_MARKERS = ("error", "not in range", "failed", "cannot", "can not", "invalid", "unprintable", "out of", "collision", "outside")


def explain_failure(outdir: str, code: int | None, log_text: str = "") -> str:
    """One sentence for a failed run: what the slicer said (its own error lines), the confirmed meaning of the exit code if there is one, and, when
    a crash came after G-code was written, what the slicer sliced with (0.45.1). Never invents a meaning for an unknown code."""
    base = f"slicer exited with code {code}"
    if code is None:
        return base
    lines = [ln.strip() for ln in (log_text or "").replace("\r", "").splitlines() if ln.strip()]
    said: list[str] = []
    for i, ln in enumerate(lines):
        low = ln.lower()
        if low.startswith("param values in 3mf/config error"):
            said = [x for x in lines[i + 1:i + 5] if "not in range" in x or ":" in x][:3]
            break
    if not said:
        said = [ln for ln in lines if any(m in ln.lower() for m in _ERR_MARKERS)
                and not ln.lower().startswith(("slic3r::cli::run found error", "[info]", "[debug]"))][-2:]
    msg = _KNOWN_CODES.get(code & 0xFF)
    if msg:
        msg = f"{msg} (slicer code {code & 0xFF})"
    else:
        msg = base
    if said:
        msg += ": " + "; ".join(x[:160] for x in said)
    try:
        used, model = gcode_filament_count(outdir)
        if used is not None:
            msg += f". It had already written G-code, using {used} filament(s)" + (f" and printer '{model}'" if model else " and no printer model")
    except Exception:       # diagnostics only
        pass
    return msg[:500]


def merge_parsed(runs: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    """One `parse_sliced_3mf`-shaped result from several per-plate runs. `runs` = [(label, parsed)]; plates are concatenated, warnings are prefixed
    with their label, totals are summed again (a total stays None when any plate did not report it), and layer-height entries that two runs both
    name `plate_1.gcode` (each run's own plate is plate 1 of its output) are kept apart by label."""
    res: dict[str, Any] = {"plates": [], "warnings": [], "has_gcode": [], "totals": {}, "layer_heights": {}}
    for label, p in runs:
        res["plates"].extend(p.get("plates") or [])
        res["warnings"].extend(f"{label}: {w}" for w in p.get("warnings") or [])
        res["has_gcode"].extend(p.get("has_gcode") or [])
        for k, v in (p.get("layer_heights") or {}).items():
            key = k if k not in res["layer_heights"] else f"{k} ({label})"
            res["layer_heights"][key] = v
    plates = res["plates"]
    if not plates:
        return res

    def total(values: list[float | None], what: str) -> float | None:
        if any(v is None for v in values):
            res["warnings"].append(f"{what} not reported for every plate; total left empty")
            return None
        return round(sum(values), 3)  # type: ignore[arg-type]

    t = res["totals"]
    t["print_time_seconds"] = total([p["print_time_seconds"] for p in plates], "print time")
    t["filament_grams"] = total([p["weight_g"] for p in plates], "filament weight")
    meters = [f["used_m"] for p in plates for f in p["filaments"]]
    t["filament_meters"] = total(meters, "filament length") if meters else None
    return res
