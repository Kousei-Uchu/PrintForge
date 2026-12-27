#!/usr/bin/env bash
# Trigger a scan on a running Forge instance. Usage: scripts/reindex.sh [full]
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck disable=SC1091
source .venv/bin/activate
FULL="false"
if [ "${1:-}" = "full" ]; then FULL="true"; fi
FORGE_FULL="$FULL" python - <<'PY'
import os, httpx
from app.core.config import load_config
c = load_config()
full = os.environ.get('FORGE_FULL') == 'true'
r = httpx.post(f'http://{c.server.host}:{c.server.port}/api/assets/scan', json={'full_verify': full})
print(r.status_code, r.text)
PY
