#!/usr/bin/env bash
# Zips Forge's source code (no config, db, logs, venv) to ~/Shared/forge-share/.
set -euo pipefail
cd "$(dirname "$0")/.."
DEST="${1:-$HOME/Shared/forge-share}"
mkdir -p "$DEST"
STAMP=$(date +%Y%m%d-%H%M%S)
OUT="$DEST/forge-share-$STAMP.zip"
# Exclude local/runtime/sensitive content.
zip -r "$OUT" . \
  -x '*/.venv/*' '.venv/*' '*/__pycache__/*' '*.pyc' \
  -x 'data/*' 'config/config.yaml' '.env' '.env.*' \
  -x '*/.git/*' '.git/*' '*/_update_backup/*' \
  -x '*.DS_Store' >/dev/null
echo "Wrote $OUT"
