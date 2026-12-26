@echo off
REM Start Forge automatically when you log in to Windows (a per-user Scheduled Task; no admin rights needed).
REM Untested on a real Windows machine: check with  schtasks /Query /TN Forge  and remove with scripts\uninstall_startup.bat
cd /d "%~dp0.."
set ROOT=%CD%
schtasks /Create /TN "Forge" /SC ONLOGON /RL LIMITED /F /TR "cmd /c \"%ROOT%\scripts\start.bat\" >> \"%ROOT%\data\logs\startup.log\" 2>&1" || (echo Failed to create the task & exit /b 1)
if not exist data\logs mkdir data\logs
echo Forge will start at your next login. To start it now:  schtasks /Run /TN Forge
