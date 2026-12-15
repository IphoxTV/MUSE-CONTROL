# Web-mode errors and root fixes (v81)

Field errors reported while an assistant used MUSE//CONTROL through the
browser page on the real PC, and the root fix for each. This file is the
record: every new web-mode stumble gets an entry here before it is
called fixed.

## 1. `RangeError: Maximum call stack size exceeded` while typing

- **Symptom:** first keystroke or paste with physical input armed at
  startup crashed the page script; nothing was typed.
- **Root cause:** `sendTypeText()` / `sendKeyCombo()` in `page.html`
  called themselves when `physicalArmed` was true instead of sending
  the `type` / `key` action — infinite recursion.
- **Fix:** iterative chunking (256 chars) in the page, physical mode
  sends `type`, direct mode sends `direct_type`; server `direct_type`
  re-verifies the exact target every 256 chars and caps text at
  20,000 chars. No recursion anywhere in the typing path.

## 2. Windows on Monitor 1 outside the visible area

- **Symptom:** a launched/focused window stayed mostly or entirely
  outside Monitor 1, so the stream showed nothing useful.
- **Root cause:** launch only moved *new* windows; an already-open
  window was verified but never moved. Focus never checked visibility.
- **Fix:** `clamp_window_rect_to_monitor()` (pure, tested) caps size to
  the monitor and clamps/centers position; launch moves matched
  windows (new or existing) to the target monitor; `focus` clamps
  first when the window is not fully visible on the selected monitor.

## 3. Wrong app opened/focused (e.g. Grok)

- **Symptom:** focusing by title substring could pick a browser/chat
  window whose title merely contained the query.
- **Root cause:** `_resolve_window()` used substring matching for both
  title and process.
- **Fix:** exact process (with/without `.exe`) and exact title or
  title starting with the query as a whole phrase; ambiguity still
  requires `native_handle`. Launch verification already required
  process/title scoring and keeps that contract.

## 4. Handoff waits and slow probes

- **Symptom:** status/UI probes could block the page for 8–12 s,
  making handoffs feel stuck.
- **Fix:** page probe timeouts reduced (status 4 s, UI tree 4.5 s),
  server UI-scan lock wait capped at 2 s with stale-cache declared
  instead of queueing. Coalescing/backoff behaviour is unchanged.

## 5. No direct Ctrl+V paste

- **Symptom:** Ctrl+V outside the keyboard field did nothing useful;
  paste only worked through the hidden field.
- **Fix:** Ctrl/Cmd+V is intercepted, reads the page clipboard when
  the browser allows it and types it in iterative chunks to the
  locked/direct target; fallback focuses the keyboard field so the
  native paste event supplies the text. The paste event itself also
  goes through the chunked path.

## 6. Keyboard target had to be re-locked after reload/handoff

- **Symptom:** after a page reload the explicit keyboard target was
  lost and had to be selected again.
- **Fix:** the locked target identity is persisted; after reload it is
  restored only if the exact saved hwnd + process + title +
  window_key is still present and not forbidden. The generic
  foreground is never auto-locked, and unlock clears persistence.

## 7. Stale cached screenshot

- **Symptom:** a screenshot/screen-info read could serve a cached
  frame from before the last action.
- **Fix:** `capture_screenshot()` is always force-fresh;
  `screen_info(force_fresh=True)` (HTTP `?force=1`) bypasses and
  clears the cached frame. Stream frames keep their declared
  freshness metadata.

## 8. Escape never reached the locked target (cmd)

- **Symptom:** with a locked keyboard target (cmd), Escape did not
  cancel/close anything in that window; closing with the X worked.
  A window opened on the other monitor also had to be brought to
  Monitor 1 manually.
- **Root cause:** page Escape always went to `dismiss_shell` when
  physical input was armed, never to the locked target. Focus/launch
  visibility is covered by entry 2 (clamp/move to selected monitor).
- **Fix:** when a keyboard target is locked and no shell popup is
  open, Escape is sent as a key to that exact locked target first;
  shell dismissal remains the path when no target is locked or a
  popup menu is open.

## 9. Studio Island: app limits vs MUSE//CONTROL

- **Windows outside Monitor 1 / snap:** MUSE//CONTROL responsibility
  is launch/focus/move visibility (entry 2 clamp). An app that
  restores its own saved geometry or snap layout on reopen can move
  itself again; that is app behaviour, re-clamped on next
  focus/launch through MUSE//CONTROL.
- **`gl_unavailable` / software rendering:** app/GPU environment
  limit (no usable OpenGL context in that session), not a
  MUSE//CONTROL input/capture failure. The monitor stream and
  input paths are independent of the app's GL context.
- **`os_clipboard` unknown while Windows clipboard works:** the
  app's own clipboard probe reporting `unknown` is not a clipboard
  failure; Windows clipboard verified working. Prefer the
  MUSE//CONTROL clipboard/paste path (entry 5) over the app probe.

## 10. AI convenience: fewer useless clicks

Semantic composites replace click-by-click driving: `batch`/`macro`
(steps in one call), `wait_for` (window condition, no polling
clicks), `snap` (visible on Monitor 1 + focus), `paste` (whole
block, 256-char chunks), `screenshot` (force-fresh), `launch_type`
(launch + wait_for + snap/focus + paste + verify screenshot).
Metrics: typical launch+focus+type+verify flow was ~8 interactions
(clicks/probes) across separate calls; now 1 call, 0 clicks
(`clicks_before_estimate`/`clicks_after` in the result).

## 11. `batch` / `ps` / `shell` out of contract (v73)

- **Symptom:** natural aliases `batch`, `ps`, `shell` were rejected
  as unknown/out-of-contract actions; `ps` as a command verb even
  meant "windows".
- **Fix:** one alias layer (`normalize_payload`) canonicalizes
  `batch`→`macro`, `ps`/`powershell`→`run_script` (PowerShell),
  `shell`/`cmd`→`run_script` (cmd), plus `write`/`search`/`paste`/
  `enter`, in actions, command verbs and macro/sequence steps.
  Contract summary declares `action_aliases`.

## 12. PowerShell WinError 2 (v73)

- **Symptom:** running PowerShell died `WinError 2` (file not found).
- **Root cause:** bare `powershell.exe` name, dependent on PATH/cwd.
- **Fix:** absolute resolver: System32/SysWOW64
  `WindowsPowerShell/v1.0/powershell.exe`, then PowerShell 7 homes,
  then PATH (`pwsh` included). Missing interpreter is an honest
  `powershell_missing` error, nothing executed.

## 13. `run_script` .ps1/.bat silent no-op (v73)

- **Fix:** inline `powershell`/`cmd`/`bat`/`bash`/`python` and file
  `.ps1`/`.bat`/`.cmd`/`.sh`/`.py` execute through a resolved
  interpreter with `executed:true` + interpreter in the result.
  No interpreter (e.g. `.bat` without cmd.exe) is an honest
  `cmd_missing`/`powershell_missing` error, never a fake success.
  `content`/`code`/`command` aliases feed the script text.

## 14. `search_text` regex ran 22 s (v73)

- **Root cause:** 30 s hard cap, deadline checked only on read
  files, whole-file regex surface.
- **Fix:** default budget 5 s, hard cap 8 s (`max_seconds` clamped),
  deadline checked every walked file and every 64 lines, regex is
  per-line streaming with 512 KB/file and 10,000-char/line caps
  (long lines skipped and declared), `regex`/`max_results` exposed
  in the contract. Truncation stays declared, totals stay honest.

## 15. Write with `content` produced a 0-byte file (v73)

- **Root cause:** only the `text` key was read; `{content: ...}`
  silently wrote empty.
- **Fix:** `content`/`body`/`data`/`code`/`command`/`script`
  canonicalize to `text` for write/run/paste/type; disagreeing
  aliases are a contract error, never a silent pick.

## 16. Enter with no locked target ignored (v73)

- **Root cause:** physical armed + no lock sent `key_down` without
  `target_identity`, rejected/ignored.
- **Fix:** non-printables (Enter first) go through `direct_key`;
  the server re-verifies the exact direct target. Never generic
  foreground, user mouse untouched. `action:"enter"` also works.

## 17. Empty `paste` + submit pasted nothing, Enter ignored (v73)

- **Fix:** empty text falls back to the Windows clipboard;
  `submit`/`enter:true` sends Enter after pasting (also when the
  clipboard was empty, so submit alone still submits). Empty paste
  without submit is an honest `paste_empty` error. Result declares
  `source`, `submitted`, `enter_sent`.

## 18. Locked prompt lost text: inner focus gone (v74)

- **Symptom:** keyboard target locked and window foreground, but
  typed text never landed in the prompt.
- **Root cause:** only the foreground window was verified; the
  inner focus/caret (`hwndFocus`) could be elsewhere or nowhere.
- **Fix:** `_keyboard_focus_probe` (GetGUIThreadInfo) +
  `_ensure_keyboard_focus` retry (re-activate exact window,
  AttachThreadInput + SetFocus child/root, re-probe, 3 attempts)
  before typing/keys and between type chunks. Still unverified =
  honest `keyboard_focus_lost` abort declaring `typed_chars`,
  zero further chars. Direct typing posts to the real focus
  child inside the locked root, re-resolved per chunk.

## 19. Alt+Z inserted a bare "z" (v74)

- **Symptom:** Alt+Z (APPLY/wrap toggle) typed the letter `z`.
- **Root causes:** physical modifiers sent as generic VK in
  separate SendInput batches; direct `WM_SYSKEYDOWN` used
  `lParam=1` (no scan code, no Alt context bit 29); the page
  could still fire `beforeinput insertText "z"` for the combo.
- **Fix:** physical modifier combos are one atomic SendInput
  batch (mods-down + main-down/up + mods-up) with real scan
  codes; direct key messages carry proper lParam (scan, context
  bit, previous/transition bits) and never post `WM_CHAR` with a
  modifier; the page suppresses the combo main-key insertText/
  input fallback for 300 ms. A shortcut is not text.

## 20. Start search text never received (v74)

- **Symptom:** typing into Windows Start/Search did nothing.
- **Root cause:** Start/Search is an XAML shell surface; posted
  `WM_CHAR`/direct typing is ignored, and it is a forbidden
  physical keyboard target, so the text silently vanished.
- **Fix:** direct typing to Start/Search/SearchHost is refused
  honestly (`start_search_use_command`, zero chars) and the
  command verb `search <query>` (aliases `start_search`,
  `find_app`) resolves the installed-app catalog instead;
  `search` with `launch=true` launches the best match. Never
  type into Start/Search.

## 21. Island window not foreground in Monitor 1 screenshot (v74)

- **Symptom:** app running (swap/readback OK) but the Monitor 1
  screenshot showed VS Code/chat covering the screen.
- **Root cause:** `screenshot` captured the monitor without
  bringing the target window foreground or verifying it.
- **Fix:** `screenshot` with `title`/`process`/`native_handle`/
  `bring_to_front` snaps the exact window to the monitor,
  activates with retry and verifies foreground by exact handle
  before capture; `verified`/`foreground_verified`/`window_visible_claim` are false
  when foreground is not proven. `snap`/`focus` use the same
  foreground proof; `launch_type` verify-screenshot brings its
  window forward first.

## 22. Tab closed: reopening 127.0.0.1:47831 lost control (v75)

- **Symptom:** control tab closed / no tab attached; reopening
  `http://127.0.0.1:47831/` gave an `invalid_request`-style dead
  end and control looked lost, even with the agent still running.
- **Root causes (session/token/origin, stacked):**
  1. Session cookie lived only 24 h (`Max-Age=86400`) while the
     token in `runtime/token.txt` is persistent: next-day reopen
     was unauthenticated.
  2. Bootstrap strips `?token=...` via redirect, so history only
     kept the bare address; the 401 page then asked (in Italian)
     for a token the user never sees, with no reason/next step.
  3. Cookies are per-address: a session set on `127.0.0.1` is
     invisible on `localhost`/`::1`, and vice versa (origin/host
     mismatch looked like a broken agent).
  4. Rerunning `START.bat` while the agent was alive died on
     port-in-use (exit 3) and reopened **nothing** — the natural
     recovery gesture was the one that failed.
  5. Stale cookie (older folder/agent, regenerated token),
     duplicated `token=` params (only the first was tried), one
     malformed unrelated cookie breaking `SimpleCookie` parsing,
     and bare 401/403 JSON with no recovery path all collapsed
     into the same opaque refusal.
- **Fix:** 30-day session cookie renewed on every page visit;
  `missing_session` vs `stale_session` vs `bad_bootstrap_token`
  distinguished; recovery page
  (English) states the agent is running, why the session failed,
  and the exact steps, and its form accepts the whole pasted
  bootstrap address or the bare token; `localhost`/`::1` page
  navigation redirects to canonical `127.0.0.1`; any matching
  duplicated token wins; cookie extraction ignores unrelated
  malformed cookies; stale cookie cleared, live session never
  destroyed by a bad paste; unauthenticated `GET /api/health`
  separates "agent down" from "session lost"; every 401/403/404
  carries `session_recovery` details (`reason`, `canonical_url`,
  `recovery_url`, `recovery_steps`) instead of a bare refusal.
  `START.bat` rerun probes the port holder: same-token agent =
  tab reopened authenticated, exit 0; different-token agent =
  recovery page (`stale_agent`) + close-old-console instruction;
  foreign program = declared, nothing claimed. Browser-open
  failure prints the bootstrap address instead of a traceback.
  Auth itself is **not** weakened: bare reopening without a valid
  session still requires the token/START gesture.

## 23. Tab disappeared / page reloaded itself; refresh and multi-tab lost state (v76)

- **Symptom:** the attached control tab disappeared or appeared to
  reload by itself; a manual refresh or a second tab could lose
  the screen/monitor, physical ARMED state or locked target, and
  tabs could fight over the selected monitor.
- **Root causes found:** no `location.reload`/meta-refresh existed,
  but reload shortcuts in local fields/panels (F5, Ctrl/Cmd+R,
  Alt+arrows), dropped files, stray anchors/form submits and
  download-error navigation could replace the document; repeated
  stream restarts for the same monitor looked like a reload; the
  first status let a stale saved monitor switch the shared server
  screen; physical consent was bound to one `client_id`; disarm /
  monitor change erased the exact target identity.
- **Fix:** **no automatic reload, ever.** Reconnect is in place
  (`reconnectInPlace`: stream + status + screen-info + state in
  the same document) on stream error/stall, tab visible, online
  and bfcache restore; same-monitor stream restarts are deduped.
  A capture-phase guard blocks reload shortcuts in local
  fields/panels (on the remote stage they go to the PC target),
  form submits, non-download anchors, file drops and mouse
  back/forward. Downloads use fetch+blob so an error response can
  never navigate the tab. There is deliberately **no
  `beforeunload` handler/prompt**: state persists on `pagehide`,
  manual refresh recovers it and the tab X closes at once.
- **Refresh / multi-tab recovery:** one shared authenticated
  session and one shared screen for every tab. The server
  selected monitor is authoritative on load/refresh (a stale tab
  never switches it); monitor/target changes propagate in place
  via `localStorage` shared state + `BroadcastChannel`; the
  shared `client_id` lives in localStorage with a per-load
  `tab_id`; physical consent belongs to the shared session (any
  tab sees/uses ARMED, disarm in any tab disarms all); disarm and
  monitor change preserve the exact target identity, re-verified
  before typing. Status/fast-state/heartbeat expose
  `shared_session`, `multi_tab`, `same_screen_all_tabs`,
  `no_auto_reload`, `reconnect_in_place`,
  `refresh_recovers_state`, `active_tabs` and `selected_monitor`.

## Verification

Simulation tests in `tests/test_v72_web_mode_errors.py`,
`tests/test_v73_web_mode_errors.py`,
`tests/test_v74_web_mode_errors.py` and
`tests/test_v75_recovery.py` and
`tests/test_v76_no_reload_multitab.py` cover chunked
typing (no recursion), clamp geometry, exact window resolution,
focus/launch visibility, target restore rules, probe timeouts and
force-fresh screenshot plumbing. Real-PC verification still happens
only on the user's PC; local green tests are not a 9/10 claim.

## 24. Mosaic readable for orientation, not small text (v78)

Field finding: all-screens mosaic lets the web engine see every
monitor, but downscaling makes small text unreadable before a click.
Root fix: one semantic lens command, `zoom <visible text>` /
`zoom click <visible text>`, with read-before-act built in. It
resolves element/window/last/foreground target without caller
coordinates or HUD controls, switches the stream to a native-pixel
crop, returns the crop, and only then semantic-invokes and re-reads
for `zoom click`. Ambiguous/missing/offscreen/unreadable = stop,
zero click. Covered by `tests/test_v78_lens_zoom.py`.

## 25. Lens must not replace the mosaic (v79)

Field correction: a persistent zoom/crop view is not the maximum;
the two monitors together are the working view. Root fix: mosaic
(`monitor=all`) stays default, the top-right dot always offers one
monitor or all together, and the lens is momentary only.
`Shift+click` on the mosaic opens a native crop around that point;
the next click (direct, physical, semantic or context menu), Esc,
or Shift+click again returns to the mosaic, including on click
error. The web command `zoom` / `zoom click <visible text>` keeps
working and also restores the mosaic (`transient_lens:true`,
`returned_to_mosaic:true`, `return_view:"mosaic"`); only an
explicit `keep_lens:true` holds the crop. No big panels.
Covered by `tests/test_v79_mosaic_lens_dot.py`.

## 26. Dezoom forced the mosaic instead of the previous view (v80)

Field correction: checking only “returned to mosaic” was not enough.
If the chosen view before the lens was one single monitor, click/Esc
dezoom must return to that exact monitor; only a previous mosaic
returns to the mosaic. Root fix: the server snapshots the exact
shared view (selected monitor plus any pre-existing capture region,
its bound monitor and client) before the lens borrows the target
screen, preserves that state through nested lens use, and restores
it on click, click error, Esc and Shift+click toggle. Results declare
`returned_to_previous_view:true`, `return_view:"monitor:<n>"` or
`"mosaic"`, and `returned_to_mosaic` is true only for a previous
mosaic. The page applies the server-restored state and uses its local
remembered state only as a failure fallback, never a hard-coded
mosaic. Covered by `tests/test_v80_dezoom_previous_view.py` and the
local E2E for both single-monitor and mosaic dezoom.

## 27. Real v80 audit/zoom false blocks (v81)

Real-PC v80 trial: audit declared Start ambiguous in `monitor=all`
because two taskbars legitimately expose one Start per monitor;
`read_snapshot.frame_stable=false` blocked zoom on animated frames;
the dot selector truncated "All together (mosaic)"; OCR unavailable
was declared. Root fixes: audit resolves Start per monitor in mosaic
view and only calls same-monitor distinct bounds ambiguous; frame
stability is exact-hash OR near-identical downsampled pixels
(cursor/clock/caret/small animation tolerated with declared metrics);
zoom enters when the semantic target is verified even if the wider
frame keeps animating (`animated_frame_tolerated:true`), while missing
or ambiguous targets still stop; OCR unavailable is a declared note,
not unreadable when UIA/windows are readable; dot menu/selector are
wide enough for the full label. Covered by
`tests/test_v81_real_v80_fixes.py` and local E2E.

Command-box follow-up in the same real trial: filling commands
letter-by-letter is not acceptable. Local command/editor fields now
use one atomic set-value or paste block (`setFieldValueAtomic` /
`insertFieldBlockAtomic`, exposed as `museControlSetCommand`), dispatch
one input/change, and read back `valueVerified` immediately; no
simulated typing in local fields.
