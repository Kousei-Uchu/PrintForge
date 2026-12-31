# First-time setup, safe to run again. Add -Dev to install the test tools.
param([switch]$Dev)
. "$PSScriptRoot\_common.ps1"
if (-not (Test-Path $VenvPython)) {
    if (Get-Command python -ErrorAction SilentlyContinue) { Invoke-Checked python -m venv .venv }
    elseif (Get-Command py -ErrorAction SilentlyContinue) { Invoke-Checked py -3 -m venv .venv }
    else { throw 'Python 3.12 or newer was not found. Install it from python.org.' }
}
Invoke-Checked $VenvPython -m pip install --upgrade pip
Invoke-Checked $VenvPython -m pip install -r requirements.txt
if ($Dev) { Invoke-Checked $VenvPython -m pip install 'pytest>=8.0' }
if (-not (Test-Path config/config.yaml)) { Copy-Item config/config.example.yaml config/config.yaml }
Invoke-Checked $VenvPython -c "from app.core.config import load_config; from app.core.database import run_migrations; c=load_config(); run_migrations(c.db_path); print('Database ready:', c.db_path)"
Write-Host 'Done. Next: scripts\start.ps1'
