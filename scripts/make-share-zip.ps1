<#
.SYNOPSIS
  Zips Forge's non-sensitive source code into $HOME\Shared\forge-share so it can be shared or attached.
.DESCRIPTION
  Takes only source files from app, alembic, config, scripts and tests plus the top-level project files (README, pyproject, requirements and so on).
  Never takes: config\config.yaml or any other config\config*.yaml except config.example.yaml, .env, the data folder (database, logs, thumbnails,
  renders), .venv, .git, .patch-backup, caches and build output, or any file that is not a plain source/text type.
  As a second guard each file is searched for things that look like a token, key or password; a file that matches is left out and listed.
  Output: <OutDir>\forge-source-<version>-<date-time>.zip with everything under a top folder named forge.
.PARAMETER Project  The Forge folder. Default: the folder above this script.
.PARAMETER OutDir   Where the zip goes. Default: $HOME\Shared\forge-share
.PARAMETER MaxKB    Files bigger than this are left out and listed. Default 1024.
#>
[CmdletBinding()]
param(
  [string]$Project,
  [string]$OutDir = (Join-Path (Join-Path $HOME 'Shared') 'forge-share'),
  [int]$MaxKB = 1024
)
$ErrorActionPreference = 'Stop'
if (-not $Project) { $Project = Split-Path -Parent $PSScriptRoot }
if (-not (Test-Path -LiteralPath (Join-Path $Project 'app\__init__.py'))) {
  throw "No Forge project at '$Project' (app\__init__.py not found). Pass -Project."
}
$root = (Resolve-Path -LiteralPath $Project).Path.TrimEnd('\')

$version = 'unknown'
$m = Select-String -LiteralPath (Join-Path $root 'app\__init__.py') -Pattern '__version__\s*=\s*"([^"]+)"' | Select-Object -First 1
if ($m) { $version = $m.Matches[0].Groups[1].Value }

$topDirs   = @('app', 'alembic', 'config', 'scripts', 'tests')
$skipDirs  = @('.venv', 'venv', 'env', '.git', '.patch-backup', '__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache', 'node_modules',
               'data', 'dist', 'build', '.idea', '.vscode', 'forge-share')
$srcExt    = @('.py', '.js', '.css', '.html', '.json', '.yaml', '.yml', '.md', '.txt', '.toml', '.ini', '.cfg', '.bat', '.ps1', '.sh', '.mako', '.sql')
$rootOk    = @('.md', '.toml', '.ini', '.txt', '.cfg')
$rootNames = @('.gitignore', '.env.example')
$badNames  = '(?i)(secret|credential|password|private[_-]?key|\.pem$|\.key$|\.pfx$|\.p12$)'
$patterns  = @(
  'shp(at|ss|ca|pa)_[0-9a-fA-F]{16,}',
  '-----BEGIN [A-Z ]*PRIVATE KEY-----',
  'AKIA[0-9A-Z]{16}',
  'gh[pousr]_[A-Za-z0-9]{30,}',
  'xox[abprs]-[A-Za-z0-9-]{10,}',
  'sk-[A-Za-z0-9]{32,}',
  '(?i)(access_token|api[_-]?key|client_secret|secret|password)["'']?\s*[:=]\s*["'']?[A-Za-z0-9_\-/+=]{24,}'
)

$files = New-Object System.Collections.Generic.List[string]
$left  = New-Object System.Collections.Generic.List[string]

function Add-Dir([string]$dir) {
  foreach ($item in Get-ChildItem -LiteralPath $dir -Force) {
    if ($item.PSIsContainer) {
      if ($skipDirs -contains $item.Name -or $item.Name -like '*.egg-info') { continue }
      Add-Dir $item.FullName
      continue
    }
    $rel = $item.FullName.Substring($root.Length).TrimStart('\')
    $ext = $item.Extension.ToLower()
    if ($item.Name -match '^config(\..+)?\.yaml$' -and $item.Name -ne 'config.example.yaml') { $left.Add("$rel (your real config)"); continue }
    if ($item.Name -eq '.env' -or ($item.Name -like '.env.*' -and $item.Name -ne '.env.example')) { $left.Add("$rel (environment file)"); continue }
    if ($item.Name -match $badNames) { $left.Add("$rel (name looks sensitive)"); continue }
    if ($srcExt -notcontains $ext -and $item.Name -ne '.gitkeep') { continue }
    if ($item.Length -gt ($MaxKB * 1KB)) { $left.Add("$rel (bigger than $MaxKB KB)"); continue }
    $files.Add($item.FullName)
  }
}

foreach ($item in Get-ChildItem -LiteralPath $root -Force -File) {
  if ($rootNames -contains $item.Name -or $rootOk -contains $item.Extension.ToLower()) { $files.Add($item.FullName) }
}
foreach ($d in $topDirs) {
  $p = Join-Path $root $d
  if (Test-Path -LiteralPath $p -PathType Container) { Add-Dir $p }
}

$keep = New-Object System.Collections.Generic.List[string]
foreach ($f in $files) {
  $rel = $f.Substring($root.Length).TrimStart('\')
  $text = [System.IO.File]::ReadAllText($f)
  $hit = $false
  foreach ($pat in $patterns) { if ([regex]::IsMatch($text, $pat)) { $hit = $true; break } }
  if ($hit) { $left.Add("$rel (looks like it contains a token, key or password)") } else { $keep.Add($f) }
}

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$zipPath = Join-Path $OutDir "forge-source-$version-$stamp.zip"
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [System.IO.Compression.ZipFile]::Open($zipPath, [System.IO.Compression.ZipArchiveMode]::Create)
try {
  foreach ($f in $keep) {
    $entry = 'forge/' + ($f.Substring($root.Length).TrimStart('\') -replace '\\', '/')
    [void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $f, $entry, [System.IO.Compression.CompressionLevel]::Optimal)
  }
}
finally { $zip.Dispose() }

$size = [math]::Round((Get-Item -LiteralPath $zipPath).Length / 1MB, 2)
Write-Host "Zipped $($keep.Count) source files ($size MB):"
Write-Host "  $zipPath"
if ($left.Count -gt 0) {
  Write-Host "Left out on purpose ($($left.Count)):"
  foreach ($l in $left) { Write-Host "  $l" }
}
