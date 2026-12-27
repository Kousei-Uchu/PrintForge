#!/usr/bin/env bash
# Remove the Forge macOS LaunchAgent installed by scripts/install_startup.sh
set -euo pipefail
LABEL="local.forge"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
launchctl bootout "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || true
rm -f "$PLIST"
echo "Removed $LABEL."
