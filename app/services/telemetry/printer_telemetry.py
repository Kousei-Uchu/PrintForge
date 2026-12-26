"""Sync cumulative print time from connected printers (Moonraker/Klipper and Bambu Cloud/LAN)."""
from __future__ import annotations

import json
import ssl
import time
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import utcnow
from app.models.production import Printer

BAMBU_API_BASE = "https://api.bambulab.com"


def _moonraker_totals(base_url: str) -> float:
    """Return total print seconds from Moonraker history totals."""
    base = base_url.rstrip("/")
    with httpx.Client(timeout=10.0, follow_redirects=True) as c:
        r = c.get(f"{base}/server/history/totals")
        r.raise_for_status()
        data = r.json()
    # Moonraker: {"result": {"job_totals": {"total_print_time": <seconds>, ...}}}
    totals = ((data or {}).get("result") or {}).get("job_totals") or {}
    secs = totals.get("total_print_time")
    if secs is None:
        secs = totals.get("print_time") or totals.get("total_time")
    if secs is None:
        raise ValueError(f"Moonraker response missing total_print_time: keys={list(totals.keys())}")
    return float(secs)


# ----------------------------------------------------------------------------- Bambu Cloud

def bambu_login(email: str, password: str) -> dict[str, Any]:
    """Login to Bambu Cloud. Returns token or indicates verification code is needed."""
    with httpx.Client(timeout=15.0) as c:
        r = c.post(f"{BAMBU_API_BASE}/v1/user-service/user/login", json={"account": email, "password": password})
        # Bambu may return 400/401 with code indicating verification needed.
        data = {}
        try:
            data = r.json() or {}
        except Exception:
            data = {}
        if r.status_code == 200:
            token = data.get("accessToken") or data.get("access_token") or data.get("token")
            if token:
                return {"ok": True, "access_token": token, "refresh_token": data.get("refreshToken") or data.get("refresh_token")}
            # Sometimes 200 but asks for tfa/code.
        # Verification code flow.
        code = data.get("code")
        msg = str(data.get("message") or data.get("error") or "")
        if r.status_code in (400, 401, 403) and ("verify" in msg.lower() or "code" in msg.lower() or code in (400002, 400003)):
            # trigger code send
            try:
                c.post(f"{BAMBU_API_BASE}/v1/user-service/user/sendemail/code", json={"email": email, "type": 1})
            except Exception:
                pass
            return {"ok": False, "needs_verification_code": True, "message": msg or "Verification code required (check email)."}
        if r.status_code >= 400:
            raise ValueError(f"Bambu login failed ({r.status_code}): {msg or data}")
        # Unknown shape but 200
        token = data.get("accessToken") or data.get("access_token") or data.get("token")
        if token:
            return {"ok": True, "access_token": token}
        return {"ok": False, "needs_verification_code": True, "message": msg or "Verification required.", "raw": data}


def bambu_verify_code(email: str, code: str) -> dict[str, Any]:
    """Verify email code and return access token."""
    with httpx.Client(timeout=15.0) as c:
        r = c.post(f"{BAMBU_API_BASE}/v1/user-service/user/login", json={"account": email, "code": code})
        data = r.json() if r.content else {}
        if r.status_code >= 400:
            msg = str((data or {}).get("message") or (data or {}).get("error") or r.text)
            raise ValueError(f"Bambu verification failed ({r.status_code}): {msg}")
        token = (data or {}).get("accessToken") or (data or {}).get("access_token") or (data or {}).get("token")
        if not token:
            raise ValueError(f"Bambu verification did not return an access token: {data}")
        return {"ok": True, "access_token": token, "refresh_token": (data or {}).get("refreshToken") or (data or {}).get("refresh_token")}


def bambu_list_devices(access_token: str) -> list[dict[str, Any]]:
    """List printers bound to the Bambu account."""
    headers = {"Authorization": f"Bearer {access_token}"}
    with httpx.Client(timeout=15.0, headers=headers) as c:
        r = c.get(f"{BAMBU_API_BASE}/v1/iot-service/api/user/bind")
        r.raise_for_status()
        data = r.json() or {}
    devices = data.get("devices") or data.get("result") or data.get("binds") or []
    out = []
    for d in devices:
        if not isinstance(d, dict):
            continue
        out.append({
            "device_id": d.get("dev_id") or d.get("device_id") or d.get("id") or d.get("serial"),
            "name": d.get("name") or d.get("dev_name") or d.get("machine_name") or "Bambu printer",
            "model": d.get("dev_model_name") or d.get("model") or d.get("machine_type"),
            "online": d.get("online"),
            "raw": d,
        })
    return out


def _bambu_cloud_totals(cfg: dict[str, Any]) -> float:
    """Best-effort Bambu Cloud total print seconds.

    Uses the device's reported `total_print_time` from the Bambu bind/device list
    (same source Home Assistant uses for lifetime usage). Falls back to task-sum only
    if the device field is missing.
    """
    # Manual override (only when no real connection details present)
    if cfg.get("total_print_seconds") is not None and not cfg.get("device_id") and not cfg.get("access_token") and not cfg.get("email"):
        return float(cfg["total_print_seconds"])

    token = cfg.get("access_token") or cfg.get("token")
    email = cfg.get("email") or cfg.get("username")
    password = cfg.get("password")

    # If no token but we have email+password, try login (may fail if verification needed).
    if not token and email and password:
        login = bambu_login(email, password)
        if login.get("ok") and login.get("access_token"):
            token = login["access_token"]
        else:
            raise ValueError(login.get("message") or "Bambu Cloud login requires verification; use auth flow to obtain access_token")

    if not token:
        raise ValueError("bambu_cloud config needs access_token (use Bambu auth flow) or manual total_print_seconds")

    device_id = cfg.get("device_id") or cfg.get("serial")
    headers = {"Authorization": f"Bearer {token}"}
    with httpx.Client(timeout=20.0, headers=headers) as c:
        # Primary: device bind list contains cumulative total_print_time (seconds).
        r = c.get(f"{BAMBU_API_BASE}/v1/iot-service/api/user/bind")
        r.raise_for_status()
        data = r.json() or {}
        devices = data.get("devices") or data.get("result") or data.get("binds") or []
        if not device_id:
            if len(devices) == 1:
                device_id = devices[0].get("dev_id") or devices[0].get("device_id") or devices[0].get("id")
            else:
                raise ValueError("bambu_cloud config needs device_id/serial (multiple or zero devices found)")
        dev = next((d for d in devices if str(d.get("dev_id") or d.get("device_id") or d.get("id")) == str(device_id)), None)
        bind_total = None
        if dev is not None:
            for key in ("total_print_time", "print_time", "total_print_seconds"):
                if dev.get(key) is not None:
                    bind_total = float(dev[key])
                    break
        # Some devices report 0 in bind but have real task history; prefer a positive bind value.
        # If bind is present but suspiciously low, fall back to task sum and take the larger.
        if bind_total and bind_total > 0:
            # Still compute task sum fallback only if bind looks plausible; but we can't know.
            # Return bind_total for now; task sum below will be used only when bind missing/zero.
            bind_value = bind_total
        else:
            bind_value = None

        # Fallback: sum task history (paged). NOTE: may be incomplete vs lifetime total.
        total = 0.0
        found = False
        offset = 0
        limit = 100
        while True:
            rr = c.get(f"{BAMBU_API_BASE}/v1/user-service/my/tasks", params={"deviceId": device_id, "limit": limit, "offset": offset})
            if rr.status_code >= 400:
                break
            d2 = rr.json() or {}
            tasks = d2.get("hits") or d2.get("tasks") or []
            if isinstance(d2, list):
                tasks = d2
            if not tasks:
                break
            for task in tasks:
                if not isinstance(task, dict):
                    continue
                secs = task.get("costTime")
                if secs is None:
                    secs = task.get("cost_time")
                if secs is None:
                    secs = task.get("timeCost")
                if secs is not None:
                    total += float(secs)
                    found = True
            offset += len(tasks)
            total_count = d2.get("total")
            if total_count is not None and offset >= int(total_count):
                break
            if len(tasks) < limit:
                break
            if offset > 5000:  # safety cap
                break
        if found and bind_value:
            return max(total, bind_value)
        if found:
            return total
        if bind_value:
            return bind_value

    raise ValueError("Could not determine total print time from Bambu Cloud. You can set total_print_seconds manually in connection_config_json as a fallback.")


def _bambu_lan_report(cfg: dict[str, Any], timeout: float = 8.0) -> dict[str, Any]:
    """Connect to a Bambu printer over local MQTT and return one report payload."""
    try:
        import paho.mqtt.client as mqtt
    except Exception as exc:
        raise RuntimeError("paho-mqtt is required for bambu_lan connections") from exc

    host = cfg.get("host") or cfg.get("ip") or cfg.get("connection_url")
    access_code = cfg.get("access_code") or cfg.get("password")
    serial = cfg.get("serial") or cfg.get("device_id")
    if not host:
        raise ValueError("bambu_lan config needs host/ip")
    if not access_code:
        raise ValueError("bambu_lan config needs access_code")
    if not serial:
        raise ValueError("bambu_lan config needs serial (device serial number)")

    # Normalize host (allow user to paste URL-ish value)
    host = str(host).replace("https://", "").replace("http://", "").split("/")[0].split(":")[0].strip()

    messages: list[dict[str, Any]] = []
    connected = {"ok": False, "err": None}

    def on_connect(client, userdata, flags, rc, properties=None):
        if rc == 0:
            connected["ok"] = True
            client.subscribe(f"device/{serial}/report")
            # Request a full push
            payload = {"pushing": {"sequence_id": "0", "command": "pushall"}}
            client.publish(f"device/{serial}/request", json.dumps(payload))
        else:
            connected["err"] = rc

    def on_message(client, userdata, msg):
        try:
            data = json.loads(msg.payload.decode("utf-8", errors="ignore"))
            if isinstance(data, dict):
                messages.append(data)
        except Exception:
            pass

    # paho-mqtt v2/v1 compat
    try:
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"forge-{int(time.time())}")
    except Exception:
        client = mqtt.Client(client_id=f"forge-{int(time.time())}")
    client.username_pw_set("bblp", access_code)
    try:
        client.tls_set(cert_reqs=ssl.CERT_NONE)
        client.tls_insecure_set(True)
    except Exception:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        client.tls_set_context(ctx)
    client.on_connect = on_connect
    client.on_message = on_message

    client.connect(host, 8883, keepalive=30)
    client.loop_start()
    deadline = time.time() + timeout
    try:
        while time.time() < deadline:
            if connected["err"] is not None:
                raise ValueError(f"Bambu LAN MQTT connect failed (rc={connected['err']}); check IP/access code/serial")
            # Wait until we have a report with print/mc_print info
            for m in messages:
                if "print" in m or "mc_print" in m:
                    return m
            time.sleep(0.2)
        # Return last message if any
        if messages:
            return messages[-1]
        if not connected["ok"]:
            raise ValueError("Bambu LAN MQTT did not connect (timeout); check IP/access code/serial and LAN mode")
        raise ValueError("Connected to Bambu LAN MQTT but no report received (timeout)")
    finally:
        try:
            client.loop_stop()
            client.disconnect()
        except Exception:
            pass


def _bambu_lan_totals(cfg: dict[str, Any]) -> float:
    """Best-effort total print seconds from Bambu LAN MQTT report."""
    # Manual override
    if cfg.get("total_print_seconds") is not None and not cfg.get("host") and not cfg.get("ip"):
        return float(cfg["total_print_seconds"])
    report = _bambu_lan_report(cfg)

    # Primary (confirmed from live printer payloads): print.printer.print_time is cumulative
    # printer usage time in HOURS (e.g. 7293 = ~7293h). This is the field to use for lifetime.
    print_block = (report.get("print") or {}) if isinstance(report, dict) else {}
    printer_block = (print_block.get("printer") or {}) if isinstance(print_block, dict) else {}
    if isinstance(printer_block, dict) and printer_block.get("print_time") is not None:
        hours = float(printer_block["print_time"])
        if hours >= 0:
            return hours * 3600.0

    # Fallback: scan for other known cumulative keys.
    candidates: list[tuple[str, Any]] = []
    def walk(obj: Any, prefix: str = ""):
        if isinstance(obj, dict):
            for k, v in obj.items():
                walk(v, f"{prefix}.{k}" if prefix else k)
        elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
            candidates.append((prefix, obj))
    walk(report)
    preferred_keys = ("mc_total_print_time", "total_print_time", "print_time_total", "lifetime_print_time")
    for key in preferred_keys:
        for path, val in candidates:
            if path.split(".")[-1] == key:
                v = float(val)
                if v < 100000:
                    return v * 3600.0 if v < 20000 else v
                return v
    raise ValueError(
        "Connected to Bambu LAN, but could not find a cumulative total print-time field in the MQTT report. "
        "Expected print.printer.print_time (hours). You can set total_print_seconds manually as a fallback."
    )


def sync_printer(db: Session, p: Printer) -> dict[str, Any]:
    if not p.connection_type:
        return {"id": p.id, "name": p.name, "ok": False, "error": "no connection_type configured"}
    try:
        if p.connection_type == "moonraker":
            if not p.connection_url:
                raise ValueError("connection_url is required for moonraker (e.g. http://192.168.1.x:7125)")
            seconds = _moonraker_totals(p.connection_url)
        elif p.connection_type == "bambu_cloud":
            seconds = _bambu_cloud_totals(p.connection_config_json or {})
        elif p.connection_type == "bambu_lan":
            cfg = dict(p.connection_config_json or {})
            # Allow host to be stored in connection_url for convenience.
            if p.connection_url and not cfg.get("host") and not cfg.get("ip"):
                cfg["host"] = p.connection_url
            seconds = _bambu_lan_totals(cfg)
        else:
            raise ValueError(f"unsupported connection_type: {p.connection_type}")
        p.total_print_seconds = float(seconds)
        p.telemetry_last_synced_at = utcnow()
        p.telemetry_last_error = None
        return {
            "id": p.id, "name": p.name, "ok": True,
            "total_print_seconds": p.total_print_seconds,
            "total_print_hours": round(p.total_print_seconds / 3600.0, 2),
            "last_synced_at": p.telemetry_last_synced_at,
        }
    except Exception as exc:
        p.telemetry_last_error = str(exc)
        p.telemetry_last_synced_at = utcnow()
        return {"id": p.id, "name": p.name, "ok": False, "error": str(exc)}


def sync_all_printers(db: Session) -> dict[str, Any]:
    rows = db.scalars(select(Printer).where(Printer.is_active.is_(True), Printer.connection_type.is_not(None))).all()
    results = [sync_printer(db, p) for p in rows]
    return {"ok": all(r["ok"] for r in results) if results else True, "count": len(results), "results": results}


# ----------------------------------------------------------------------------- live status

def _moonraker_status(base_url: str) -> dict[str, Any]:
    base = base_url.rstrip("/")
    with httpx.Client(timeout=8.0, follow_redirects=True) as c:
        r = c.get(f"{base}/printer/objects/query", params={
            "print_stats": "state,filename,total_duration,print_duration,filament_used,message",
            "display_status": "progress,message",
            "virtual_sdcard": "progress,file_position,is_active",
            "heater_bed": "temperature,target",
            "extruder": "temperature,target",
            "toolhead": "position",
        })
        r.raise_for_status()
        data = ((r.json() or {}).get("result") or {}).get("status") or {}
        # camera/webcam (best effort)
        cams = []
        try:
            rc = c.get(f"{base}/server/webcams/list")
            if rc.status_code == 200:
                for cam in (((rc.json() or {}).get("result") or {}).get("webcams") or []):
                    if not isinstance(cam, dict):
                        continue
                    stream = cam.get("stream_url") or cam.get("urlStream") or cam.get("snapshot_url") or ""
                    snap = cam.get("snapshot_url") or cam.get("urlSnapshot") or ""
                    if isinstance(stream, str) and stream.startswith("/"):
                        stream = base + stream
                    if isinstance(snap, str) and snap.startswith("/"):
                        snap = base + snap
                    cams.append({"name": cam.get("name") or "Camera", "stream_url": stream, "snapshot_url": snap, "service": cam.get("service")})
        except Exception:
            pass

    ps = data.get("print_stats") or {}
    ds = data.get("display_status") or {}
    vsd = data.get("virtual_sdcard") or {}
    progress = ds.get("progress")
    if progress is None:
        progress = vsd.get("progress")
    try:
        progress = float(progress) if progress is not None else None
    except Exception:
        progress = None
    state = str(ps.get("state") or "unknown")
    filename = ps.get("filename") or None
    total_duration = float(ps.get("total_duration") or 0)
    print_duration = float(ps.get("print_duration") or 0)
    # ETA: from progress
    remaining = None
    if progress and progress > 0.01 and print_duration > 0:
        remaining = max(0.0, (print_duration / progress) - print_duration)
    elif progress and progress > 0.01 and total_duration > 0:
        remaining = max(0.0, (total_duration / progress) - total_duration)

    return {
        "state": state,
        "is_printing": state in {"printing", "paused"},
        "job_name": filename,
        "progress": progress,
        "elapsed_seconds": print_duration or total_duration or None,
        "remaining_seconds": remaining,
        "message": ps.get("message") or ds.get("message"),
        "bed_temp": (data.get("heater_bed") or {}).get("temperature"),
        "bed_target": (data.get("heater_bed") or {}).get("target"),
        "nozzle_temp": (data.get("extruder") or {}).get("temperature"),
        "nozzle_target": (data.get("extruder") or {}).get("target"),
        "ams_slots": [],
        "cameras": cams,
        "raw_state": state,
    }


def _bambu_status_from_report(report: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    p = (report.get("print") or {}) if isinstance(report, dict) else {}
    gcode_state = str(p.get("gcode_state") or p.get("print_type") or "UNKNOWN").upper()
    # states like RUNNING/PAUSE/FINISH/FAILED/IDLE
    state_map = {"RUNNING": "printing", "PAUSE": "paused", "FINISH": "idle", "FAILED": "error", "IDLE": "idle"}
    state = state_map.get(gcode_state, gcode_state.lower())
    progress = p.get("mc_percent")
    try:
        progress = (float(progress) / 100.0) if progress is not None else None
    except Exception:
        progress = None
    remaining = p.get("mc_remaining_time")
    try:
        remaining = float(remaining) * 60.0 if remaining is not None else None  # minutes -> seconds
    except Exception:
        remaining = None

    # AMS slots
    ams_slots = []
    ams = p.get("ams") or {}
    units = ams.get("ams") or []
    if isinstance(units, list):
        for unit in units:
            if not isinstance(unit, dict):
                continue
            unit_id = unit.get("id")
            trays = unit.get("tray") or []
            if isinstance(trays, list):
                for tray in trays:
                    if not isinstance(tray, dict):
                        continue
                    tray_id = tray.get("id")
                    # Bambu reports colour as RRGGBBAA or RRGGBB
                    col = tray.get("tray_color") or tray.get("cols")
                    if isinstance(col, list) and col:
                        col = col[0]
                    colour = None
                    if isinstance(col, str) and col:
                        c = col.strip().lstrip('#')
                        if len(c) >= 6:
                            colour = '#' + c[:6]
                    ams_slots.append({
                        "ams": unit_id,
                        "slot": tray_id,
                        "name": tray.get("tray_sub_brands") or tray.get("tray_type") or tray.get("name") or "Slot",
                        "material": tray.get("tray_type") or tray.get("tray_sub_brands"),
                        "colour": colour,
                        "colour_raw": tray.get("tray_color"),
                        "remain": tray.get("remain"),  # percent-ish on some firmwares
                        "active": str(tray.get("id")) == str(p.get("tray_now")) or str(tray.get("tray_id_name")) == str(p.get("tray_now")),
                        "empty": tray.get("tray_type") is None and tray.get("tray_color") is None,
                    })
    # also vt_tray (external spool)
    vt = p.get("vt_tray")
    if isinstance(vt, dict) and (vt.get("tray_type") or vt.get("tray_color")):
        col = vt.get("tray_color")
        colour = None
        if isinstance(col, str) and len(col.strip().lstrip('#')) >= 6:
            colour = '#' + col.strip().lstrip('#')[:6]
        ams_slots.append({
            "ams": "ext",
            "slot": 0,
            "name": vt.get("tray_sub_brands") or vt.get("tray_type") or "External",
            "material": vt.get("tray_type"),
            "colour": colour,
            "remain": vt.get("remain"),
            "active": False,
            "empty": False,
        })

    # temps
    bed_temp = p.get("bed_temper")
    bed_target = p.get("bed_target_temper")
    nozzle_temp = p.get("nozzle_temper")
    nozzle_target = p.get("nozzle_target_temper")

    # camera: Bambu LAN camera is RTSP; only expose if user configured a URL.
    cameras = []
    cam_url = cfg.get("camera_url") or cfg.get("rtsp_url")
    if cam_url:
        cameras.append({"name": "Camera", "stream_url": cam_url, "snapshot_url": cfg.get("snapshot_url"), "service": "manual"})

    job_name = p.get("subtask_name") or p.get("gcode_file") or p.get("task_id")
    if isinstance(job_name, str):
        job_name = job_name.replace("%", " ").strip()

    msg = p.get("print_error") or gcode_state
    if isinstance(msg, (int, float)) and msg:
        msg = f"{gcode_state} (code {int(msg)})"
    elif msg is None:
        msg = gcode_state

    return {
        "state": state,
        "is_printing": state in {"printing", "paused"},
        "job_name": job_name,
        "progress": progress,
        "elapsed_seconds": None,
        "remaining_seconds": remaining,
        "message": msg,
        "bed_temp": bed_temp,
        "bed_target": bed_target,
        "nozzle_temp": nozzle_temp,
        "nozzle_target": nozzle_target,
        "ams_slots": ams_slots,
        "cameras": cameras,
        "raw_state": gcode_state,
        "stage": p.get("mc_print_stage") or p.get("stg_cur"),
    }


def get_printer_status(p: Printer) -> dict[str, Any]:
    base = {
        "id": p.id,
        "name": p.name,
        "model": p.model,
        "manufacturer": p.manufacturer,
        "connection_type": p.connection_type,
        "connection_url": p.connection_url,
        "total_print_seconds": p.total_print_seconds,
        "telemetry_last_synced_at": p.telemetry_last_synced_at.isoformat() if p.telemetry_last_synced_at else None,
    }
    if not p.connection_type:
        return {**base, "ok": True, "connected": False, "state": "not_connected", "message": "No connection configured.", "ams_slots": [], "cameras": []}
    try:
        if p.connection_type == "moonraker":
            if not p.connection_url:
                raise ValueError("connection_url is required")
            st = _moonraker_status(p.connection_url)
            return {**base, "ok": True, "connected": True, **st}
        if p.connection_type == "bambu_lan":
            cfg = dict(p.connection_config_json or {})
            if p.connection_url and not cfg.get("host") and not cfg.get("ip"):
                cfg["host"] = p.connection_url
            report = _bambu_lan_report(cfg, timeout=6.0)
            st = _bambu_status_from_report(report, cfg)
            # keep last total if present
            try:
                pblock = (((report.get("print") or {}).get("printer")) or {})
                if pblock.get("print_time") is not None:
                    st["total_print_seconds"] = float(pblock["print_time"]) * 3600.0
            except Exception:
                pass
            return {**base, "ok": True, "connected": True, **st}
        if p.connection_type == "bambu_cloud":
            # No live MQTT via cloud in this codepath; show configured/synced info.
            return {**base, "ok": True, "connected": False, "state": "cloud_only", "message": "Bambu Cloud connected for totals sync. Live status/AMS/camera requires Bambu LAN connection.", "ams_slots": [], "cameras": []}
        return {**base, "ok": False, "connected": False, "state": "unsupported", "error": f"unsupported connection_type: {p.connection_type}", "ams_slots": [], "cameras": []}
    except Exception as exc:
        return {**base, "ok": False, "connected": False, "state": "error", "error": str(exc), "ams_slots": [], "cameras": []}


def get_all_printer_statuses(db: Session) -> dict[str, Any]:
    rows = db.scalars(select(Printer).where(Printer.is_active.is_(True)).order_by(Printer.name)).all()
    items = [get_printer_status(p) for p in rows]
    return {"items": items, "count": len(items)}



# ----------------------------------------------------------------------------- discovery

def _local_ipv4s() -> list[str]:
    import socket

    ips: set[str] = set()
    # UDP connect trick (no packets sent) to learn the primary outbound IP.
    for target in (("8.8.8.8", 80), ("1.1.1.1", 80)):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(target)
            ips.add(s.getsockname()[0])
            s.close()
        except Exception:
            pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except Exception:
        pass
    return [ip for ip in ips if ip and not ip.startswith("127.")]


def _probe_moonraker(base_url: str, timeout: float = 0.6) -> dict[str, Any] | None:
    """Return printer identity if a Moonraker instance responds at base_url."""
    base = base_url.rstrip("/")
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as c:
            # /printer/info gives hostname/state; /server/info gives klippy state.
            r = c.get(f"{base}/printer/info")
            if r.status_code != 200:
                return None
            info = (r.json() or {}).get("result") or {}
            name = info.get("hostname") or "Moonraker printer"
            totals = None
            try:
                tr = c.get(f"{base}/server/history/totals")
                if tr.status_code == 200:
                    totals = ((tr.json() or {}).get("result") or {}).get("job_totals") or {}
            except Exception:
                totals = None
            return {
                "connection_type": "moonraker",
                "connection_url": base,
                "name": str(name),
                "details": {
                    "hostname": info.get("hostname"),
                    "state": info.get("state"),
                    "software_version": info.get("software_version"),
                    "total_print_time": (totals or {}).get("total_print_time"),
                },
            }
    except Exception:
        return None


def discover_moonraker_printers(*, timeout: float = 0.6, max_hosts: int = 256) -> list[dict[str, Any]]:
    """Scan local /24 networks for Moonraker (port 7125) printers."""
    import concurrent.futures

    prefixes: list[str] = []
    for ip in _local_ipv4s():
        parts = ip.split(".")
        if len(parts) == 4:
            prefixes.append(".".join(parts[:3]) + ".")
    # de-dupe prefixes, keep stable order
    seen: set[str] = set()
    prefixes = [p for p in prefixes if not (p in seen or seen.add(p))]
    if not prefixes:
        return []

    urls: list[str] = []
    for prefix in prefixes:
        for i in range(1, 255):
            urls.append(f"http://{prefix}{i}:7125")
            if len(urls) >= max_hosts:
                break
        if len(urls) >= max_hosts:
            break

    found: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=64) as ex:
        for res in ex.map(lambda u: _probe_moonraker(u, timeout=timeout), urls):
            if res:
                found.append(res)
    # stable sort by name/url
    found.sort(key=lambda x: (str(x.get("name") or ""), str(x.get("connection_url") or "")))
    return found


def discover_printers(db: Session) -> dict[str, Any]:
    """Discover printers on the network / known services.

    Currently scans local LAN for Moonraker (Klipper) instances on port 7125.
    Bambu Lab printers: not auto-scanned here (LAN MQTT needs access code + serial;
    cloud needs login). Use the Bambu connect/auth flow.
    """
    moonraker = discover_moonraker_printers()
    # Mark which discovered URLs are already configured.
    existing = {
        (p.connection_type, (p.connection_url or "").rstrip("/"))
        for p in db.scalars(select(Printer)).all()
        if p.connection_type
    }
    for item in moonraker:
        key = (item["connection_type"], (item.get("connection_url") or "").rstrip("/"))
        item["already_configured"] = key in existing
    return {
        "items": moonraker,
        "count": len(moonraker),
        "notes": [
            "Scanned local network for Moonraker (Klipper) on port 7125.",
            "Bambu Lab: use 'Connect Bambu (Cloud)' for cloud auth/device list, or set connection type 'bambu_lan' with IP + access code + serial.",
        ],
    }
