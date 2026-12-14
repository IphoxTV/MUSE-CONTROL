# Pen vs. touch: mouse promotion

Field evidence: a touch tap on Start moved the user's cursor (legacy
promotion) and Start did not open; the touch error also aborted the
strategy chain before `SC_TASKLIST` to Progman could run. In short: the
mouse moved, but the click did not land.

## Research

- Microsoft/Raymond Chen: `DefWindowProc` turns unhandled `WM_POINTER`
  messages into equivalent mouse activity (DOWN→BUTTONDOWN,
  UPDATE→MOUSEMOVE, UP→BUTTONUP). To avoid movement, the target app
  must be `WM_POINTER`-aware and not delegate to `DefWindowProc`. This
  applies to pointers in general, not only touch: pen is also
  `PT_PEN`/`WM_POINTER`.
  <https://devblogs.microsoft.com/oldnewthing/20210728-00/?p=105487>
- `CreateSyntheticPointerDevice2` supports `PT_TOUCH`, `PT_PEN` and
  `PT_TOUCHPAD`; for pen, maxCount=1. There is no documented guarantee
  that pen will not move the system cursor on shell/legacy surfaces.
  <https://learn.microsoft.com/en-us/windows/win32/input-precisiontouchpad/createsyntheticpointerdevice2>
- Pointer Device Input Stack: `InjectSyntheticPointerInput` simulates
  pen or touch; it is a distinct channel, but delivery/promotion depend
  on the target surface.
  <https://learn.microsoft.com/en-us/windows/win32/input_pointerdevice/functions>

## Decision

- Touch and pen are banned from the normal path, in particular the
  shell. No surface is currently proven non-shell with a stationary
  cursor, so the allowlist is empty.
- Start order: targeted UIA Toggle→Expand→Legacy→Invoke →
  `SC_TASKLIST` to Progman → posted message to the tray child →
  `SC_TASKLIST` to the tray. See
  [RESEARCH-START-COMMAND.md](RESEARCH-START-COMMAND.md).
- One strategy's error does not abort the following strategies;
  diagnostics cover targeted UIA presence/pattern/outcome, `SC_TASKLIST`
  outcome and foreground/menu detection before/after.
- If a future tap on a proven surface is promoted to mouse input, the
  cursor is restored immediately with `SetCursorPos` to the original
  position, the restore is verified, and the failure is declared with
  `cursor_moved=True` and an explicit `cursor_restored`.
- Never `SendInput`, the user's mouse or the HUD as the primary path;
  physical input is the consented path described in
  [FOR-MUSE.md](FOR-MUSE.md).
