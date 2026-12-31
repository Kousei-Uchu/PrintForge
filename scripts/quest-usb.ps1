# Connect a Quest on its USB cable to the running Forge. Run again after Forge restarts.
. "$PSScriptRoot\_common.ps1"
$r = Invoke-Forge POST '/api/cast/connect'
Write-Host "Connected. In the Quest browser open $($r.url)"
