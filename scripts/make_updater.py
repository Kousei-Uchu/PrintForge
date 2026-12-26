"""Build Update-Forge.ps1: a self-contained PowerShell updater that embeds the newest cumulative patch zip.

    python scripts/make_updater.py <patch.zip> <target-version> [out.ps1] [--base 0.45.0]

The patch zip holds every file changed since the BASE release (default 0.45.0), laid out as forge/<path>. The updater finds the installed version in
app/__init__.py and, if it is BASE or newer but older than the target, backs up the files it will replace and copies the new ones in. Because each patch is
cumulative over BASE, one embedded zip always brings any version from BASE up to the target. Run this after EVERY patch (owner's standing request).
"""
from __future__ import annotations

import base64
import sys
import zipfile
from pathlib import Path

TEMPLATE = r'''<#
.SYNOPSIS
  Forge updater (self-contained). Detects the installed Forge version and brings it up to @@TARGET@@.

.DESCRIPTION
  The patch is embedded in this file (nothing to download). It replaces only the files listed below, after copying the originals to
  <project>\_update_backup\<timestamp>\ so you can roll back by copying them back. Your data folder, config.yaml, .env and database are never touched.
  Works for installs from @@BASE@@ up to (but not including) @@TARGET@@. Older installs: update to @@BASE@@ first (the patch is built against it).

.PARAMETER ProjectPath  The Forge folder (the one that contains the 'app' folder). Found automatically when you run this from inside it.
.PARAMETER DryRun       Show what would change and change nothing.
.PARAMETER Force        Apply even when the installed version is older than @@BASE@@ or the version cannot be read.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\Update-Forge.ps1
  powershell -ExecutionPolicy Bypass -File .\Update-Forge.ps1 -ProjectPath "$HOME\Shared\forge" -DryRun
#>
param([string]$ProjectPath, [switch]$DryRun, [switch]$Force)

$ErrorActionPreference = 'Stop'
$TargetVersion = '@@TARGET@@'
$BaseVersion   = '@@BASE@@'
$FileCount     = @@COUNT@@

# ---------------------------------------------------------------- the embedded patch (zip, base64)
$PatchB64 = @'
@@B64@@
'@

function Say($m, $c = 'Gray') { Write-Host $m -ForegroundColor $c }
function Test-Project($p) { return ($p -and (Test-Path -LiteralPath (Join-Path $p 'app\__init__.py'))) }

# ---------------------------------------------------------------- find the project
if (-not $ProjectPath) {
    $here = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }
    $cands = @($here, (Join-Path $here 'forge'), (Split-Path $here -Parent), (Get-Location).Path, (Join-Path (Get-Location).Path 'forge'))
    $cands += @(Get-ChildItem -LiteralPath (Join-Path $HOME 'Shared') -Directory -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName; (Join-Path $_.FullName 'forge') })
    foreach ($c in $cands) { if (Test-Project $c) { $ProjectPath = $c; break } }
}
if (-not (Test-Project $ProjectPath)) {
    Say 'Could not find the Forge folder (the one that contains app\__init__.py). Run again with -ProjectPath "C:\path\to\forge".' Red
    exit 1
}
$ProjectPath = (Resolve-Path -LiteralPath $ProjectPath).Path

# ---------------------------------------------------------------- installed version
$initFile = Join-Path $ProjectPath 'app\__init__.py'
$m = [regex]::Match((Get-Content -LiteralPath $initFile -Raw), '__version__\s*=\s*["'']([0-9]+\.[0-9]+\.[0-9]+)["'']')
$current = $null
if ($m.Success) { $current = [version]$m.Groups[1].Value }
Say "Forge folder : $ProjectPath"
Say ("Installed    : " + $(if ($current) { $current } else { 'unknown' }))
Say "Target       : $TargetVersion"

if ($current -and $current -ge [version]$TargetVersion) { Say 'Already up to date. Nothing to do.' Green; exit 0 }
if ((-not $current -or $current -lt [version]$BaseVersion) -and -not $Force) {
    Say "This patch is built against Forge $BaseVersion. Update to $BaseVersion first (or use -Force at your own risk, it can leave a mixed install)." Red
    exit 2
}

# ---------------------------------------------------------------- is Forge running?
try {
    $listen = Get-NetTCPConnection -State Listen -LocalPort 8765 -ErrorAction Stop
    if ($listen) { Say 'Forge looks like it is running (port 8765). Stop it first (close its window), then run this again. Continuing is safe but the new code only loads after a restart.' Yellow }
} catch { }

# ---------------------------------------------------------------- unpack the patch to a temp folder
Add-Type -AssemblyName System.IO.Compression.FileSystem
$tmp = Join-Path ([System.IO.Path]::GetTempPath()) ('forge-update-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tmp | Out-Null
try {
    $zipPath = Join-Path $tmp 'patch.zip'
    [System.IO.File]::WriteAllBytes($zipPath, [System.Convert]::FromBase64String(($PatchB64 -replace '\s', '')))
    $extract = Join-Path $tmp 'x'
    [System.IO.Compression.ZipFile]::ExtractToDirectory($zipPath, $extract)
    $srcRoot = Join-Path $extract 'forge'
    if (-not (Test-Path -LiteralPath $srcRoot)) { throw 'The embedded patch is not laid out as forge\...' }
    $files = @(Get-ChildItem -LiteralPath $srcRoot -Recurse -File)
    if ($files.Count -ne $FileCount) { throw "The embedded patch is damaged (expected $FileCount files, found $($files.Count))." }

    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $backup = Join-Path $ProjectPath "_update_backup\$stamp"
    $new = 0; $changed = 0; $same = 0
    foreach ($f in $files) {
        $rel = $f.FullName.Substring($srcRoot.Length).TrimStart('\', '/')
        $dest = Join-Path $ProjectPath $rel
        if (Test-Path -LiteralPath $dest) {
            if ((Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash -eq (Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256).Hash) { $same++; continue }
            $changed++; $tag = 'update'
        } else { $new++; $tag = 'add   ' }
        Say "  $tag  $rel"
        if ($DryRun) { continue }
        if ($tag -eq 'update') {
            $b = Join-Path $backup $rel
            New-Item -ItemType Directory -Path (Split-Path $b -Parent) -Force | Out-Null
            Copy-Item -LiteralPath $dest -Destination $b -Force
        }
        New-Item -ItemType Directory -Path (Split-Path $dest -Parent) -Force | Out-Null
        Copy-Item -LiteralPath $f.FullName -Destination $dest -Force
    }
    Say "$changed file(s) updated, $new added, $same already current."
    if ($DryRun) { Say 'Dry run: nothing was changed.' Yellow; exit 0 }

    # ------------------------------------------------------------ verify
    $m2 = [regex]::Match((Get-Content -LiteralPath $initFile -Raw), '__version__\s*=\s*["'']([0-9]+\.[0-9]+\.[0-9]+)["'']')
    if (-not $m2.Success -or $m2.Groups[1].Value -ne $TargetVersion) { throw "After copying, the version reads '$($m2.Groups[1].Value)', expected $TargetVersion." }
    if ($changed -gt 0) { Say "Originals saved in: $backup" }
    Say "Forge is now at $TargetVersion. Start it again (scripts\start.bat) and hard-refresh the page (Ctrl+F5)." Green
    "$stamp  $($current) -> $TargetVersion  ($changed updated, $new added)" | Add-Content -LiteralPath (Join-Path $ProjectPath 'update-history.log')
}
catch {
    Say ("Update failed: " + $_.Exception.Message) Red
    if ($backup -and (Test-Path -LiteralPath $backup)) { Say "Files already replaced were backed up in $backup; copy them back over the project to undo." Yellow }
    exit 3
}
finally {
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
}
'''


def main() -> int:
    a = [x for x in sys.argv[1:] if not x.startswith("--")]
    base = "0.45.0"
    if "--base" in sys.argv:
        base = sys.argv[sys.argv.index("--base") + 1]
        a = [x for x in a if x != base]
    if len(a) < 2:
        print(__doc__)
        return 1
    patch, target = Path(a[0]), a[1]
    out = Path(a[2]) if len(a) > 2 else Path(f"Update-Forge-to-{target}.ps1")
    with zipfile.ZipFile(patch) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
        assert all(n.startswith("forge/") for n in names), "patch entries must be laid out as forge/<path>"
        assert any(n == "forge/app/__init__.py" for n in names), "the patch must carry app/__init__.py with the new version"
        assert f'"{target}"' in z.read("forge/app/__init__.py").decode(), "app/__init__.py does not say the target version"
    b64 = base64.b64encode(patch.read_bytes()).decode()
    body = "\n".join(b64[i:i + 120] for i in range(0, len(b64), 120))
    text = TEMPLATE.replace("@@TARGET@@", target).replace("@@BASE@@", base).replace("@@COUNT@@", str(len(names))).replace("@@B64@@", body)
    out.write_text(text.replace("\r\n", "\n").replace("\n", "\r\n"), encoding="utf-8-sig")      # CRLF + BOM: Windows PowerShell 5.1 reads it correctly
    print(f"wrote {out} ({out.stat().st_size // 1024} KB, {len(names)} files, {base} -> {target})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
