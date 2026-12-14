# MUSE//CONTROL v71

View and control a Windows PC from a local browser page on the same
machine. It is built so an AI assistant working through a browser
plugin can use the real computer — live monitor, commands, files,
semantic Windows controls and, with explicit consent, physical
mouse/keyboard — without a VPS, extra accounts or open router ports.

![Monitor view](assets/monitor.png)

![Command bar](assets/command-bar.png)

![Macro result](assets/macro.png)

![Physical input consent](assets/physical-consent.png)

![Technical audit](assets/audit.png)

*Control page layout, captured in a development environment with a demo
desktop: the real page layout, not a live Windows desktop.*

> Status: active development. Automated tests also run on Linux, but
> DXGI capture, UI Automation, taskbar/Start behaviour and WASAPI audio
> can only be verified on a real Windows PC.

## How it works

```text
AI assistant
  -> browser plugin on the PC
  -> http://127.0.0.1:47831/
  -> local Python agent on the PC
  -> selected monitor / Windows
```

`127.0.0.1` always means "this machine": nothing is exposed to the LAN
or the internet, and closing the agent ends all control. Three control
paths, in order of preference:

1. **Command / macro** — a command bar (top-right dot menu or `Ctrl+K`) with a
   closed set of verbs: `apps`, `launch`, `open`, `list`, `read`,
   `write`, `replace`, `run`, `script`, `windows`, `focus`, `move`,
   `window`, `status`, `wait`, `suggest`, `undo`. One macro call runs a
   verified sequence with stop-on-error. Includes dry-run simulation,
   idempotency keys, undo tokens for writes and structured JSON
   results. The user's mouse never moves.
2. **Direct** — click, double-click, right-click, drag and scroll
   directly on the monitor image. The server hit-tests the point
   (UI Automation `FromPoint` / Win32 `WindowFromPoint`) and acts via
   UIA patterns (Invoke/Toggle/Select/Expand/Scroll/SetFocus) or
   targeted `PostMessage` window messages. Typing goes to the window of
   the last direct click. No `SendInput`, no user cursor movement.
3. **Physical input, with consent** — real mouse/keyboard via
   `SendInput`, for surfaces that ignore the invisible paths. See
   "Physical-input consent" below.

The monitor stream is MJPEG (JPEG frames in memory only, never saved to
disk), captured with DXGI Desktop Duplication and a declared GDI
fallback. At rest the page shows only a single dot at the top-right
(red while physical input is armed, amber while a request is
pending), with no fixed labels over the monitor. The dot opens one
small ordered menu — recovery, commands, physical input, consent
details — and every panel is compact (max 420px wide, bounded
height, one at a time) with its JSON collapsed by default. Recovery
opens monitor switching, window recovery, technical audit and
workspace tools; it is not the normal working path. Errors appear
as a popup for at least 10 seconds.

Launching an app waits up to 20 seconds for its window (slow apps
such as OBS), matches by process and title, and counts an
already-open existing window as verified. If no window appears the
result declares a slow or tray app instead of claiming success; a
macro rechecks once before stopping, so a window that appears late
does not kill the sequence.

## Install (Windows)

Requirements: Windows 10/11, Python 3.10 or later (tested with 3.12),
and a browser with the assistant's plugin.

1. Extract the release zip into a **new** folder. Never extract over a
   previous version or over a running agent.
2. Double-click **`START.bat`**. It enables input, write, scripts and
   clipboard, arms physical input (see below) and opens the local page
   in the browser. No PowerShell needed.
3. Attach the **MUSE//CONTROL** tab to the assistant from the browser
   plugin.
4. To stop the agent, close its console window or press `Ctrl+C`.

Manual start, with explicit flags (without them, input/write/scripts/
clipboard stay disabled):

```powershell
py -3 src\agent.py --enable-input --enable-physical-input-start --enable-write --enable-scripts --enable-clipboard --open-browser
```

Updating: close the old agent, extract the new version into a new
folder, start `START.bat` from there, and check that the page status
bar and the console report the same version. If port 47831 is reported
busy, an agent is already running — close its console window first; a
second launch never silently attaches to the old instance.

## Physical-input consent

Launching with `START.bat` is the user's consent gesture: physical
mouse/keyboard input starts **armed, with no expiry**, so long tasks do
not need repeated approval. The single top-right dot is red while
armed; the user can disarm at any time from its menu with their own
mouse, or close the agent. Without `--enable-physical-input-start`, physical input
stays disarmed until the user approves a request on the page.

The assistant may *request* physical input (with a reason and target),
but must never approve its own request. When a target window is locked,
input stops if the foreground window changes, and discrete clicks
restore the user's cursor position.

## Repository layout

```text
START.bat            Windows launcher (all features enabled, physical
                     input armed with no expiry)
README.md            this file
SECURITY.md          security model and token handling
CONTRIBUTING.md      development setup and checks
src/                 agent and page
  agent.py             core server and action dispatch
  page.html            browser control page
  muse_agent_*.py      command/macro, direct, input, files, semantic,
                       shell, apps, project and audit modules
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
tests/               test_*.py suites, fixtures, local E2E and
                     Windows smoke test
tools/               local gate, Windows self-test, payload dump and
                     start scripts
release/             make_release.py (allowlisted release zip)
docs/                guides and research notes (index below)
runtime/             local only: token and audit log; never shipped
```

## Documentation

- [docs/FOR-MUSE.md](docs/FOR-MUSE.md) — operator guide for the AI
  assistant using the page: path order, consent rules, examples.
- [docs/STRUCTURE.md](docs/STRUCTURE.md) — repository structure notes.
- [docs/GATE-WINDOWS.md](docs/GATE-WINDOWS.md) — local gate and Windows
  self-test.
- [docs/USAGE-AUDIT.md](docs/USAGE-AUDIT.md) — lessons from field use:
  systemic failure causes and the rules that prevent them.
- [docs/COMMAND-AUDIT.md](docs/COMMAND-AUDIT.md) — command/macro design
  audit and redesign.
- [docs/UIA-COM-EVALUATION.md](docs/UIA-COM-EVALUATION.md) — UI
  Automation COM prototype vs. the PowerShell worker.
- Research notes:
  [similar projects](docs/RESEARCH-SIMILAR-PROJECTS.md),
  [direct shell/dropdown behaviour](docs/RESEARCH-DIRECT-SHELL-DROPDOWN.md),
  [GitHub survey of direct shell control](docs/RESEARCH-GITHUB-DIRECT-SHELL.md),
  [Start and the command pivot](docs/RESEARCH-START-COMMAND.md),
  [pen/touch promotion](docs/RESEARCH-PEN-TOUCH-PROMOTION.md),
  [virtual mouse/keyboard/monitor](docs/RESEARCH-VIRTUAL-MOUSE.md).

## Security

See [SECURITY.md](SECURITY.md) for the full model. In short:

- Loopback only, with Host/Origin validation and a persistent session
  token in `runtime/token.txt`. Treat the token like a password for the
  whole PC; rotate it by stopping the agent, deleting the file and
  restarting.
- No free shell: discrete actions and closed project commands only.
- Reading is allowed across the PC. Writing, deleting and moving are
  blocked in critical Windows system folders, and registry-modifying
  scripts are blocked when detected. Both checks are heuristic path/
  pattern controls, not a sandbox.
- Delete commands are rate-limited; a burst locks the agent until it is
  restarted.
- UAC and secure-desktop prompts are intentionally out of reach. The
  agent runs with the permissions of the user who started it.

## Known limits

- Browser, plugin, agent and PC must all stay running; latency depends
  on the plugin, capture and JPEG encoding.
- DXGI/GDI capture may miss exclusive fullscreen, protected content,
  some game overlays and UAC. Windows Graphics Capture is detected but
  not active.
- UI Automation is poor or absent in games, canvas apps, 3D editors and
  some custom-drawn/Electron apps; the visual channel is the fallback.
- Windows 11 Start and Explorer dropdowns (XAML shell) can expose
  incomplete or unstable UIA controls. The page reports counts,
  duplicates removed and stale data instead of hiding them.
- Control/app deduplication is heuristic (name + position, resolved
  shortcut targets): distinct controls can merge, and one control can
  appear twice if its name or position changes.
- There is no true second cursor, focus or monitor in the same Windows
  session without signed drivers or a separate session (VM/RDP/
  Sandbox). See
  [docs/RESEARCH-VIRTUAL-MOUSE.md](docs/RESEARCH-VIRTUAL-MOUSE.md).
- Uploads/downloads are capped at 50 MB; use Git or another channel for
  larger files.

## Development and tests

```bash
python3 tools/gate_local.py   # compile, PowerShell payload parse,
                              # page JS check, full test suite
```

Windows-specific behaviour (UI Automation, DXGI, WASAPI, taskbar,
Start) needs the Windows self-test in
[docs/GATE-WINDOWS.md](docs/GATE-WINDOWS.md) in addition to the fixture
tests. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE)
for the full text.

Copyright 2026 The MUSE//CONTROL contributors
