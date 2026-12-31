# Ask the running Forge to scan your folders. -Full re-reads every file.
param([switch]$Full)
. "$PSScriptRoot\_common.ps1"
Invoke-Forge POST '/api/assets/scan' @{ full_verify = [bool]$Full }
