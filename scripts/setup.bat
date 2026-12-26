@echo off
REM Forge setup: creates a virtual environment, installs dependencies, creates config and the database.
cd /d "%~dp0.."
REM Uses python when present, otherwise the Windows "py" launcher.
set PYCMD=python
where python >nul 2>&1 || set PYCMD=py -3
where %PYCMD% >nul 2>&1 || (echo Python 3.12+ not found. Install it from python.org & exit /b 1)
if not exist .venv (%PYCMD% -m venv .venv || (echo Failed to create venv. Is Python 3.12+ installed? & exit /b 1))
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip || exit /b 1
pip install -r requirements.txt || exit /b 1
if not exist config\config.yaml copy config\config.example.yaml config\config.yaml
python -c "from app.core.config import load_config; from app.core.database import run_migrations; c=load_config(); run_migrations(c.db_path); print('Database ready:', c.db_path)" || exit /b 1
echo.
echo Setup complete. Edit config\config.yaml (scan_roots, allowed_write_roots), then run scripts\start.bat
