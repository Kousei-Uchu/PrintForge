#!/usr/bin/env bash
# Start Forge automatically when you log in on macOS (a per-user LaunchAgent).
# Remove with scripts/uninstall_startup.sh
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
LABEL="local.forge"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
mkdir -p "$HOME/Library/LaunchAgents" "$ROOT/data/logs"
cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>$ROOT/scripts/start.sh</string>
  </array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$ROOT/data/logs/startup.log</string>
  <key>StandardErrorPath</key><string>$ROOT/data/logs/startup.log</string>
</dict>
</plist>
PLIST
# Reload if already loaded.
launchctl bootout "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Forge will start at login (LaunchAgent $LABEL)."
echo "To start it now: launchctl kickstart -k gui/$(id -u)/$LABEL"
