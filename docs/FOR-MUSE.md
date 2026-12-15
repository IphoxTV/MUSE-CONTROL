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
8. Tab closed / session lost is recoverable, not a dead end (v75):
   reopening `http://127.0.0.1:47831/` uses the 30-day session;
   without one you get a recovery page naming the reason
   (`missing_session` / `stale_session` / `bad_bootstrap_token`).
   Tell the user to run `START.bat` again — it reopens the tab
   authenticated even if the agent is already running — or to paste
   the console bootstrap address into the recovery form. Always
   `127.0.0.1`, never `localhost` (per-address cookie; navigation
   redirects to canonical). API 401/403 responses carry
   `session_recovery` steps: follow them, do not retry blindly and
   do not declare control lost while `/api/health` answers.
9. Mosaic view by default (v77-A): the monitor shows **all
   screens** (`monitor=all`, alias `mosaic`/`mosaico` everywhere:
   CLI, `switch_monitor`, stream, command args). Coordinates are
   global virtual-screen pixels: `absolute = view_origin + view_xy`
   (origin can be negative), and every point action reports
   `point_mapping` with the monitor that actually contains the
   point. A point in the mosaic dead zone (inside the virtual
   bounding box but on no screen) is refused before any input.
   Labels/bounds of every screen are in the DOM
   (`#monitorMosaicJson`, `#pointMappingJson`), never as a fixed
   overlay. Switch to a single screen only when you mean it;
   `mosaic`/`monitor` command verbs list/switch views. Note the
   control page itself is inside the mosaic (semantic self-scan
   stays excluded); switch to a single screen to avoid the mirror.
10. Read before act (v77-A): before GUI actions/commands that must
   land on a known screen state, declare `expected_text` and/or
   `expected_window` (or `read_before_act:true` /
   `require_stable_frame:true`). The server first reads a semantic
   snapshot (UIA elements/windows with bounds and owner monitor),
   requires two consecutive frames with identical hash (stable
   frame), and runs OCR only if a real engine is available
   (tesseract on PATH, frame via stdin, never on disk; otherwise
   OCR is declared unavailable in the snapshot). If it cannot
   read or the expected text/window is absent: **STOP**. Frame
   stability tolerates cursor/clock/caret/small animation (exact or
   near-identical pixels, metrics declared); zoom may enter on a
   semantically verified target while the wider frame animates
   (`animated_frame_tolerated:true`): — 409 `read_before_act_*`,
   `executed=false`, snapshot attached, no input sent. Never
   work around that stop with blind clicks; re-read with the
   `read_snapshot` action/verb, fix the expectation or the view,
   then retry. The successful report rides in the result as
   `read_before_act`.
11. Mosaic + momentary lens (v81): default view is both/all
   monitors together (`monitor=all`, alias `mosaic`). The top-right
   dot always has the monitor choice: one monitor only or all
   together. When text is too small, use the one simple command
   `zoom <visible text>`; on the page the determined gesture is
   `Shift+click`. The lens is native-pixel and only for that click:
   dezoom by the next click, Esc, or Shift+click again restores the
   **exact previous view** (`returned_to_previous_view:true`): a
   chosen single monitor returns to that monitor
   (`return_view:"monitor:<n>"`, `returned_to_mosaic:false`), while
   the mosaic returns to the mosaic (`return_view:"mosaic"`). A
   pre-existing server crop is restored too. `zoom` alone uses the
   last lens/direct target, else the foreground window;
   `zoom click <visible text>` (or verb `zoom_click`, or `zoom`
   with `click:true`) semantic-invokes the same identity, re-reads
   to verify, then restores the previous view. Aliases: `lens`,
   `lente`, `lens_click`. Fill the local command box atomically in one set-value/paste block and verify its content; never type commands letter-by-letter. Never set coordinates or hunt HUD
   buttons/panels for this. Ambiguous, missing, offscreen or
   unreadable targets stop with no click and the previous view
   restored.
12. No automatic reload (v76): the page reconnects stream/state
   in place and never reloads itself. Refresh and extra tabs share
   the same authenticated session, server-selected monitor,
   physical ARMED state and exact locked target; a stale tab must
   not switch the shared screen. Do not press F5/Ctrl+R to recover:
   read status (`shared_session`, `active_tabs`,
   `selected_monitor`, `no_auto_reload`) and let in-place
   reconnect work.

## What the DOM exposes

- Monitor image `#screen` and direct-action toast `#directToast`.
- Mosaic descriptor `#monitorMosaic` (hidden): `#monitorMosaicLabels`
  and `#monitorMosaicJson` carry every screen's label/bounds in
  global coordinates, the virtual bounds and the mapping rule;
  `#pointMappingJson` carries the last point's view→absolute→monitor
  mapping; `#readBeforeActJson` carries the server read-before-act
  capability (incl. honest OCR availability).
- Single top-right dot `#controlDot` (red = physical armed, amber =
  request pending) opening one small ordered menu `#controlMenu`:
  `#dotMonitor` (one monitor or all together, always present),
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
read_snapshot
zoom Save
zoom click Save
mosaic
monitor 2
apps notepad
search notepad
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

Never type into Start/Search: the text is silently ignored there.
Use `search <query>` (catalog resolution, `launch=true` opens the
best match) or `launch <app>` instead. For a screenshot that must
show a specific window, pass its title/process to the `screenshot`
verb so it is brought foreground and verified first; a plain
monitor screenshot proves nothing about a buried window. Physical
typing verifies inner prompt focus with retry and aborts
(`keyboard_focus_lost`) instead of losing text.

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
