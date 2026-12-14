# MUSE//CONTROL

[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
![Platform: Windows 10/11](https://img.shields.io/badge/platform-Windows%2010%2F11-0078D6.svg)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)
![Status: active development](https://img.shields.io/badge/status-active%20development-orange.svg)
![Transport: loopback only](https://img.shields.io/badge/transport-127.0.0.1%20only-success.svg)

**Let an AI assistant use your real Windows PC — live monitor,
verified commands, files and semantic controls — from a local browser
page. No VPS, no extra account, no open router ports.**

<p align="center">
  <img src="assets/demo.gif" alt="MUSE//CONTROL demo: live monitor, command bar, verified macro, physical-input consent and technical audit" width="860">
</p>

<p align="center"><em>Demo desktop in the development environment — the real
control-page layout, not a live Windows desktop. Current release: v76.</em></p>

## Quickstart (60 seconds)

Requirements: Windows 10/11, Python 3.10+ (tested with 3.12), and a
browser with the assistant's plugin.

1. Extract the release zip into a **new** folder (never over a previous
   version or a running agent).
2. Double-click **`START.bat`** — it starts the local agent and opens
   `http://127.0.0.1:47831/` in your browser. No PowerShell needed.
3. Attach the **MUSE//CONTROL** tab to the assistant from the browser
   plugin, keeping the browser on a different monitor than the one you
   want observed.
4. Ask the assistant to work. Stop everything by closing the agent
   console window (or `Ctrl+C`): closing the agent ends all control.

> [!WARNING]
> **Physical input starts armed.** Launching `START.bat` is your consent
> gesture: real mouse/keyboard input (`SendInput`) is armed with no
> expiry, so long tasks need no repeated approval. The single dot at
> the top-right of the page is **red while armed**; click it with your
> own mouse to disarm at any time, or close the agent. Prefer approval
> per task? Start without `--enable-physical-input-start` (see
> [Physical-input consent](#physical-input-consent)) — the assistant can
> then only *request* physical input, never approve its own request.

## Why this exists

Browser agents see web pages well and the desktop badly. Remote-desktop
tools give a human a screen, not an agent a verified action channel.
MUSE//CONTROL is the missing middle: the assistant already reaches your
browser through its plugin, so a tiny local agent turns that tab into
eyes and hands on the same machine — with results the assistant can
*check*, not just screenshots it must guess from.

- **Verified, not vibes** — command/macro results are structured JSON
  in the DOM (`ok`, `verified`, per-step outcomes, stop-on-error),
  with dry-run simulation, idempotency keys and undo tokens for writes.
- **Your mouse stays yours** — the normal paths (command/macro and
  direct semantic clicks) never move the system cursor. Physical input
  is a separate, visible, disarmable consent state.
- **Nothing leaves the machine** — loopback only, Host/Origin
  validation, session token, no relay, no account, no router ports.
- **Honest failure** — slow or tray apps, stale UI scans, duplicates and
  unverified launches are declared as such, never dressed as success.
  A one-click technical audit checks the whole stack without touching
  your mouse.

## How it works

```text
AI assistant
  -> browser plugin on the PC
  -> http://127.0.0.1:47831/
  -> local Python agent on the PC
  -> selected monitor / Windows
```

`127.0.0.1` always means "this machine": nothing is exposed to the LAN
or the internet. Three control paths, in order of preference:

1. **Command / macro** — a command bar (top-right dot menu or `Ctrl+K`)
   with a closed set of verbs: `apps`, `launch`, `open`, `list`,
   `read`, `write`, `replace`, `run`, `script`, `windows`, `focus`,
   `move`, `window`, `status`, `wait`, `suggest`, `undo`. One macro
   call runs a verified sequence with stop-on-error. The user's mouse
   never moves.
2. **Direct** — click, double-click, right-click, drag and scroll
   directly on the monitor image. The server hit-tests the point
   (UI Automation `FromPoint` / Win32 `WindowFromPoint`) and acts via
   UIA patterns (Invoke/Toggle/Select/Expand/Scroll/SetFocus) or
   targeted `PostMessage` window messages. Typing goes to the window
   of the last direct click. No `SendInput`, no cursor movement.
3. **Physical input, with consent** — real mouse/keyboard via
   `SendInput`, for surfaces that ignore the invisible paths (some
   XAML shell menus, dropdowns, games). See the warning above.

The monitor stream is MJPEG (JPEG frames in memory only, never saved
to disk), captured with DXGI Desktop Duplication and a declared GDI
fallback. At rest the page shows only a single dot at the top-right —
no fixed labels over the monitor. The dot opens one small ordered
menu (recovery, commands, physical input, consent details); every
panel is compact with its JSON collapsed by default. Errors appear as
a popup for at least 10 seconds. Launching an app waits up to 20
seconds for its window (slow apps such as OBS), matches by process and
title, and counts an already-open window as verified.

## How it compares

Different tools, different jobs — this table is about fit, not ranking.
The starred projects below are far more mature in their own category;
MUSE//CONTROL is a young, Windows-only, plugin-bridged niche.

| Project | What it is | Transport | Agent channel | Physical-input consent | Best for |
|---|---|---|---|---|---|
| **MUSE//CONTROL** | Local page + agent for an AI assistant on your real PC | Loopback via browser plugin; no relay/account | Verified command/macro JSON, semantic UIA, direct clicks | Explicit armed state, red dot, user disarms; assistant cannot self-approve | Letting your assistant work on your Windows PC and prove each step |
| [RustDesk](https://github.com/rustdesk/rustdesk) | Full remote-desktop app (TeamViewer alternative) | ID/relay or self-hosted server | Human screen + mouse/keyboard | Session password / one-time code | A human controlling another machine from anywhere |
| [Browser Use](https://github.com/browser-use/browser-use) | Python library for LLM browser agents | Playwright/CDP, optional cloud | DOM/page state actions | n/a (browser only) | Automating websites, not the desktop |
| [Cua](https://github.com/trycua/cua) | Computer-use infrastructure + SDK | Sandboxed macOS/Linux/Windows VMs | Agent SDK over VM desktops | Sandbox isolation | Training/evaluating agents safely away from your real PC |
| [Windows-MCP](https://github.com/CursorTouch/Windows-MCP) | MCP server for Windows computer use | Local MCP (stdio/HTTP) | MCP tools: screenshot, click, type, UIA | Depends on MCP client approvals | MCP-native clients driving Windows directly |
| [noVNC](https://github.com/novnc/noVNC) | Browser VNC client library + app | WebSocket proxy to a VNC server | Human screen + mouse/keyboard | VNC authentication | Viewing/controlling a VNC desktop from any browser |

If you need remote access from another network, use RustDesk or
noVNC. If you need website automation, use Browser Use. If your
assistant already speaks MCP and you want raw tools, look at
Windows-MCP. MUSE//CONTROL fits when the assistant reaches you through
a browser plugin and you want verified, consent-gated work on the real
machine with zero infrastructure.

## Screenshots

<details>
<summary>Monitor, command bar, macro, consent, audit (demo desktop)</summary>

<p align="center"><img src="assets/monitor.png" alt="Monitor view with a single control dot" width="640"></p>
<p align="center"><img src="assets/command-bar.png" alt="Command bar with structured JSON result" width="640"></p>
<p align="center"><img src="assets/macro.png" alt="Verified macro result" width="640"></p>
<p align="center"><img src="assets/physical-consent.png" alt="Physical-input consent state" width="640"></p>
<p align="center"><img src="assets/audit.png" alt="One-click technical audit" width="640"></p>

</details>

## Physical-input consent

Launching with `START.bat` arms physical mouse/keyboard input with no
expiry (see the Quickstart warning). The top-right dot is red while
armed and grey/blue while disarmed, amber while a request is pending;
the full consent state is always readable in the DOM as JSON, so the
assistant never has to guess. The user can disarm at any time from the
dot menu with their own mouse, or close the agent.

Without `--enable-physical-input-start`, physical input stays disarmed
until the user approves a request on the page. The assistant may
*request* physical input (with a reason and target window) but must
never approve its own request. When a target window is locked, input
stops if the foreground window changes, and discrete clicks restore
the user's cursor position.

Manual start, with explicit flags (without them, input/write/scripts/
clipboard stay disabled):

```powershell
py -3 src\agent.py --enable-input --enable-write --enable-scripts --enable-clipboard --open-browser
```

Add `--enable-physical-input-start` only if you want physical input
armed from launch. Updating: close the old agent, extract the new
version into a new folder, start `START.bat` from there.

**Tab closed / session lost?** Just run `START.bat` again: if the
agent is already running on port 47831, it reopens your tab
authenticated instead of failing on the busy port. Reopening
`http://127.0.0.1:47831/` directly also works while the 30-day
browser session lasts; if it expired or belongs to an older agent,
you get a recovery page with the exact next step (never a bare
`invalid_request`). Always use `127.0.0.1`, not `localhost` — the
session cookie belongs to that exact address, and `localhost`
navigation is redirected there. Only when updating versions do you
close the old agent console first; a launch from a new folder never
silently attaches to an old instance with a different token — it
opens the recovery page and says so.

## FAQ

**Does anything leave my PC?**
No. The agent listens on `127.0.0.1` only, validates Host/Origin and
requires a session token. There is no relay, account or telemetry.
The only network path is the browser plugin you already use.

**Why not just use remote desktop / VNC?**
Those stream a screen to a human. An assistant needs named controls,
verified outcomes and a consent state it can read — that is the
command/macro + semantic layer here. The monitor stream is the
fallback, not the primary channel.

**Will it move my mouse while I work?**
Not on the normal paths: command/macro and direct semantic clicks
never move the system cursor. Physical input moves it, which is why
it is a separate armed state with a red dot and one-click disarm.

**What can it not do?**
UAC/secure-desktop prompts are intentionally out of reach. Exclusive
fullscreen, protected content and some game overlays may not capture.
Games, canvas apps and custom-drawn UIs expose little or no UI
Automation; the visual channel is the fallback. There is no true
second cursor/focus/monitor in the same Windows session without
signed drivers or a separate session (VM/RDP/Sandbox).

**Is it a sandbox?**
No. It runs with your user's permissions. Reading is allowed across
the PC; writing/deleting/moving is blocked in critical Windows system
folders and registry-modifying scripts are blocked when detected —
heuristic path/pattern controls, not a sandbox. See
[SECURITY.md](SECURITY.md).

**Why does the browser need to be on another monitor?**
If the control page is on the monitor being observed, it shows itself
in a mirror loop. Put the browser on monitor 2, observe/control
monitor 1 (monitors are detected dynamically, 1..N).

**How do I stop it instantly?**
Disarm physical input from the dot menu, close the tab, or close the
agent console window. Closing the agent ends all control.

## Repository layout

```text
START.bat            Windows launcher (all features enabled, physical
                     input armed with no expiry)
README.md            this file
SECURITY.md          security model and token handling
CONTRIBUTING.md      development setup and checks
assets/              README demo GIF and screenshots (demo desktop)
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

Suggested GitHub topics: `computer-use`, `windows`, `ai-agents`,
`ui-automation`, `desktop-automation`, `localhost`, `dxgi`,
`human-in-the-loop`.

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
- [docs/ERRORS-WEB-MODE.md](docs/ERRORS-WEB-MODE.md) — web-mode field
  errors and their root fixes (typing recursion, visibility, paste,
  target restore, fresh screenshots).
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
  token in `runtime/token.txt`. Treat the token like a password for
  the whole PC; rotate it by stopping the agent, deleting the file
  and restarting.
- No free shell: discrete actions and closed project commands only.
- Reading is allowed across the PC. Writing, deleting and moving are
  blocked in critical Windows system folders, and registry-modifying
  scripts are blocked when detected. Both checks are heuristic path/
  pattern controls, not a sandbox.
- Delete commands are rate-limited; a burst locks the agent until it
  is restarted.
- UAC and secure-desktop prompts are intentionally out of reach. The
  agent runs with the permissions of the user who started it.

## Known limits

- Status: active development. Automated tests also run on Linux, but
  DXGI capture, UI Automation, taskbar/Start behaviour and WASAPI
  audio can only be verified on a real Windows PC.
- Browser, plugin, agent and PC must all stay running; latency depends
  on the plugin, capture and JPEG encoding.
- DXGI/GDI capture may miss exclusive fullscreen, protected content,
  some game overlays and UAC. Windows Graphics Capture is detected
  but not active.
- UI Automation is poor or absent in games, canvas apps, 3D editors
  and some custom-drawn/Electron apps; the visual channel is the
  fallback.
- Windows 11 Start and Explorer dropdowns (XAML shell) can expose
  incomplete or unstable UIA controls. The page reports counts,
  duplicates removed and stale data instead of hiding them.
- Control/app deduplication is heuristic (name + position, resolved
  shortcut targets): distinct controls can merge, and one control can
  appear twice if its name or position changes.
- There is no true second cursor, focus or monitor in the same
  Windows session without signed drivers or a separate session
  (VM/RDP/Sandbox). See
  [docs/RESEARCH-VIRTUAL-MOUSE.md](docs/RESEARCH-VIRTUAL-MOUSE.md).
- Uploads/downloads are capped at 50 MB; use Git or another channel
  for larger files.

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
