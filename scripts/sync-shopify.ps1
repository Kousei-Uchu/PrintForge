# Ask the running Forge to sync products from Shopify. -Full also notices deleted products.
param([switch]$Full)
. "$PSScriptRoot\_common.ps1"
Invoke-Forge POST '/api/products/sync' @{ full = [bool]$Full }
