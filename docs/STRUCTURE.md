# Project structure

```text
root/
  START.bat            Windows launcher: all features enabled, physical
                       input armed with no expiry
  README.md            overview, install, layout, limits
  SECURITY.md          security model and token handling
  CONTRIBUTING.md      development setup and checks
  LICENSE              Apache License 2.0
  src/                 agent and page
    agent.py             core server and action dispatch
    page.html            browser control page
    muse_agent_*.py      feature modules (command/macro, direct, input,
                         files, semantic, shell, apps, project, audit,
                         recovery/session bootstrap reopening,
                         snapshot: mosaic view + read-before-act + lens zoom)
    muse_capture.py      DXGI/GDI monitor capture
    muse_uia.py          UI Automation worker client
    muse_uia_worker.ps1  UI Automation worker (PowerShell)
    muse_uia_com.py      UI Automation COM prototype (not the default)
    muse_contract.py     shared page/server action contract
    muse_workspace.py    files, projects, jobs and path policy
    muse_media.py        crop, export and WASAPI audio level
    muse_pointer.py      synthetic pointer support
    muse_win32_types.py  shared Win32 ctypes types
    muse_ps_registry.py  registry of generated PowerShell payloads
  tests/               test_*.py suites, fixtures/, local E2E,
                       Windows smoke test
  tools/               gate_local.py, bench_capture.py (frame/JPEG
                       performance, see docs/PERFORMANCE.md), Windows
                       self-test (SELFTEST.bat, install/uninstall),
                       payload dump, start scripts, demo desktop
  release/             make_release.py (allowlisted release zip)
  docs/                operator guide, structure, gates, audits and
                       research notes; layout.png is the README image
  runtime/             local only (token, audit log); never shipped
```

Notes:

- The runtime directory stays at the project root: the launcher passes
  `--runtime-dir "%~dp0runtime"`.
- The page opens directly on the monitor: no automatic onboarding.
  The command bar (⌘) sits outside the collapsed ⚙ recovery HUD, and
  the physical-input consent indicator is always visible.
- The primary invisible control path is `src/muse_agent_direct.py`
  (UIA/Win32 hit-testing, patterns and posted window messages);
  command/macro lives in `src/muse_agent_command.py`.
- Windows behaviour is covered by fixture/simulation tests under
  `tests/` plus the real Windows self-test; see
  [GATE-WINDOWS.md](GATE-WINDOWS.md). Local green tests are not a
  substitute for the self-test on real hardware.
- The release zip is built from an allowlist with a versioned root
  folder and `MANIFEST.sha256`, refusing `runtime/`, `__pycache__`,
  tokens and personal file names.
