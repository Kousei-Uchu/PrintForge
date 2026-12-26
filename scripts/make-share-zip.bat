@echo off
REM Zips Forge's non-sensitive source code into %USERPROFILE%\Shared\forge-share (see make-share-zip.ps1).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0make-share-zip.ps1" %*
if errorlevel 1 (echo. & echo Something went wrong, see above.)
pause
