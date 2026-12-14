@echo off
setlocal
cd /d "%~dp0.."
rem One-time install: limited ONLOGON user task, no admin.
rem Report in %LOCALAPPDATA%\MUSE-CONTROL-selftest\latest\
schtasks /Create /TN "MUSE-CONTROL-selftest" /SC ONLOGON /RL LIMITED /F /TR "\"%~dp0SELFTEST.bat\" --no-pause"
if errorlevel 1 (echo Installation failed & pause & exit /b 1)
echo Self-test installed: runs at logon, report without a browser tab.
pause
