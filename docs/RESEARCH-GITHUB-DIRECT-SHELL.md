# GitHub survey: Start and Explorer dropdowns without moving the mouse

Context: direct clicks worked on Electron/web-like chat controls and
Explorer folders; Start and Explorer dropdowns had no effect, and the
Start toast showed element `Pane` with method `postmessage-mouse` and
the user's mouse unmoved. Binding rule: the normal path uses no HUD, no
`SendInput` and no movement of the user's mouse; HUD/physical input is
explicit recovery/consent only.

## Short verdict

No verified source contains a mature project demonstrating reliably
that, on current Windows 11, `StartButton.Toggle()`/`Invoke()` opens
Start and Explorer dropdowns without a mouse. General computer-use
projects almost always fall back to coordinates plus the real mouse.
Projects that stay mouse-free use UIA patterns and accept that some
shell/custom controls do not respond.

The implementable path has three invisible layers:

1. **Targeted, verified UIA**: Start searched as an
   `AutomationId=StartButton` descendant of the correct monitor's
   taskbar; Explorer dropdowns with ExpandCollapse **before** Invoke;
   before/after state mandatory. See
   [RESEARCH-DIRECT-SHELL-DROPDOWN.md](RESEARCH-DIRECT-SHELL-DROPDOWN.md).
2. **`SC_TASKLIST` to the right recipient**: historical
   Open-Shell/Classic Shell code sends `WM_SYSCOMMAND/SC_TASKLIST` to
   **Progman** (`g_ProgWin`), not necessarily to `Shell_TrayWnd`.
   Sending it to the tray is a possible no-op cause. Try Progman first,
   then foreground/tray, always verifying open/close. See
   [RESEARCH-START-COMMAND.md](RESEARCH-START-COMMAND.md).
3. **Synthetic touch/pen pointer — investigated, then banned.** A
   separate pointer channel (`CreateSyntheticPointerDevice` +
   `InjectSyntheticPointerInput`, legacy fallback
   `InitializeTouchInjection` + `InjectTouchInput`) is used by real
   projects to act without taking the user's cursor. Field evidence
   later showed legacy promotion moving the user's cursor on the shell
   while the click still failed, so touch/pen is not used in the normal
   or shell path. See
   [RESEARCH-PEN-TOUCH-PROMOTION.md](RESEARCH-PEN-TOUCH-PROMOTION.md).

`SendInput` remains consented physical input only. `PostMessage`
remains a weak strategy: useful in Win32/Electron, ignorable by XAML
surfaces.

## Project table: mechanism and mouse

| Project/source | Mechanism | Moves user's mouse? | Start/dropdowns proven? | Reuse here |
|---|---|---:|---|---|
| Microsoft `winappCli` | UIA patterns by default; `click/hover/drag` mouse simulation; `touch/pen` synthetic pointer; `send-keys` SendInput | Patterns no; click yes; touch/pen separate channel | Does not claim shell Start | **Best model**: separate pattern / touch-pen / mouse verbs; explicit errors `no_target`, `foreground_not_target`, `no_interactive_desktop`; touch prefers the synthetic device with legacy fallback |
| `meiiie/neko-core` | UIA patterns; touch injection `inject.ps1 tap\|dbltap\|stroke`; legacy SendInput separate | Touch no, declared verified in Paint with a parked cursor | No Start claim | Practical proof of touch without driver/admin on Windows 11 Home; honest limits: visible/topmost target, legacy mouse-only apps may ignore it |
| ScreenTracker | Touch injection for Explorer drag-and-drop | No, touch channel | Explorer drag yes, dropdowns no | Confirms shell/Explorer recognises touch where SendInput/SetCursorPos failed |
| DeskUse | UIA Value/Invoke before mouse; Set-of-Mark/OCR | Many actions no; fallback can move it | No Start/dropdowns | UIA-first; very recent project, do not copy it |
| Sensrey windows-computer-use-pro | `UiaAction` invoke/set_value/toggle/select/expand/collapse/focus; Win32 `BM_CLICK`; isolated STA | Declared 0 px | No Start/dropdowns | Correct pattern set; young project: take ideas, not a dependency |
| FlaUI / FlaUI-MCP | UIA2/UIA3 wrappers; Invoke/Toggle/ExpandCollapse patterns; FlaUI `Mouse/Keyboard` fallback | Patterns no; fallback yes | No shell Start | Pattern-first architecture plus a dedicated STA for blocking COM calls |
| pywinauto | UIA backend: `click()` pattern/SendMessage per control; `click_input()` real input | `click_input` yes | No | Naming/diagnostics distinction worth copying: never call something a "click" if it moves the mouse |
| WinAppDriver / Appium Windows | WebDriver/UIA + gestures | Gestures/scroll can use real input | Not reliably | Do not adopt: heavy stack, historical driver |
| AutoHotkey | `Click/Send` real input; custom `SendMessage` possible | Click/Send yes; SendMessage no | Only `SC_TASKLIST` snippets | Message reference only, not a runtime |
| Classic Windows-MCP | Coordinates, `SetCursorPos` + `mouse_event`/SendInput in many implementations | Yes | No, not mouse-free | Exclude from the normal path |
| OpenAdapt, UI-TARS, OSWorld | Coordinate actions, pyautogui-style | Yes | No | Exclude: pixel model + physical mouse |
| nut.js/libnut, RobotGo, PyAutoGUI | Real move/click/drag | Yes | No | Exclude from the normal path |
| Open-Shell/Classic Shell | Explorer hook + `PostMessage(g_ProgWin, WM_SYSCOMMAND, SC_TASKLIST, 'WSMM')` for the Windows menu | No | Historical shell Start, no current-Windows-11 guarantee | **Correct the `SC_TASKLIST` target**: Progman before tray; do not copy Explorer hooks/injection |

Main sources:

- Microsoft winappCli, pattern/touch/pen/mouse distinction and
  interactive-desktop requirements: <https://github.com/microsoft/winappCli/blob/main/docs/ui-automation.md>
- neko-core, verified touch injection and limits:
  <https://github.com/meiiie/neko-core/blob/HEAD/skills/computer-use/SKILL.md>
- ScreenTracker, touch-drag Explorer fix:
  <https://github.com/efecancngz/screentracker/blob/HEAD/docs/superpowers/specs/2026-08-19-touch-injection-drag-fix-design.md>
- DeskUse, UIA-first: <https://github.com/huuufu/deskuse>
- Sensrey, declared zero-mouse `UiaAction`:
  <https://github.com/Sensrey/windows-computer-use-pro>
- FlaUI-MCP pattern-first design:
  <https://github.com/ckir/flauimcp/blob/HEAD/docs/superpowers/specs/2026-06-25-flaui-mcp-server-design.md>
- Open-Shell via the win711 fork, `SC_TASKLIST` to Progman:
  <https://git.goclaw.org/roelfdiedericks/win711/raw/commit/0699753474a1b42b71bdb35b75bdd9fe76222f2b/win711-shell/Src/StartMenu/StartMenuDLL/StartMenuDLL.cpp>

## StartButton: verified and unverified

Verified:

- On Windows 11, Start can sit under `Shell_TrayWnd`, inside
  `Windows.UI.Input.InputSite.WindowClass` and
  `Taskbar.TaskbarFrameAutomationPeer`, with `AutomationId="StartButton"`,
  name "Start", ControlType Button. Descendant search anchored to the
  taskbar/monitor is required: multiple monitors can produce multiple
  matches. Source: <https://learn.microsoft.com/en-us/answers/questions/5974006/windows-11-ui-automation-reliable-way-to-locate-an>
- NVDA reports Windows 11 Start as a UIA toggle button, with possible
  coexistence/confusion with an IAccessible object:
  <https://github.com/nvaccess/nvda/issues/13717>

Not verified:

- No GitHub code was found that reproducibly demonstrates, on a current
  build: find `StartButton`, call Toggle/Invoke, Start opens, mouse
  stationary. Toggle/Invoke therefore remain strategies to try with
  effect verification, not a guaranteed solution.
- `IAccessible::accDoDefaultAction` / LegacyIAccessible can run the
  primary action only if an underlying MSAA provider exists; for native
  UIA controls it can be absent or a no-op. Intermediate strategy, never
  proof of success.

Consequence: if hit-testing returns `Pane` at the Start point, the
problem is **element resolution** first, not the pattern. Targeted
search in the selected monitor's tray subtree is mandatory; if it finds
`StartButton`, try ExpandCollapse/Toggle/Legacy/Invoke with state/menu
checked before and after.

## Explorer dropdowns: Expand first, separate popup

For ComboBox, DropDownButton, SplitButton and MenuItem with children,
"open the dropdown" is ExpandCollapse, not Invoke. Invoke on a
SplitButton runs the default action; on the wrong child it may open
nothing. Microsoft winappCli exposes explicit `expand/collapse`,
`toggle`, `invoke` and `select` actions: a generic automatic order is
not enough for dropdowns; the choice must be semantic, by type.

Implementable rule:

- ComboBox, SplitButton, MenuItem with children, DropDownButton or any
  element/ancestor exposing ExpandCollapse: **Expand/Collapse first**,
  verifying `ExpandCollapseState` or popup appearance.
- Leaf MenuItem: Invoke/SelectionItem.
- Checkable/toggle: Toggle with state verification.
- The popup can be a separate/owned XAML window: after Expand, re-scan
  the popup/Explorer process specifically; do not reuse old coordinates.
- `PostMessage` only afterwards, declared weak. (Touch tap was the
  originally proposed fallback and is now banned; see above.)

## Synthetic touch/pen pointer: why it was rejected

Microsoft documents two unpackaged Win32 surfaces:

- Legacy touch: `InitializeTouchInjection` before `InjectTouchInput`;
  screen coordinates within the desktop; flag sequences
  `INRANGE|INCONTACT|DOWN`, `INRANGE|INCONTACT|UPDATE`,
  `INRANGE|UP` / `UP`.
  <https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-injecttouchinput>
- Modern synthetic pointer: `CreateSyntheticPointerDevice` /
  `CreateSyntheticPointerDevice2` + `InjectSyntheticPointerInput`, types
  `PT_TOUCH`, `PT_PEN` and, on Windows 11, `PT_TOUCHPAD` with variant 2.
  Pen count must be 1.
  <https://learn.microsoft.com/en-us/windows/win32/input-precisiontouchpad/createsyntheticpointerdevice2>

Do not confuse these with WinRT
`Windows.UI.Input.Preview.Injection.InputInjector`, which requires the
restricted `inputInjectionBrokered` capability.

Project evidence in favour: neko-core declares drawing in Paint via
touch injection with the real cursor parked and unmoved, no
driver/admin, on Windows 11 Home; winappCli synthesises touch/pen,
preferring the synthetic-pointer device with legacy fallback and
returning real Win32 errors instead of fake success; ScreenTracker's
touch-injection spike completed Explorer drag-and-drop where
SendInput/SetCursorPos failed.

The decisive caveat: `DefWindowProc` turns unhandled pointer messages
into mouse activity, so a non-`WM_POINTER`-aware app can make the mouse
jump to the touch point
(<https://devblogs.microsoft.com/oldnewthing/20210728-00/?p=105487>).
"Touch never moves the mouse" is therefore false in general — and field
evidence on the shell confirmed promotion with a moved cursor and no
opened Start. Touch/pen is banned from the normal and shell paths; see
[RESEARCH-PEN-TOUCH-PROMOTION.md](RESEARCH-PEN-TOUCH-PROMOTION.md).

Other limits noted during the survey: touch tap does not cover hover,
wheel or classic right-click; the target must be visible and topmost at
the point; coordinates must be real virtual-desktop coordinates with
DPI awareness consistent across stream/UIA; init/inject errors must be
reported with Win32 codes, never as success from a TRUE return alone.

## SC_TASKLIST: recipient matters

Open-Shell/Classic Shell code opens the Windows menu with
`PostMessage(g_ProgWin, WM_SYSCOMMAND, SC_TASKLIST, 'WSMM')`, where
`g_ProgWin` is Progman. Other historical snippets use
`SendMessage(Progman, WM_SYSCOMMAND, SC_TASKLIST, 0)` or the
desktop/foreground. Sending `SC_TASKLIST` to `Shell_TrayWnd` is not the
main historical target.

Recommended Start strategy, separate and diagnostic:

1. `PostMessage(Progman, WM_SYSCOMMAND, SC_TASKLIST, 0)`, verifying
   Start open/close within a short timeout.
2. lParam variants (`'WSMM'`/`'WSMK'`) as declared diagnostics; do not
   assume they are required on the stock shell.
3. `SendMessageTimeout` to foreground/tray only with a timeout and
   verification; never block the agent.
4. Record handle, class, lParam, verification outcome and cursor
   before/after.

Do not copy Open-Shell/win711 Explorer hooks, DLL injection or IAT
hooks: fragile, invasive and out of policy.

## Direct left-click order

1. UIA/Win32 hit-test at the point, with ancestors and monitor.
2. Taskbar/Start point or tray `Pane` hit: targeted `StartButton`
   search in the selected monitor's taskbar subtree. Patterns:
   ExpandCollapse → Toggle → Legacy → Invoke, verifying state/menu
   after each; stop at the first real effect.
3. Dropdown/menu/split/combo: ExpandCollapse first on the correct
   element or ancestor, verifying state/popup; then Toggle/Legacy/
   Invoke/SelectionItem by type.
4. Start only: `SC_TASKLIST` to Progman, then diagnostic variants.
5. Targeted `PostMessage` mouse as the last, weak strategy, with
   `WM_MOUSEMOVE` + down/up and re-probe; never declare success from
   queueing alone when observable state does not change.
6. A `direct_no_effect` error with a complete toast if nothing changes.
   No automatic `SendInput`, no HUD as the primary path.

Every direct click declares, compactly: method, role/name/
automation_id/class, point → absolute coordinates, strategies tried,
observed effect (state/menu/none) and whether the user's mouse moved.
For Start it also declares whether `StartButton` was found and which
`SC_TASKLIST` target was used.

## Honest conclusion

The solution is not "another Invoke". It is: targeted StartButton
resolution + the right semantic pattern + effect verification +
`SC_TASKLIST` to Progman, with command/macro as the working path and
consented physical input for surfaces that ignore everything invisible.
Until Start/dropdowns are proven on real Windows hardware with a
measured stationary cursor, no stronger claim is made.
