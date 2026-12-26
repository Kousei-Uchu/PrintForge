#!/usr/bin/env python3
"""Serve the XR pose prototype and proxy /api to a running Forge server.

No Forge source changes required.

Usage:
  python experiments/xr_pose/serve_demo.py --forge http://127.0.0.1:8000 --port 8080

Then open:
  http://127.0.0.1:8080/            (desktop)
  http://<your-pc-lan-ip>:8080/     (Quest Browser, same LAN)  *WebXR requires secure context*
For Quest secure-context options:
  - Use adb reverse: adb reverse tcp:8080 tcp:8080  then open http://localhost:8080 on Quest
  - Or run behind an HTTPS reverse proxy / serve with certs (not included)
"""
from __future__ import annotations

import argparse
import http.server
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent


class Handler(http.server.SimpleHTTPRequestHandler):
    forge_base = "http://127.0.0.1:8000"

    def translate_path(self, path):
        # serve files from this folder
        path = path.split("?", 1)[0].split("#", 1)[0]
        if path == "/":
            path = "/index.html"
        # prevent traversal
        rel = path.lstrip("/")
        full = (ROOT / rel).resolve()
        if not str(full).startswith(str(ROOT.resolve())):
            return str(ROOT / "index.html")
        return str(full)

    def do_GET(self):
        if self.path.startswith("/api/"):
            return self._proxy()
        return super().do_GET()

    def do_POST(self):
        if self.path.startswith("/__log"):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            sys.stderr.write("[xr-pose-demo] CLIENT " + body.decode("utf-8", "ignore")[:2000] + "\n")
            self.send_response(204); self.end_headers(); return
        if self.path.startswith("/api/"):
            return self._proxy()
        self.send_error(405)

    def do_PUT(self):
        if self.path.startswith("/api/"):
            return self._proxy()
        self.send_error(405)

    def do_PATCH(self):
        if self.path.startswith("/api/"):
            return self._proxy()
        self.send_error(405)

    def do_DELETE(self):
        if self.path.startswith("/api/"):
            return self._proxy()
        self.send_error(405)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,PUT,PATCH,DELETE,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()

    def _proxy(self):
        target = self.forge_base.rstrip("/") + self.path
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        req = urllib.request.Request(target, data=body, method=self.command)
        # pass through content type
        ct = self.headers.get("Content-Type")
        if ct:
            req.add_header("Content-Type", ct)
        accept = self.headers.get("Accept")
        if accept:
            req.add_header("Accept", accept)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = resp.read()
                self.send_response(resp.status)
                for h in ("Content-Type", "Content-Length"):
                    v = resp.headers.get(h)
                    if v:
                        self.send_header(h, v)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(data)
        except urllib.error.HTTPError as e:
            data = e.read()
            self.send_response(e.code)
            self.send_header("Content-Type", e.headers.get("Content-Type", "application/json"))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)
        except Exception as e:
            msg = ("Proxy error: %s" % e).encode("utf-8")
            self.send_response(502)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(msg)))
            self.end_headers()
            self.wfile.write(msg)

    def log_message(self, fmt, *args):
        sys.stderr.write("[xr-pose-demo] " + (fmt % args) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--forge", default="http://127.0.0.1:8000", help="Running Forge base URL")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8080)
    args = ap.parse_args()

    Handler.forge_base = args.forge
    os.chdir(ROOT)
    server = http.server.ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Serving XR pose demo at http://{args.host}:{args.port}/")
    print(f"Proxying /api/* to {args.forge}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "main__":
    main()

# also allow `python serve_demo.py`
if __name__ == "__main__":
    main()
