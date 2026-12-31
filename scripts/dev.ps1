# Start Forge so it restarts when the code changes.
param([switch]$NoBrowser)
& "$PSScriptRoot\start.ps1" -Dev -NoBrowser:$NoBrowser
