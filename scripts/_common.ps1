# Shared by the other scripts. Not meant to be run by itself.
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Win = $env:OS -eq 'Windows_NT'
$VenvPython = Join-Path $Root $(if ($Win) { '.venv\Scripts\python.exe' } else { '.venv/bin/python' })

# Run a program and stop if it fails (PowerShell does not do that by itself).
function Invoke-Checked([string]$Program) {
    & $Program @args
    if ($LASTEXITCODE -ne 0) { throw "$Program failed with code $LASTEXITCODE" }
}
function Assert-Setup { if (-not (Test-Path $VenvPython)) { throw 'Forge is not set up yet. Run scripts\setup.ps1 first.' } }
function Get-ForgeServer {
    Assert-Setup
    $line = & $VenvPython -c "from app.core.config import load_config; c=load_config(); print(c.server.host, c.server.port)"
    if ($LASTEXITCODE -ne 0) { throw 'Could not read config\config.yaml' }
    $name, $port = "$line".Trim().Split(' ')
    [pscustomobject]@{ Name = $name; Port = [int]$port; Url = "http://${name}:$port" }
}
# Talk to a running Forge. A refusal is shown with Forge's own words.
function Invoke-Forge([string]$Method, [string]$Path, $Body) {
    $p = @{ Method = $Method; Uri = (Get-ForgeServer).Url + $Path; TimeoutSec = 180 }
    if ($null -ne $Body) { $p.Body = $Body | ConvertTo-Json -Compress; $p.ContentType = 'application/json' }
    try { Invoke-RestMethod @p }
    catch {
        if ($_.ErrorDetails.Message) { throw "Forge said: $($_.ErrorDetails.Message)" }
        throw "Could not reach Forge. Is it running (scripts\start.ps1)? $($_.Exception.Message)"
    }
}
