# Get the newest Forge and JointLab, then update the database. Close Forge first.
. "$PSScriptRoot\_common.ps1"
Assert-Setup
Invoke-Checked git pull --ff-only
Invoke-Checked $VenvPython -m pip install -r requirements.txt
# pip leaves an installed git package alone, so JointLab is reinstalled on purpose; the second line adds anything new it needs
$jointlab = 'jointlab @ git+https://github.com/Kousei-Uchu/JointLab@master'
Invoke-Checked $VenvPython -m pip install --upgrade --force-reinstall --no-deps $jointlab
Invoke-Checked $VenvPython -m pip install $jointlab
Invoke-Checked $VenvPython -c "from app.core.config import load_config; from app.core.database import run_migrations; run_migrations(load_config().db_path)"
Write-Host 'Updated. Start Forge with scripts\start.ps1'
