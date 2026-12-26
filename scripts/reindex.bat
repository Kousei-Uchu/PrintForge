@echo off
REM Trigger a scan on a running Forge instance. Usage: reindex.bat [full]
cd /d "%~dp0.."
call .venv\Scripts\activate.bat || exit /b 1
set FULL=false
if /i "%1"=="full" set FULL=true
python -c "import httpx,sys; from app.core.config import load_config; c=load_config(); r=httpx.post(f'http://{c.server.host}:{c.server.port}/api/assets/scan', json={'full_verify': '%FULL%'=='true'}); print(r.status_code, r.text)"
