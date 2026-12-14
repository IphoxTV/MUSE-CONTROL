@echo off
setlocal
cd /d "%~dp0"
title MUSE//CONTROL v80
if not exist src\agent.py (echo src\agent.py missing & pause & exit /b 1)
if not exist src\page.html (echo src\page.html missing & pause & exit /b 1)
if not exist src\muse_uia_worker.ps1 (echo src\muse_uia_worker.ps1 missing & pause & exit /b 1)
for %%F in (muse_agent_common.py muse_agent_shell.py muse_agent_input.py muse_agent_files.py muse_agent_semantic.py muse_agent_apps.py muse_agent_ui_tree.py muse_agent_project.py muse_agent_audit.py muse_agent_direct.py muse_agent_command.py muse_capture.py muse_uia.py muse_uia_com.py muse_ps_registry.py muse_workspace.py muse_media.py muse_contract.py muse_win32_types.py muse_pointer.py muse_agent_recovery.py muse_agent_snapshot.py) do if not exist src\%%F (echo src\%%F missing & pause & exit /b 1)
echo Starting MUSE//CONTROL v80...
echo Tab closed? Run START.bat again: if the agent is already running on port 47831 it reopens your tab authenticated instead of failing.
echo Only close the old console first when updating to a new version folder.
echo All-screens mosaic view by default (monitor=all, alias mosaic). Monitor only, no onboarding wall: physical input ARMED from the start with no expiry, red top-right dot, click it to disarm. Whole PC enabled.
echo Restrictions: registry and System32/SysWOW64/WinSxS are write-protected.
echo To stop it: Ctrl+C or close this window.
echo.
rem Interpreter chosen ONCE: py first, otherwise python.
rem (The old "py ... || python ..." form restarted the agent with
rem the other interpreter when the first exited with an error/Ctrl+C.)
set "PYCMD="
where py >nul 2>nul && set "PYCMD=py -3"
if not defined PYCMD where python >nul 2>nul && set "PYCMD=python"
if not defined PYCMD (
  echo Python not found in PATH: install Python 3.10 or newer from python.org and retry.
  pause
  exit /b 1
)
%PYCMD% -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)"
if errorlevel 1 (
  echo Python 3.10 or newer is required ^(tested on 3.12^): update Python and retry.
  pause
  exit /b 1
)
%PYCMD% src\agent.py --enable-input --enable-physical-input-start --enable-write --enable-scripts --enable-clipboard --monitor all --open-browser --runtime-dir "%~dp0runtime"
set "EXITCODE=%ERRORLEVEL%"
echo.
echo Finished (exit code %EXITCODE%). If this run reopened the tab, the already-running agent keeps control.
pause
exit /b %EXITCODE%
