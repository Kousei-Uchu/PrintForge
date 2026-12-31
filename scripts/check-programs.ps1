# Show which desktop programs the running Forge can find.
. "$PSScriptRoot\_common.ps1"
(Invoke-Forge GET '/api/apps').apps | Format-Table name, found, version, minimum, required -AutoSize
