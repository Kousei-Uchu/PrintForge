"""Forge as an MCP server over stdio: a thin relay from an MCP client to the RUNNING Forge (POST /mcp). Standard library only.

Start Forge as usual (Windows: scripts\\start.bat, macOS: scripts/start.sh), then point the MCP client at this script:

    Windows:
    {"mcpServers": {"forge": {"command": "python", "args": ["C:\\\\path\\\\to\\\\forge\\\\scripts\\\\forge_mcp.py"]}}}

    macOS:
    {"mcpServers": {"forge": {"command": "python3", "args": ["/path/to/forge/scripts/forge_mcp.py"]}}}

Options: --url http://127.0.0.1:8765   --categories filesystem,production   (fewer tools suit small models; categories: see GET /api/agent/tools)
The URL can also come from FORGE_URL. Nothing is printed to stdout except protocol messages; problems go to stderr.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=os.environ.get("FORGE_URL", "http://127.0.0.1:8765"))
    ap.add_argument("--categories", default="")
    ap.add_argument("--timeout", type=float, default=600.0, help="seconds to wait for one tool call (slicing can be slow)")
    a = ap.parse_args()
    endpoint = a.url.rstrip("/") + "/mcp" + (f"?categories={a.categories}" if a.categories else "")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        rid = None
        try:
            msg = json.loads(line)
            rid = msg.get("id") if isinstance(msg, dict) else None
            req = urllib.request.Request(endpoint, data=line.encode("utf-8"), headers={"Content-Type": "application/json", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=a.timeout) as r:
                body = r.read().decode("utf-8") if r.status == 200 else ""
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            if not body.lstrip().startswith("{"):
                body = json.dumps({"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": f"Forge answered HTTP {exc.code}"}})
        except (OSError, ValueError) as exc:
            print(f"forge_mcp: {exc}", file=sys.stderr)
            body = json.dumps({"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": f"cannot reach Forge at {a.url}: is it running? ({exc})"}}) if rid is not None else ""
        if body.strip():
            sys.stdout.write(body.replace("\n", " ") + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
