# Validation gates

There is no CI service and no manual test battery per release. Two
gates replace them: a local gate in the development environment and an
installable Windows self-test whose report is read afterwards.

## Local gate (development environment)

```bash
python3 tools/gate_local.py
```

It compiles the sources, dumps the exact PowerShell payloads generated
at runtime (`tools/dump_ps_payloads.py`, registry in
`src/muse_ps_registry.py`), parses every payload with a real local
PowerShell parser, checks the page JavaScript and runs the full test
suite file by file. The exit code is the gate result.

Parsing generated payloads is mandatory, not optional: an embedded
PowerShell syntax error once disabled the whole UI Automation path, and
only a real parser catches that class of defect.

## Windows self-test (install once)

- From the page, the **Selftest** control generates/refreshes a quick
  server-side report; the full battery runs with `tools\SELFTEST.bat`.
- Run it once by hand with `tools\SELFTEST.bat`, or install it with
  `tools\install_selftest.bat`, which creates a per-user scheduled task
  `MUSE-CONTROL-selftest` (ONLOGON, limited rights, no admin).
  `tools\uninstall_selftest.bat` removes it. Nothing installs itself
  without an explicit choice.
- Contents: payload dump plus mandatory `powershell.exe` 5.1 parsing,
  the full test suite file by file, an agent loopback smoke test on a
  free port with a temporary token, the UIA PowerShell tree, UIA COM
  ping/children/focused (declared non-required until parity is proven),
  Notepad/Explorer checks using only its own temporary files/folders
  closed by PID, and a local screenshot artifact. Physical input is
  never armed and no input is sent to user applications.
- Report location: `%LOCALAPPDATA%\MUSE-CONTROL-selftest\latest\`
  (`report.json`, `report.html`, `report.txt`, `bootstrap.txt`,
  `payloads/`, `screenshot.jpg`). A stub is written immediately and
  rewritten atomically after each step: `status=running` means the run
  was interrupted, `crash` includes the traceback, and the `.bat`
  prints and verifies the report path. The ONLOGON task runs with
  `--no-pause`. No browser tab is opened; the report is the result.

## Fixture replay

`tests/fixtures/scan_replay.json` holds synthetic, real-shaped UIA scans
(duplicates, unstable edit controls, bring-window-here targets) replayed
by the deduplication/merge/self-scan tests. A Windows simulation fixture
covers the shell, Explorer dropdowns, a text editor, slow workers, scan
budgets and coordinate/DPI handling. Fixtures contain no personal data.

The only step required on the target PC is installing the self-test
once (optional) or running it once; after that, only the report is read.
