# Start Forge when you log in to Windows (a scheduled task for you only; no admin rights needed).
. "$PSScriptRoot\_common.ps1"
Assert-Setup
if (-not $Win) { throw 'This is for Windows. On macOS use scripts/install_startup.sh.' }
$run = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Minimized -File `"$PSScriptRoot\start.ps1`" -NoBrowser"
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $run -WorkingDirectory $Root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName 'Forge' -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Host 'Forge will start at your next login. Remove with scripts\uninstall-startup.ps1'
