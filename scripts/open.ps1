# Open one of Forge's pages, for example: scripts\open.ps1 jointlab/cast
param([ValidateSet('dashboard', 'assisted', 'jointlab', 'jointlab/pose', 'jointlab/view', 'jointlab/renders', 'jointlab/cast',
    'assets', 'matching', 'products', 'slicing', 'filaments', 'parts', 'printers', 'production', 'jobs', 'settings')][string]$Page = 'dashboard')
. "$PSScriptRoot\_common.ps1"
Start-Process "$((Get-ForgeServer).Url)/#$Page"
