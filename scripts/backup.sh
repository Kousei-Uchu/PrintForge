#!/usr/bin/env bash
# Consistent online backup of the SQLite database (safe while Forge is running, WAL-aware).
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck disable=SC1091
source .venv/bin/activate
python - <<'PY'
import sqlite3, datetime
from app.core.config import load_config
c = load_config()
d = c.data_dir / 'exports'
d.mkdir(parents=True, exist_ok=True)
out = d / ('forge-backup-' + datetime.datetime.now().strftime('%Y%m%d-%H%M%S') + '.db')
s = sqlite3.connect(c.db_path)
t = sqlite3.connect(out)
s.backup(t)
t.close()
s.close()
print('Backup written:', out)
PY
