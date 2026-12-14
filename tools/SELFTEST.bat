@echo off
setlocal
cd /d "%~dp0.."
title MUSE//CONTROL self-test
if defined LOCALAPPDATA (set "REPORTDIR=%LOCALAPPDATA%\MUSE-CONTROL-selftest\latest") else (set "REPORTDIR=%TEMP%\MUSE-CONTROL-selftest\latest")
if not exist "%REPORTDIR%" mkdir "%REPORTDIR%" 2>nul
rem Same folder for BAT and Python (no divergent fallback that
rem made the report look missing); stale reports removed before
rem launch so a pre-main crash cannot pass off the old report.
set "MUSE_SELFTEST_REPORT_DIR=%REPORTDIR%"
del /q "%REPORTDIR%\report.html" "%REPORTDIR%\report.json" "%REPORTDIR%\report.txt" 2>nul
echo Report self-test: %REPORTDIR%\report.html
> "%REPORTDIR%\bootstrap.txt" echo Self-test started %DATE% %TIME% from %CD% reportdir=%REPORTDIR%
set "PYEXE=" & set "PYARG="
where py >nul 2>nul && (set "PYEXE=py" & set "PYARG=-3")
if not defined PYEXE where python >nul 2>nul && set "PYEXE=python"
if not defined PYEXE (
  >>"%REPORTDIR%\bootstrap.txt" echo FAIL: Python not found in PATH
  echo Python not found. Report: %REPORTDIR%\bootstrap.txt
  if not "%~1"=="--no-pause" pause
  exit /b 1
)
"%PYEXE%" %PYARG% -u tools\selftest_windows.py
set "EXITCODE=%ERRORLEVEL%"
if exist "%REPORTDIR%\report.html" (
  echo Report: %REPORTDIR%\report.html
  echo Status: %REPORTDIR%\report.json - %REPORTDIR%\report.txt
) else (
  >>"%REPORTDIR%\bootstrap.txt" echo FAIL: report.html missing, exit %EXITCODE% - crash before main or different report folder
  echo REPORT MISSING - see %REPORTDIR%\bootstrap.txt
  if "%EXITCODE%"=="0" set "EXITCODE=1"
)
if not "%~1"=="--no-pause" pause
exit /b %EXITCODE%
