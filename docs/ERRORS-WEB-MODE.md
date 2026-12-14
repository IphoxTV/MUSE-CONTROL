# Web-mode errors and root fixes (v72)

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

## Verification

Simulation tests in `tests/test_v72_web_mode_errors.py` cover chunked
typing (no recursion), clamp geometry, exact window resolution,
focus/launch visibility, target restore rules, probe timeouts and
force-fresh screenshot plumbing. Real-PC verification still happens
only on the user's PC; local green tests are not a 9/10 claim.
