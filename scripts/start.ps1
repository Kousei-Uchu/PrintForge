# Start Forge and open it in the browser. -Dev restarts on code changes. Ctrl+C stops it.
param([switch]$NoBrowser, [switch]$Dev)
. "$PSScriptRoot\_common.ps1"
$s = Get-ForgeServer
$run = @('-m', 'uvicorn', 'app.main:create_app', '--factory', '--host', $s.Name, '--port', $s.Port)
if ($Dev) {
    $env:FORGE_DEV = '1'
    $run += @('--reload', '--reload-dir', 'app', '--reload-include', '*.py', '--reload-include', '*.yaml', '--reload-include', '*.yml')
}
Write-Host "Forge on $($s.Url)"
if (-not $NoBrowser) { Start-Process $s.Url }
& $VenvPython @run
