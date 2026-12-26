@echo off
cd /d "%~dp0.."
call .venv\Scripts\activate.bat || (echo Run scripts\setup.bat first & exit /b 1)
for /f "delims=" %%H in ('python -c "from app.core.config import load_config; print(load_config().server.host)"') do set FORGE_HOST=%%H
for /f "delims=" %%P in ('python -c "from app.core.config import load_config; print(load_config().server.port)"') do set FORGE_PORT=%%P
set FORGE_DEV=1
echo Forge (dev) on http://%FORGE_HOST%:%FORGE_PORT%
echo Python changes restart the server; frontend changes reload the page automatically.
start "" http://%FORGE_HOST%:%FORGE_PORT%
uvicorn app.main:create_app --factory --host %FORGE_HOST% --port %FORGE_PORT% --reload --reload-dir app --reload-include *.py --reload-include *.yaml --reload-include *.yml
