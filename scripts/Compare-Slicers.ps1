<#
.SYNOPSIS
  Slice ONE 3MF with Bambu Studio and with OrcaSlicer (each on the untouched original file) and bundle what is needed to compare them.

.DESCRIPTION
  Nothing is sent anywhere: it writes a folder and a zip next to the model. For each slicer it records: exit code, time taken, the slicer's console output, the
  G-code header/footer, and from the G-code body how much filament went into each feature (including the prime/wipe tower) and into purge/flush blocks, plus the
  ratio (tower + purge) / total that Forge's "try Bambu, fall back to Orca" rule will use. The 3MF's settings files are included (no meshes).

.PARAMETER Model      The .3mf to slice (never modified; a copy is used).
.PARAMETER BambuExe   Path to bambu-studio.exe (found automatically in the usual places).
.PARAMETER OrcaExe    Path to orca-slicer.exe (found automatically in the usual places).
.PARAMETER OutDir     Where to write results. Default: a 'slicer-compare' folder next to the model.
.PARAMETER TimeoutMin Give up on a slicer after this many minutes (default 30).
.PARAMETER IncludeGcode  Also put the full G-code files in the zip (large).
.PARAMETER BambuExtraArgs / OrcaExtraArgs  Extra command-line text for that slicer, e.g. '--load-settings "C:\p\process.json"'.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\Compare-Slicers.ps1 -Model "C:\models\Australian Shepherd - U1.3mf"
#>
param(
    [Parameter(Mandatory = $true)][string]$Model,
    [string]$BambuExe, [string]$OrcaExe, [string]$OutDir,
    [int]$TimeoutMin = 30, [switch]$IncludeGcode,
    [string]$BambuExtraArgs = '', [string]$OrcaExtraArgs = ''
)
$ErrorActionPreference = 'Stop'
function Say($m, $c = 'Gray') { Write-Host $m -ForegroundColor $c }

if (-not (Test-Path -LiteralPath $Model)) { Say "Model not found: $Model" Red; exit 1 }
$Model = (Resolve-Path -LiteralPath $Model).Path
function Find-Exe($given, $names, $candidates) {
    if ($given) { if (Test-Path -LiteralPath $given) { return (Resolve-Path -LiteralPath $given).Path } else { return $null } }
    foreach ($c in $candidates) { $p = [Environment]::ExpandEnvironmentVariables($c); if (Test-Path -LiteralPath $p) { return $p } }
    foreach ($n in $names) { $g = Get-Command $n -ErrorAction SilentlyContinue; if ($g) { return $g.Source } }
    return $null
}
$BambuExe = Find-Exe $BambuExe @('bambu-studio', 'BambuStudio') @('C:\Program Files\Bambu Studio\bambu-studio.exe', '%LOCALAPPDATA%\Programs\Bambu Studio\bambu-studio.exe')
$OrcaExe  = Find-Exe $OrcaExe  @('orca-slicer', 'OrcaSlicer')   @('C:\Program Files\OrcaSlicer\orca-slicer.exe', 'C:\Program Files\OrcaSlicer\OrcaSlicer.exe', '%LOCALAPPDATA%\Programs\OrcaSlicer\orca-slicer.exe')
Say ("Bambu Studio : " + $(if ($BambuExe) { $BambuExe } else { 'NOT FOUND (skipped)' }))
Say ("OrcaSlicer   : " + $(if ($OrcaExe) { $OrcaExe } else { 'NOT FOUND (skipped)' }))
if (-not $BambuExe -and -not $OrcaExe) { Say 'Neither slicer was found. Pass -BambuExe / -OrcaExe.' Red; exit 1 }

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
if (-not $OutDir) { $OutDir = Join-Path (Split-Path $Model -Parent) 'slicer-compare' }
$run = Join-Path $OutDir ("run-" + $stamp)
New-Item -ItemType Directory -Path $run -Force | Out-Null

# ---------------------------------------------------------------- G-code analysis (streaming; handles very large files)
function Analyse-Gcode($path) {
    $feat = 'start'; $inFlush = $false; $inTowerBlock = $false
    $retracted = 0.0; $byFeature = @{}; $flushTotal = 0.0; $flushOutsideTower = 0.0; $towerBlock = 0.0; $total = 0.0; $toolChanges = 0
    $head = New-Object System.Collections.Generic.List[string]; $tail = New-Object System.Collections.Generic.Queue[string]
    $stats = @{}
    $rx = [regex]'\sE(-?[0-9]*\.?[0-9]+)'
    $sr = New-Object System.IO.StreamReader($path)
    try {
        while ($null -ne ($line = $sr.ReadLine())) {
            if ($head.Count -lt 400) { $head.Add($line) }
            $tail.Enqueue($line); if ($tail.Count -gt 300) { [void]$tail.Dequeue() }
            if ($line.Length -gt 0 -and $line[0] -eq ';') {
                if ($line.StartsWith('; FEATURE:')) { $feat = $line.Substring(10).Trim(); continue }
                if ($line.StartsWith(';TYPE:')) { $feat = $line.Substring(6).Trim(); continue }                       # OrcaSlicer's spelling (0.49.0)
                if ($line.StartsWith(';WIPE_TOWER_START') -or $line.StartsWith('; WIPE_TOWER_START')) { $inTowerBlock = $true; continue }
                if ($line.StartsWith(';WIPE_TOWER_END') -or $line.StartsWith('; WIPE_TOWER_END')) { $inTowerBlock = $false; continue }
                if ($line.StartsWith('; FLUSH_START')) { $inFlush = $true; continue }
                if ($line.StartsWith('; FLUSH_END')) { $inFlush = $false; continue }
                if ($line -match '^;\s*(total filament (length|volume|weight)[^:]*|total layer number|estimated printing time[^=]*|filament used[^=:]*|total filament cost[^=:]*|filament_diameter|filament_density|total_toolchanges|flush_volumes?[^=:]*)\s*[:=]\s*(.*)$') {
                    $stats[$Matches[1].Trim()] = $Matches[3].Trim()
                }
                continue
            }
            if ($line.Length -gt 1 -and $line[0] -eq 'T' -and $line -match '^T\d+\b') { $toolChanges++ }
            if ($line.StartsWith('G92') -and $line.Contains(' E')) { $retracted = 0.0; continue }
            if (($line.StartsWith('G1') -or $line.StartsWith('G0')) -and $line.Contains(' E')) {
                $m = $rx.Match($line)
                if ($m.Success) {
                    $e = [double]::Parse($m.Groups[1].Value, [Globalization.CultureInfo]::InvariantCulture)
                    if ($e -lt 0) { $retracted += -$e }
                    else {
                        if ($retracted -gt 0) { $pay = [math]::Min($e, $retracted); $retracted -= $pay; $e -= $pay }   # un-retract moves are not new filament
                    }
                    if ($e -gt 0) {
                        $total += $e
                        if ($byFeature.ContainsKey($feat)) { $byFeature[$feat] += $e } else { $byFeature[$feat] = $e }
                        if ($inTowerBlock -and $feat -notmatch 'tower') { $towerBlock += $e }
                        if ($inFlush) { $flushTotal += $e; if ($feat -notmatch 'tower' -and -not $inTowerBlock) { $flushOutsideTower += $e } }
                    }
                }
            }
        }
    } finally { $sr.Close() }
    $tower = 0.0; foreach ($k in $byFeature.Keys) { if ($k -match 'tower') { $tower += $byFeature[$k] } }
    $tower += $towerBlock
    $ratio = if ($total -gt 0) { ($tower + $flushOutsideTower) / $total } else { 0 }
    $feats = [ordered]@{}; foreach ($k in ($byFeature.Keys | Sort-Object { - $byFeature[$_] })) { $feats[$k] = [math]::Round($byFeature[$k], 2) }
    return [pscustomobject]@{
        total_extruded_mm = [math]::Round($total, 2); tower_mm = [math]::Round($tower, 2); flush_mm_all = [math]::Round($flushTotal, 2)
        flush_mm_outside_tower = [math]::Round($flushOutsideTower, 2); purge_plus_tower_ratio = [math]::Round($ratio, 4); tool_change_lines = $toolChanges
        feature_mm = $feats; header_stats = $stats; head = $head.ToArray(); tail = $tail.ToArray()
    }
}

function Run-Slicer($label, $exe, $extra) {
    $dir = Join-Path $run $label
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
    $inCopy = Join-Path $dir 'input.3mf'
    Copy-Item -LiteralPath $Model -Destination $inCopy
    $arg = '--slice 0 --outputdir "' + $dir + '" --export-3mf "sliced.3mf" ' + $extra + ' "' + $inCopy + '"'
    $arg = $arg -replace '\s+', ' '
    Say "[$label] $exe $arg" Cyan
    $out = Join-Path $dir 'console.out.txt'; $err = Join-Path $dir 'console.err.txt'
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $p = Start-Process -FilePath $exe -ArgumentList $arg -PassThru -NoNewWindow -RedirectStandardOutput $out -RedirectStandardError $err
    $null = $p.Handle
    $finished = $p.WaitForExit($TimeoutMin * 60 * 1000)
    if (-not $finished) { & taskkill /PID $p.Id /T /F | Out-Null; $code = 'timeout' } else { $p.WaitForExit(); $code = $p.ExitCode }
    $sw.Stop()
    $gcodes = @(Get-ChildItem -LiteralPath $dir -Recurse -Filter '*.gcode' -ErrorAction SilentlyContinue)
    $res = [ordered]@{ slicer = $label; exe = $exe; exit_code = $code; seconds = [math]::Round($sw.Elapsed.TotalSeconds, 1); gcode_files = @($gcodes | ForEach-Object { $_.Name }) }
    if ($gcodes.Count -gt 0) {
        $g = $gcodes | Sort-Object Length -Descending | Select-Object -First 1
        Say "[$label] exit=$code, $($res.seconds)s, analysing $($g.Name) ($([math]::Round($g.Length/1MB,1)) MB)..." Gray
        $a = Analyse-Gcode $g.FullName
        $res.analysis = $a | Select-Object * -ExcludeProperty head, tail
        Set-Content -LiteralPath (Join-Path $dir 'gcode-head.txt') -Value $a.head -Encoding UTF8
        Set-Content -LiteralPath (Join-Path $dir 'gcode-tail.txt') -Value $a.tail -Encoding UTF8
        Say ("[$label] purge+tower ratio = {0:P1}  (tower {1} mm, purge outside tower {2} mm, total {3} mm)" -f $a.purge_plus_tower_ratio, $a.tower_mm, $a.flush_mm_outside_tower, $a.total_extruded_mm) Green
        if (-not $IncludeGcode) { $gcodes | Remove-Item -Force }
    } else { Say "[$label] no G-code was produced (exit=$code). See console.err.txt in the zip." Yellow }
    $o3 = Join-Path $dir 'sliced.3mf'
    if (Test-Path -LiteralPath $o3) { Export-ConfigFiles $o3 (Join-Path $dir 'sliced-3mf-settings') }
    Remove-Item -LiteralPath $inCopy -Force -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $o3) { Remove-Item -LiteralPath $o3 -Force }
    return [pscustomobject]$res
}

# settings / metadata files out of a 3MF (never the meshes under 3D/)
function Export-ConfigFiles($zipPath, $dest) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $z = [System.IO.Compression.ZipFile]::OpenRead($zipPath)
    try {
        New-Item -ItemType Directory -Path $dest -Force | Out-Null
        foreach ($e in $z.Entries) {
            if ($e.FullName -match '^Metadata/.*\.(config|json|xml|txt)$' -or $e.FullName -eq '[Content_Types].xml') {
                $t = Join-Path $dest ($e.FullName -replace '[\\/:]', '_')
                [System.IO.Compression.ZipFileExtensions]::ExtractToFile($e, $t, $true)
            }
        }
    } finally { $z.Dispose() }
}

Export-ConfigFiles $Model (Join-Path $run 'original-3mf-settings')
$results = @()
if ($BambuExe) { $results += Run-Slicer 'bambu' $BambuExe $BambuExtraArgs }
if ($OrcaExe)  { $results += Run-Slicer 'orca'  $OrcaExe  $OrcaExtraArgs }
$results | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $run 'summary.json') -Encoding UTF8
"Model: $Model`r`nWhen: $stamp`r`nPowerShell: $($PSVersionTable.PSVersion)" | Set-Content -LiteralPath (Join-Path $run 'about.txt') -Encoding UTF8

$zip = Join-Path $OutDir ("slicer-compare-" + $stamp + ".zip")
Compress-Archive -Path (Join-Path $run '*') -DestinationPath $zip -Force
Say "" 
Say "Done. Send me this file: $zip" Green
$results | ForEach-Object { Say ("  {0,-6} exit={1}  {2}s  purge+tower={3}" -f $_.slicer, $_.exit_code, $_.seconds, $(if ($_.analysis) { '{0:P1}' -f $_.analysis.purge_plus_tower_ratio } else { 'n/a' })) }
