#!/usr/bin/env bash
# Forge setup for macOS/Linux: creates a virtual environment, installs dependencies, creates config and the database.
set -euo pipefail
cd "$(dirname "$0")/.."

# Prefer python3 (Homebrew on Apple Silicon installs it at /opt/homebrew/bin/python3).
PYCMD=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1; then PYCMD="$c"; break; fi
done
if [ -z "$PYCMD" ]; then
  echo "Python 3.12+ not found. On macOS install it with: brew install python"
  exit 1
fi

if [ ! -d .venv ]; then
  "$PYCMD" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
if [ ! -f config/config.yaml ]; then
  cp config/config.example.yaml config/config.yaml
fi
python -c "from app.core.config import load_config; from app.core.database import run_migrations; c=load_config(); run_migrations(c.db_path); print('Database ready:', c.db_path)"
echo
echo "Setup complete. Edit config/config.yaml (scan_roots, allowed_write_roots), then run scripts/start.sh"
