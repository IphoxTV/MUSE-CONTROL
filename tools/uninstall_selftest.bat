@echo off
setlocal
schtasks /Delete /TN "MUSE-CONTROL-selftest" /F
if errorlevel 1 (echo Task not present or removal failed & pause & exit /b 1)
echo Self-test uninstalled.
pause
