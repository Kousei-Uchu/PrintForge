# Stop Forge starting at login.
Unregister-ScheduledTask -TaskName 'Forge' -Confirm:$false
Write-Host 'Removed.'
