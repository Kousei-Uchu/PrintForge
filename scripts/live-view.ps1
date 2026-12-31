# Start or stop the live video of your slicer in the headset (needs OBS and MediaMTX).
param([ValidateSet('start', 'stop', 'status')][string]$Action = 'start')
. "$PSScriptRoot\_common.ps1"
$method = if ($Action -eq 'status') { 'GET' } else { 'POST' }
Invoke-Forge $method "/api/cast/live/$Action"
