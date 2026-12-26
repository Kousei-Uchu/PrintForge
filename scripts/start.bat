@echo off
cd /d "%~dp0.."
call .venv\Scripts\activate.bat || (echo Run scripts\setup.bat first & exit /b 1)
for /f "delims=" %%H in ('python -c "from app.core.config import load_config; print(load_config().server.host)"') do set FORGE_HOST=%%H
for /f "delims=" %%P in ('python -c "from app.core.config import load_config; print(load_config().server.port)"') do set FORGE_PORT=%%P
echo Forge on http://%FORGE_HOST%:%FORGE_PORT%
start "" http://%FORGE_HOST%:%FORGE_PORT%
uvicorn app.main:create_app --factory --host %FORGE_HOST% --port %FORGE_PORT%
