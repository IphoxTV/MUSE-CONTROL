# MUSE//CONTROL

[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
![Windows 10/11](https://img.shields.io/badge/platform-Windows%2010%2F11-0078D6.svg)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)
![Loopback only](https://img.shields.io/badge/transport-127.0.0.1%20only-success.svg)

**Let an AI assistant use your real Windows PC from a local browser
page — live monitors, verified commands, files and semantic controls.
No VPS, no extra account, no open router ports.**

<p align="center">
  <img src="assets/demo.gif" alt="MUSE//CONTROL demo" width="860">
</p>

<p align="center"><em>Current release: v81. Demo desktop shown.</em></p>

## Quickstart

Requirements: Windows 10/11, Python 3.10+, and a browser with the
assistant's plugin.

1. Extract the release into a **new** folder.
2. Double-click **`START.bat`**. It starts the local agent and opens
   `http://127.0.0.1:47831/`.
3. Attach the MUSE//CONTROL tab to the assistant. Keep the browser on
   a different monitor from the one being observed.
4. Close the agent console to stop all control.

> [!WARNING]
> **Physical input starts armed.** `START.bat` enables real
> mouse/keyboard input with no expiry, so long tasks need no repeated
> approval. The top-right dot is red while armed; click it with your
> own mouse to disarm, or close the agent. The assistant can request
> physical input when disarmed, but can never approve its own request.

## What it does

- **Verified commands** — apps, files, windows and macros return
  structured results with per-step outcomes, dry-run and undo for
  writes.
- **All monitors together** — the default mosaic shows every screen.
  The top-right dot switches between one chosen monitor and all
  together.
- **Lens only for the click** — `Shift+click`, `zoom <visible text>`
  or `zoom click <visible text>` zooms in natively, reads before
  acting, then returns to the exact previous view.
- **Your mouse stays yours** — command/macro and direct semantic
  clicks do not move the system cursor. Physical input is separate,
  visible and disarmable.
- **Local only** — loopback transport, Host/Origin validation and a
  session token. Frames stay in memory; nothing is relayed.
- **Honest results** — slow or tray apps, stale scans and unverified
  actions are declared, not dressed up as success.

## How it works

```text
AI assistant -> browser plugin -> http://127.0.0.1:47831/
             -> local Python agent -> Windows
```

Three paths, in order of preference:

1. **Command / macro** (`Ctrl+K` or the dot menu): closed verbs such
   as `apps`, `launch`, `open`, `read`, `write`, `windows`, `focus`,
   `wait`, `zoom` and `undo`.
2. **Direct**: click or type on the monitor image; the agent resolves
   the target through UI Automation / Win32 without moving your
   cursor.
3. **Physical**: real `SendInput` for surfaces that ignore the
   invisible paths, gated by the consent state above.

Monitor capture uses DXGI Desktop Duplication with a declared GDI
fallback. At rest, only a single dot sits over the monitor image; panels stay collapsed and errors stay visible for at least 10 seconds.

## Screenshots

<details>
<summary>Monitor, command bar, macro, consent and audit</summary>

<p align="center"><img src="assets/monitor.png" alt="Monitor view" width="640"></p>
<p align="center"><img src="assets/command-bar.png" alt="Command bar" width="640"></p>
<p align="center"><img src="assets/macro.png" alt="Verified macro" width="640"></p>
<p align="center"><img src="assets/physical-consent.png" alt="Physical-input consent" width="640"></p>
<p align="center"><img src="assets/audit.png" alt="Technical audit" width="640"></p>

</details>

## Notes

- **Tab closed?** Run `START.bat` again; it reopens the tab instead
  of failing on the busy port. Refresh and extra tabs recover the
  same shared screen — the page never reloads itself.
- **Not a sandbox.** The agent runs with your user's permissions.
  Critical Windows folders are write-protected and detected
  registry-modifying scripts are blocked, but these are heuristic
  controls. See [SECURITY.md](SECURITY.md).
- **Out of reach by design:** UAC/secure desktop. Exclusive
  fullscreen, protected content, some overlays and custom-drawn apps
  may capture or expose controls poorly.
- Updating: close the old agent, extract the new version into a new
  folder, start `START.bat` there.

## Repository

```text
START.bat   Windows launcher
src/        local agent and browser page
tests/      automated suites and local E2E
tools/      local gate and Windows self-test
docs/       operator guide and design notes
assets/     demo GIF and screenshots
runtime/    local token/state only; never shipped
```

- [Operator guide](docs/FOR-MUSE.md)
- [Structure](docs/STRUCTURE.md)
- [Windows gate](docs/GATE-WINDOWS.md)
- [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md)

## Development

```bash
python3 tools/gate_local.py
```

## License

Apache License 2.0. See [LICENSE](LICENSE).

Copyright 2026 The MUSE//CONTROL contributors
