# Start research and the command/macro pivot

Field evidence: the invisible Start strategies were exhausted, the
mouse was not used, Start was not verified open and Explorer stayed in
the foreground. Start does open, with problems — but it is not the
working path. Working through commands is.

## Exact parameters found

- Open-Shell/Classic Shell: `PostMessage(g_ProgWin, WM_SYSCOMMAND,
  SC_TASKLIST, 'WSMM')` for the Windows Start menu from mouse, `'WSMK'`
  for keyboard, `'CSM'` for classic. MSVC multichar constants:
  WSMM=`0x57534D4D`, WSMK=`0x57534D4B`. Using lParam `0` can be a no-op.
  Source:
  https://git.goclaw.org/roelfdiedericks/win711/raw/commit/0699753474a1b42b71bdb35b75bdd9fe76222f2b/win711-shell/Src/StartMenu/StartMenuDLL/StartMenuDLL.cpp
- Windows 11 StartButton sits under Shell_TrayWnd > InputSite >
  TaskbarFrameAutomationPeer, AutomationId `StartButton`; search
  Descendants anchored to the tray/monitor:
  https://learn.microsoft.com/en-us/answers/questions/5974006/windows-11-ui-automation-reliable-way-to-locate-an
- Detection: the foreground can show CoreWindow/Search, many CoreWindow
  windows exist, and the StartMenuExperienceHost can be cloaked during
  animation. The detector therefore checks the foreground Start host
  even when cloaked, visible/not-cloaked state, and a UIA Toggle/Expand
  probe after each strategy, as an anti-double-toggle guard.
- Shell COM `IShellDispatch` has no open-Start method:
  https://learn.microsoft.com/en-us/windows/win32/shell/ishelldispatch
- IAccessible `accDoDefaultAction` is already covered by the UIA
  LegacyIAccessible `DoDefaultAction`; an MSAA provider may be absent or
  a no-op on XAML.
- Win key: posting `WM_KEYDOWN/UP` to Progman is weak; keyboard-only
  `SendInput` with VK_LWIN / Ctrl+Esc is a real shell channel with no
  mouse events. Microsoft `SendInput` Win+D example:
  https://learn.microsoft.com/pl-pl/windows/win32/api/winuser/nf-winuser-sendinput

## Start strategy order

UIA Toggle/Expand/Legacy/Invoke → `SC_TASKLIST` to Progman
(WSMM/WSMK/0) → posted message to the tray → `SC_TASKLIST` to the tray
(WSMM/0) → Win/Ctrl+Esc posted to Progman → keyboard-only `SendInput`
LWin/Ctrl+Esc. Per-strategy diagnostics: lParam, target, foreground
activation, detector and UIA probe state. The mouse is never used and
touch is banned (see
[RESEARCH-PEN-TOUCH-PROMOTION.md](RESEARCH-PEN-TOUCH-PROMOTION.md)).

## Main pivot: command/macro API

Start is no longer the working path. The `command`, `macro` and
`command_catalog` actions expose closed verbs: apps, launch, open,
list, read, write, replace, run, script, windows, focus, move, window,
status, wait, catalog and suggest. One macro call executes a sequence
with stop-on-error, verified results, SHA readback for writes and
matching-window verification for launches. The command bar (⌘, outside
the HUD) accepts e.g. `apps notepad`, `launch Notepad`,
`open C:\path\to\file.txt`, `windows`, `status`; see
[COMMAND-AUDIT.md](COMMAND-AUDIT.md) for the design audit and
[FOR-MUSE.md](FOR-MUSE.md) for operation.

The direct monitor remains the primary visual path, the HUD is
recovery-only and the user's mouse stays still. There is no free
shell: `run` is closed project commands, `script` uses the existing
scripts gate, and the system-folder/registry policy is unchanged.
