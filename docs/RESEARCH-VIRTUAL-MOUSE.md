# Virtual mouse, keyboard and monitor research

Primary Microsoft sources only (Microsoft Learn / Windows Driver Docs).
Operational conclusion: without signed drivers or a separate session,
there is no second cursor, focus or monitor in the same Windows desktop
session. The product therefore implements semantic UIA input without a
mouse when patterns exist, a virtual cursor overlay on the page, and
background workspace/jobs — and declares the rest honestly.

## True virtual monitor: Indirect Display Driver (IDD/IddCx)

- IDD is the user-mode (UMDF) model for monitors not connected to a
  traditional GPU; declared scenarios are remote display and virtual
  monitors/virtual desktops. The driver creates the adapter, reports
  connect/disconnect and modes, handles the hardware cursor and
  processes the desktop image. It runs in Session 0 with no kernel-mode
  components, but it is still a driver to build with the WDK and to
  sign/distribute.
  https://learn.microsoft.com/is-is/windows-hardware/drivers/display/indirect-display-driver-model-overview
- Official sample:
  https://learn.microsoft.com/en-us/samples/microsoft/windows-driver-samples/indirect-display-driver-sample/
- Building IddCx drivers:
  https://learn.microsoft.com/en-us/windows-hardware/drivers/display/building-iddcx1.4-drivers

## True separate mouse/keyboard: signed virtual HID

- `VhfCreate` creates a virtual HID device from a KMDF HID source
  driver.
  https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/vhf/nf-vhf-vhfcreate
- Since Windows 10 1607, new kernel-mode drivers must be Microsoft
  signed (Hardware Certification or Attestation) to load.
  https://learn.microsoft.com/en-us/windows-hardware/drivers/install/kernel-mode-code-signing-requirements--windows-vista-and-later-

## SendInput and session limits

- `SendInput` synthesises keys/mouse in the current session: one cursor
  and one focus/foreground. UIPI and secure desktops (UAC/Winlogon) are
  out of reach for a normal app.
- `BlockInput` blocks physical input while the calling thread can still
  use `SendInput`: it is not a second cursor and would disturb the
  user.
  https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-blockinput

## UI Automation without a mouse

- `AutomationElement.SetFocus`, InvokePattern (single action) and
  ValuePattern (editable string value, per control) allow semantic
  actions without moving the user's cursor, when the control exposes
  the patterns. Password/read-only fields must be refused.
  https://learn.microsoft.com/en-us/dotnet/api/system.windows.automation.automationelement
  https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-controlpattern-ids

## Capture: WGC and Desktop Duplication do not create separate input

- Windows Graphics Capture `CreateForMonitor(HMONITOR)` (Windows 10
  1903+) and `IsCursorCaptureEnabled` (2004+) capture an existing
  monitor, including/excluding the cursor.
  https://learn.microsoft.com/en-us/windows/win32/api/windows.graphics.capture.interop/nf-windows-graphics-capture-interop-igraphicscaptureiteminterop-createformonitor
  https://learn.microsoft.com/en-us/uwp/api/windows.graphics.capture.graphicscapturesession.iscursorcaptureenabled?view=winrt-28000
- DXGI Desktop Duplication (`DuplicateOutput`, `AcquireNextFrame`,
  dirty/move rects, pointer shape) captures an existing output.
  https://learn.microsoft.com/en-us/windows/win32/direct3ddxgi/dxgi-1-2-improvements

## Virtual desktops, Sandbox, VM and RDP

- `IVirtualDesktopManager` documents reading
  (`IsWindowOnCurrentVirtualDesktop`, `GetWindowDesktopId`); no public
  Task View creation/switch API was found. Win32 desktops
  (`CreateDesktop`/`SwitchDesktop`) change the visible desktop and
  receive user input: they disturb the session rather than providing a
  quiet offscreen workspace.
  https://learn.microsoft.com/en-us/windows/win32/api/shobjidl_core/nf-shobjidl_core-ivirtualdesktopmanager-iswindowoncurrentvirtualdesktop
  https://learn.microsoft.com/en-us/windows/win32/api/shobjidl_core/nf-shobjidl_core-ivirtualdesktopmanager-getwindowdesktopid
  https://Learn.microsoft.com/en-us/windows/win32/winstation/window-station-and-desktop-functions
- Windows Sandbox is an isolated, disposable desktop (separate
  hypervisor/kernel, state deleted on close, one instance,
  Pro/Enterprise/Education editions): a true separate session, not a
  monitor in the current session.
  https://learn.microsoft.com/en-us/windows/security/application-security/application-isolation/windows-sandbox
  https://learn.microsoft.com/en-us/windows/security/application-security/application-isolation/windows-sandbox/windows-sandbox-install

## Implemented without drivers

- A virtual assistant cursor overlay on the page, distinct from the
  Windows cursor, with semantic-vs-physical input state.
- `semantic_invoke`, `semantic_set_value` (ValuePattern.SetValue,
  password/read-only refused, value verified) and `semantic_focus`
  (SetFocus), all with `mouse_used=false` and no silent fallback to
  keyboard/clipboard.
- `background_window` minimise/restore without `SetForegroundWindow`;
  `virtual_workspace` declares `virtual_monitor=false` and
  `virtual_hid=false`, with the driver/VM/RDP/Sandbox requirements.
- Background jobs that persist on the page for slow work without
  stealing focus.
