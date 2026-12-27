#!/usr/bin/env bash
# Start Forge in dev mode on macOS/Linux (auto-reload on changes).
set -euo pipefail
cd "$(dirname "$0")/.."
if [ ! -f .venv/bin/activate ]; then
  echo "Run scripts/setup.sh first"
  exit 1
fi
# shellcheck disable=SC1091
source .venv/bin/activate
FORGE_HOST=$(python -c "from app.core.config import load_config; print(load_config().server.host)")
FORGE_PORT=$(python -c "from app.core.config import load_config; print(load_config().server.port)")
export FORGE_DEV=1
echo "Forge (dev) on http://${FORGE_HOST}:${FORGE_PORT}"
echo "Python changes restart the server; frontend changes reload the page automatically."
if command -v open >/dev/null 2>&1; then
  open "http://${FORGE_HOST}:${FORGE_PORT}" >/dev/null 2>&1 &
elif command -v xdg-open >/dev/null 2>&1; then
  xdg-open "http://${FORGE_HOST}:${FORGE_PORT}" >/dev/null 2>&1 &
fi
exec uvicorn app.main:create_app --factory --host "$FORGE_HOST" --port "$FORGE_PORT" --reload --reload-dir app --reload-include '*.py' --reload-include '*.yaml' --reload-include '*.yml'
