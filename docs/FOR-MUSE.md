# For Muse — working with MUSE//CONTROL

Operator guide for the AI assistant attached to the control page at
`http://127.0.0.1:47831/`. Read it before acting. Do not work blind:
state, consent and results are exposed in the DOM.

## Non-negotiable rules

1. Use only the tab the user attached. Do not open new windows or tabs
   to work around a block.
2. Path order: **command/macro → direct on the monitor → armed physical
   input**. The recovery dot/HUD is for recovery and audit only.
3. When the agent was launched with `START.bat`, real mouse/keyboard
   input is **armed from the start, with no expiry**, including for long
   tasks: the single top-right dot is red while armed, and the
   user can disarm from its menu or close the agent. Without that launch flag, physical
   input stays disarmed until the user approves or arms it.
4. The assistant may **request** physical input, but must **never**
   click the user-only approval control or arm physical input itself.
   Approval and HUD toggles are user gestures.
5. If a step fails, read the exact JSON/toast, stop on that branch and
   report it. Do not work around failures with the HUD, physical input
   or a free shell.
6. Always verify the effect (JSON `verified`, readback, matching
   window, monitor image). An audit PASS is not a completed task.
7. No free shell, no registry changes, no writes to critical system
   folders. UAC prompts are out of reach.

## What the DOM exposes

- Monitor image `#screen` and direct-action toast `#directToast`.
- Single top-right dot `#controlDot` (red = physical armed, amber =
  request pending) opening one small ordered menu `#controlMenu`:
  `#recoveryBtn` (recovery), `#cmdBtn` (commands), `#physicalDot`
  (physical input on/off, user only; `data-state` + `aria-pressed`
  + title expose the state) and `#consentBtn` (consent details).
  Panels are compact (max 420px), one at a time, JSON collapsed in
  `<details>` but still readable in the DOM. At rest there are no
  fixed labels over the monitor.
- Command bar: `#cmdBtn`, `#cmdInput`, `#cmdRun`, `#cmdDry`,
  `#cmdSummary` and the structured result `#cmdResultJson`.
- Physical-input consent state in the DOM: `#physicalConsent`
  (`data-state=none|pending|approved|denied|revoked`),
  `#physicalConsentSummary` (aria-live armed/disarmed state, target and
  reason) and `#physicalConsentJson` (collapsed `<details>`, still
  in DOM). Visually it is a compact popup only when pending or
  opened from the menu — never a fixed panel, never auto-opened
  by recovery.
  Controls include request, user-only approve/deny, and disarm.
  Never click `#physicalDot` to arm input yourself.
- Error popup `#error` / bad direct toast: visible at least
  10 seconds.
- Recovery HUD (menu Recovery row): bring-window-here, monitor switching, technical
  audit and workspace tools.

Before any physical action, read `#physicalConsentJson` and proceed
only if `physical_armed=true`, `physical_consent.status="approved"` and
`physical_consent.no_expiry=true`. If disarmed, stop and ask; never
re-arm it yourself.

## Mode 1 — Command / macro (preferred)

Open the command bar (dot menu Commands, or `Ctrl+K`), type one command, press Enter,
then read `#cmdResultJson`. The user's mouse never moves. Verbs are a
closed set, with dry-run, idempotency and undo.

```text
apps notepad
launch Notepad
windows
focus Notepad
open C:\path\to\file.txt
list C:\path\to\folder
read C:\path\to\file.txt
write C:\path\to\new.txt :: text
replace C:\path\to\file.txt :: old :: new
run pytest C:\path\to\project
script C:\path\to\project\tools\fix.py
status
suggest note
```

App names resolve against the installed-app catalog, in the system
language or English. A macro runs several verified steps in one call,
stopping on error:

```json
{"action":"macro","steps":[
 {"verb":"apps","args":{"query":"notepad"}},
 {"verb":"launch","args":{"app":"Notepad"}},
 {"verb":"windows","args":{}}]}
```

Use **Simulate (dry-run)** before doubtful writes or launches. `launch`
resolves the same catalog entry that `apps` reports: if `apps` says
`launchable=true`, `launch <name>` must work; on error, read the
candidates in the JSON instead of guessing names. Launch waits up
to 20 s for the window, matches process/title, and verifies an
already-open existing window as `matched_existing`; no window means
a declared slow or tray app (`launch_state`), never fake success.
A macro rechecks once before stopping on a late window.

## Mode 2 — Direct on the monitor

Click, double-click, right-click, drag and scroll directly on the
monitor image, then type: the server hit-tests the point and acts via
UI Automation patterns or targeted window messages. The user's mouse
never moves and the HUD stays closed. `F8` makes the next click a
right-click; `Esc` closes menus/recovery.

Honest limits: Start and shell/Explorer dropdowns may not respond to
invisible patterns; some Electron/XAML/game/canvas surfaces ignore
posted window messages; synthetic touch/pen is not used, because
legacy promotion can move the user's cursor (see
[RESEARCH-PEN-TOUCH-PROMOTION.md](RESEARCH-PEN-TOUCH-PROMOTION.md)).
Read the toast: element, role, strategies tried and observed effect.
If direct fails on a GUI surface, prefer a command or the app's config
file; use armed physical input only when needed.

Direct typing goes only to the window of the last direct click or an
explicit target. The browser, chat windows and the control page itself
are never typing targets.

## Mode 3 — Armed physical input

`START.bat` passes `--enable-physical-input-start`: on page load the
single dot is red (**armed, no expiry**) and stays that way until
the user disarms from the menu or closes the agent. This is for long tasks and GUI
surfaces that ignore UIA/posted messages, without re-approval every few
minutes.

1. Read `#physicalConsentJson`: `physical_armed=true`,
   `status=approved`, `source=startup-user-launch`, `no_expiry=true`,
   `disarmable_by_user=true`.
2. To set a target lock, `request_physical_input {reason,
   target_identity}` updates the reason/target **without disarming**.
   If input is disarmed instead, the same action creates a pending
   request that only the user can approve or deny.
3. A declared target must remain the foreground window: if it changes,
   consent is revoked, the action does not run and the cursor is
   restored.
4. Verify every effect on the stream/JSON. Discrete clicks restore the
   user's cursor position; report `mouse_restored`.
5. At the end of a task, disarming is optional if the user wants to
   continue; it is always available and immediate.

Physical typing requires an explicit locked target that is still in
the foreground — never the browser, a chat window or a shell. Text
landing in the wrong window is an incident: prevent it with the target
lock, verified chunks and abort-on-change.

Physical clicks: a single left click is recognised after 300 ms;
double-click is one atomic `double_click`; right/middle are atomic
`click` actions with the correct button; drag starts beyond 8 px;
scroll is physical. If the user disarms, right/double/drag/scroll are
refused and the user's mouse does not move.

## Complex GUI applications

Prefer, in order: `apps`/`launch`/`windows`/`focus` commands; the
app's configuration files, read and written with backup and readback
(close the app first if it rewrites its config on exit); direct or
semantic control actions; armed physical input only for dropdowns and
sliders that do not respond otherwise. State in advance what will
change and how it will be verified.

## Security and limits

- Loopback `127.0.0.1` plus token/cookie; no port is open to the
  internet. See [../SECURITY.md](../SECURITY.md).
- The whole PC is readable; writes are blocked in `C:\Windows`,
  Boot/EFI/Recovery and other critical folders, and registry changes
  are blocked.
- Deletions are rate-limited (one every 10 s; a burst locks the agent).
- Screen frames exist only in memory, never on disk.
- A true virtual monitor/mouse requires signed drivers or a separate
  session (VM/RDP/Sandbox); do not pretend one exists. See
  [RESEARCH-VIRTUAL-MOUSE.md](RESEARCH-VIRTUAL-MOUSE.md).
- Closing the agent's console window ends all control.

## Checklist before saying "done"

- [ ] Path used is stated (command / direct / armed physical).
- [ ] JSON/toast was read; `verified=true` or the effect was seen on
      the monitor.
- [ ] The user's mouse is unchanged, or physical input was armed with
      consent and the cursor was restored.
- [ ] Written files were read back (readback/SHA); no blind overwrites.
- [ ] Physical-input state was read from the DOM; disarmed only if the
      user wanted that.
- [ ] Errors are reported exactly, with no silent workarounds.
