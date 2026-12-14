# Similar projects and official APIs — research

Primary/official sources only: official GitHub repositories, project
documentation, Microsoft Learn, pywinauto/FlaUI/Accessibility Insights.
Where a feature was not documented on the pages consulted it is marked
ND (not documented), not inferred. Source facts and operational
inferences are kept separate.

## Short verdict

The base architecture is right: one local agent on loopback, the browser
as client, no relay/VPS/account. The probable errors are not in the
model but in three places where mature projects are stricter:

1. **Input**: absolute multi-monitor coordinates, DPI awareness, atomic
   `SendInput` sequences with return-value verification. The prime
   suspect for ineffective right-click/Esc/keyboard and stuck Start.
2. **Shell semantics**: UIA is not a fixed tree; context menus can be
   desktop children, Windows 11 Start has no stable public UIA
   specification, and a cache is a snapshot. Polling, offscreen filters
   and per-process scope explain missing Start/MenuItem entries.
3. **Hand-written COM interop** (DXGI ctypes, WASAPI): vtable, signatures,
   ownership and threading must be checked against the SDK headers;
   repeated AccessViolation is the classic symptom of a
   signature/vtable/marshalling error, not of "Windows not cooperating".

## Project table

| Project | Architecture (official source) | What to learn | What not to copy |
|---|---|---|---|
| noVNC + websockify | JS/HTML VNC client in the browser, multiple RFB encodings, WebSocket; websockify (Python) proxies WebSocket↔TCP and serves statics on the same port; multiple VNC auth, wss, token selects preconfigured targets, explicit localhost binding. Capture delegated to an external VNC server. | Client/transport/source separation; local cursor, Unicode clipboard, scaling/clipping, capability negotiation; token → preconfigured target, never arbitrary host/port from the browser. | Separate VNC server + proxy and the RFB protocol: the Python agent can serve everything directly with its own limited, validatable protocol. |
| Apache Guacamole | Native guacd with RDP/VNC plugins translates to the Guacamole protocol; JS client, HTTP/WebSocket tunnel, PNG/JPEG/WebP images, layer/buffer/copy-rectangle/cache; auth in the webapp before the tunnel; webapp↔guacd unencrypted by default. | Auth before creating the control channel; incremental rendering (rectangles, copy/scroll, cache) instead of full frames; version/capability/DPI handshake; read-only session. | Java/servlet stack + daemon + plugins: disproportionate for a local agent. Insecure defaults between components. |
| RustDesk | Native Rust/Flutter client; libs/scrap capture+codec, libs/enigo per-platform input; separate audio/clipboard/input/video services; rendezvous hbbs, hole punching, relay hbbr; self-hosting. Multi-monitor ND on the pages consulted. | Modularity: a clipboard/audio block must not block control; explicit transport fallback. | ID server, rendezvous, relay, accounts, P2P: irrelevant and risky on loopback. |
| Sunshine / Moonlight | C++ host: on Windows, DXGI Desktop Duplication and Windows.Graphics.Capture (partial support documented), AMF/NVENC/QuickSync hardware encoding; keyboard/mouse/controller input, Windows scancodes, pointer capture vs. direct mouse; `output_name` selects a display (e.g. `\\.\DISPLAY1`); pairing Web UI on https://localhost:47990. | Low-latency Windows pipeline reference; explicit adapter/display selection; absolute vs. relative pointer coordinates; scancodes vs. layout designed in, not discovered later; granular input toggles. | GameStream/Moonlight client, virtual gamepads, privileged service/driver, complex pairing: the browser is already local. |
| Deskreen | Electron app, WebRTC to a LAN browser, second screen/viewing; no documented remote control in the README consulted; E2E in topics but mechanism ND. | No-install browser receiver; WebRTC as a candidate if real latency/video adaptation is needed; explicit interface/IP selection. | Electron host, LAN/Wi-Fi model, "second screen" ≠ proven Windows virtual monitor. Secure input not documented: that is the missing piece here, not theirs. |
| Barrier / Input Leap | No video: multi-machine software KVM, edge/key switching, shared clipboard, topological grid layout; documented UTF-8/AltGr limits; Input Leap archived, Barrier declared unmaintained. | Topological screen model (negative offsets, differing DPI); focus switch as explicit state with a Scroll-Lock-style lock → a visible "input armed/disarmed" state here; early international-keyboard testing. | No video/browser, an agent on every machine, unmaintained code as a base, implicit LAN trust. |

Project sources:
- https://github.com/novnc/noVNC · https://github.com/novnc/websockify
- https://guacamole.apache.org/doc/1.5.1/gug/writing-you-own-guacamole-app.html · https://guacamole.apache.org/doc/1.4.0/gug/guacamole-protocol.html
- https://github.com/rustdesk/rustdesk · https://rustdesk.com/docs/en/self-host/
- https://github.com/SunshineStream/Sunshine · https://github.com/moonlight-stream/moonlight-qt · https://docs.lizardbyte.dev/projects/sunshine/v0.22.2/about/advanced_usage.html
- https://github.com/pavlobu/deskreen
- https://github.com/debauchee/barrier · https://github.com/input-leap/input-leap

## Microsoft: facts that matter here

### DXGI Desktop Duplication / freshness
- `AcquireNextFrame` with a finite timeout; `INFINITE` is not
  cancellable. `WAIT_TIMEOUT` means no new frame, not a fatal error.
  `INVALID_CALL` can mean the previous frame was not released.
- A frame can be desktop only, pointer only, or both.
  `LastPresentTime == 0` means the image is not updated; pointer-only
  also zeroes AccumulatedFrames/TotalMetadataBufferSize.
  `AccumulatedFrames > 1` means updates accumulated while processing.
  `PointerPosition` is the shape's top-left, not the hotspot.
- Accurate copy: move rects first, then dirty rects. Metadata buffer:
  handle `MORE_DATA` and resize from
  `TotalMetadataBufferSize`/`BufferSizeRequired`.
- `ACCESS_LOST` (desktop switch, mode change, fullscreen): release and
  recreate the interface; do not retry on the same object.
- One interface per active output; the D3D device must belong to that
  output's adapter; one duplication per output per process; max 4
  processes per session by default; no synchronisation between outputs —
  use timestamps.
- Sources: https://learn.microsoft.com/en-us/windows/desktop/api/dxgi1_2/nf-dxgi1_2-idxgioutputduplication-acquirenextframe · https://learn.microsoft.com/en-us/windows/win32/api/dxgi1_2/ns-dxgi1_2-dxgi_outdupl_frame_info · https://learn.microsoft.com/en-us/windows/win32/api/dxgi1_2/nf-dxgi1_2-idxgioutput1-duplicateoutput

### Windows Graphics Capture
- `IsSupported()` first; frames via FrameArrived/TryGetNextFrame;
  `ContentSize`/`Surface`/`SystemRelativeTime` (QPC); Dispose returns
  the buffer — do not keep frames/surfaces after check-in or Recreate;
  the surface is pool-sized, copy the `ContentSize` sub-rect;
  `IsCursorCaptureEnabled` since Windows 10 2004.
- Source: https://learn.microsoft.com/en-us/windows/uwp/audio-video-camera/screen-capture

### SendInput / coordinates / DPI — critical area
- `cbSize` must be exactly `sizeof(INPUT)` or the call fails. The return
  value is the number of events inserted; zero → GetLastError. UIPI:
  equal/lower integrity only, and a UIPI block may not be diagnosable
  from the return value/error.
- Events in one call are inserted serially, not interleaved. `SendInput`
  does not reset keyboard state: pressed keys interfere
  (GetAsyncKeyState).
- `MOUSEEVENTF_ABSOLUTE`: normalised 0..65535 coordinates; in
  multi-monitor setups without the virtual desktop they map to the
  **primary** monitor. `MOUSEEVENTF_VIRTUALDESK` (0x4000) + ABSOLUTE
  maps to the whole virtual desktop.
- Virtual screen: `SM_X/YVIRTUALSCREEN` left/top (can be negative),
  `SM_CX/CYVIRTUALSCREEN` dimensions; `SM_CXSCREEN` is primary only.
- DPI awareness: different coordinate spaces per mode; set it explicitly,
  preferably a PerMonitorV2 manifest, before any HWND.
- Scancodes: with `KEYEVENTF_SCANCODE`, wVk is ignored, which is
  layout-independent; extended keys need `KEYEVENTF_EXTENDEDKEY`.
  Microsoft's Win+D example: one down/down/up/up array with the inserted
  count verified.
- Sources: https://learn.microsoft.com/pl-pl/windows/win32/api/winuser/nf-winuser-sendinput · https://learn.microsoft.com/en-us/windows/desktop/api/winuser/ns-winuser-mouseinput · https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getsystemmetrics · https://learn.microsoft.com/en-us/windows/win32/gdi/the-virtual-screen

Derived formula to test at the extremes:
`dx = round((x - SM_XVIRTUALSCREEN) * 65535 / (SM_CXVIRTUALSCREEN - 1))`
(same for dy). Width instead of width-1 as the denominator, a missing
negative offset, or `SM_CXSCREEN` with VIRTUALDESK all mean displaced
clicks on secondary monitors.

### WASAPI meter
- `IAudioMeterInformation` from
  `IMMDevice::Activate(IID_IAudioMeterInformation, ..., NULL)`; values
  0.0..1.0; exclusive mode without a hardware meter always reports 0.0;
  Activate returns a counted reference to Release; the peak is the
  maximum of the previous metering period, not instantaneous.
- Official C++ example: CoInitialize → MMDeviceEnumerator →
  GetDefaultAudioEndpoint(eRender,eConsole) → Activate → poll
  GetPeakValue → Release all → CoUninitialize.
- No Microsoft prescription found against PowerShell/C# or for a native
  helper: it is risk reduction, not an obligation.
- Sources: https://learn.microsoft.com/en-us/windows/desktop/api/endpointvolume/nn-endpointvolume-iaudiometerinformation · https://learn.microsoft.com/en-us/windows/win32/coreaudio/peak-meters · https://learn.microsoft.com/en-us/windows/win32/api/mmdeviceapi/nf-mmdeviceapi-immdevice-activate

### UIA / Start / menus
- The tree is not fixed; it is built on demand. Raw/Control/Content views
  filter (Control = IsControlElement). "Absent" can mean view, scope,
  cache, virtualisation or offscreen — not non-existence.
- A Menu contains MenuItems, with MenuOpened/Closed events; **context
  menus can be desktop children or top-level**, not children of the
  clicked element.
- Patterns are not deducible from role: WinUI MenuFlyoutItem = Invoke;
  WPF MenuItem = ExpandCollapse with children, Invoke when terminal,
  Toggle when checkable. Probe patterns live.
- A cache is a snapshot: a cached pattern does not cache properties;
  TreeScope_Element+Children is needed; the default filter is the
  Control view; Mode=None means no actions; valid only until the UI
  changes, then take a new snapshot on events.
- Virtualisation: unrealised items do not exist in the tree;
  ItemContainer.FindItemByProperty → VirtualizedItem.Realize →
  ScrollItem.ScrollIntoView.
- IsOffscreen ≠ occlusion; BoundingRectangle can be empty/not clickable;
  ClickablePoint can be missing when obscured. Inventory and
  clickability are separate.
- Events are triggers plus post-condition verification; some events fire
  without a real change. Use a dedicated UIA thread when querying the
  whole desktop.
- Identity: AutomationId is unique only among siblings, Name is
  localised/not unique, RuntimeId is reusable; CompareElements within a
  snapshot, composite key across snapshots.
- Flyout light-dismiss: Esc closes the innermost level or everything
  depending on focus/state; one Esc at a time with verification, never
  in bursts. Esc/click-outside during measurement destroys the measured
  state.
- No stable public Microsoft specification of the Windows 11 Start UIA
  tree was found: selectors must be verified empirically (Accessibility
  Insights Live Inspect + Pause UIA Tree), recording
  FrameworkId/ClassName/ControlType/AutomationId/Name/bounds/offscreen/
  patterns/ancestors.
- Sources: https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-treeoverview · https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-supportmenucontroltype · https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-cachingforclients · https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-workingwithvirtualizeditems · https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-eventsoverview · https://learn.microsoft.com/en-us/windows/apps/develop/ui/controls/dialogs-and-flyouts/flyouts · https://pywinauto.readthedocs.io/en/0.6.0/getting_started.html · https://github.com/FlaUI/FlaUI/blob/f1cd3a31/src/FlaUI.UIA3/UIA3Automation.cs · https://www.accessibilityinsights.io/docs/windows/getstarted/inspect/

## Probable local errors, with field evidence

| Real symptom | Probable cause from sources | Check |
|---|---|---|
| Right-click on the image only moves the cursor, no menu; Esc/keyboard do not close Start | ABSOLUTE coordinates without VIRTUALDESK, or wrong offset/denominator (maps to primary); process DPI awareness ≠ capture pixels; separate down/up sequences or dirty keyboard state; unchecked `SendInput` return/silent UIPI | Log sizeof(INPUT), requested/inserted events, GetLastError, flags, SM_*VIRTUALSCREEN, process DPI; click test at the 4 corners of each monitor |
| Start stuck open, false-negative detection, missing entries | Detection on XAML IsOffscreen; Control view filtering; entry virtualisation; pre-open cache; process scope; Esc light-dismiss by level/browser focus | Raw vs. Control in the same state; snapshot after MenuOpened/event; scroll/Realize; limited top-level desktop root; one Esc + structure/focus verification |
| Desktop MenuItems absent | Menu is a desktop/top-level child searched under the wrong element; closed by light-dismiss/Esc during observation | Listen for MenuOpened; search recent top-level windows correlating time/rectangle/process |
| Stale frame, low fps, stale UI | S_OK mistaken for a fresh frame without LastPresentTime; long timeout/serial sleep; cache presented as fresh; UIA polling instead of events | Log HRESULT, LastPresentTime/LastMouseUpdateTime, AccumulatedFrames; frame age from capture timestamp, not loop arrival |
| Repeated WASAPI AccessViolation | Vtable method order, Activate/GetPeakValue signature, Guid/IntPtr marshalling, thread/apartment, double Release, GC vs. manual, Add-Type runspace | Compare declarations with endpointvolume.h/mmdeviceapi.h from the SDK; ownership/thread log; consider a minimal native helper or direct ctypes |
| Taskbar/app dedup, inconsistent counts | Name/AutomationId are not identity; RuntimeId reused; name+bounds dedup without process/ancestors | CompareElements in the snapshot; composite key process+ancestors+type+class+name+rectangle |
| Monitor switch, blocked controls | DXGI duplication not recreated for the new output/adapter; page geometry not reconciled | Release + DuplicateOutput on the new output, device on the same adapter, ACCESS_LOST → recreate |

## Concrete actions

1. **Verified atomic input**: move/down/up and key sequences in a single
   `SendInput` call; check return == requested + GetLastError in the
   output; ABSOLUTE|VIRTUALDESK flags with the extreme-value formula
   tested; PerMonitorV2 DPI manifest before HWND/metrics; release_all on
   disconnect/blur.
2. **Input diagnostics on the page**: last command, pixel→normalised
   coordinates, target monitor, inserted events, error. Without this,
   every field test is blind.
3. **Versioned UIA events+snapshot**: generation/timestamp/view/scope per
   read; MenuOpened/StructureChanged/focus as triggers, short polling as
   fallback; top-level desktop root discovery for menus/Start;
   pattern-first; offscreen inventory separate from actionability; no Esc
   during measurement.
4. **Empirical Start verification** with Accessibility Insights before
   coding selectors; save Raw/Control dumps for Start closed/open/
   search/all-apps per build/language.
5. **Honest DXGI freshness**: distinguish desktop/cursor/timeout via
   LastPresentTime; short finite timeout; move rects before dirty rects;
   MORE_DATA buffer handling; ACCESS_LOST recreates; monitor switch = new
   output duplication.
6. **WASAPI**: audit interop against the SDK headers; if it stays
   fragile, a minimal native helper or direct ctypes COM in a dedicated
   process, never a repeated crash on the page; declare the capability
   only after a successful read.
7. **Transport**: evaluate an authenticated WebSocket for input/state
   (noVNC/Guacamole model) instead of POST polling only, keeping MJPEG
   until measurements justify WebRTC/hardware encoding à la Sunshine.
8. **Security**: version/capability/permission handshake, read-only vs.
   control, visible armed input with a kill switch (the Barrier lesson),
   preconfigured target token, strict Origin/Host. Loopback is not
   authorisation.
9. **Do not copy**: RustDesk relay/rendezvous, the Guacamole stack, noVNC
   RFB, Sunshine GameStream, Deskreen Electron, Barrier KVM. Complexity
   that does not fix the observed failures.

## Research limits

The pywinauto documentation consulted was 0.6.0 (concepts, not the latest
release). Some Microsoft pages found in search but not opened
(ReleaseFrame, GetPeakValue detail, COM threading, AccessViolationException)
are not used as facts above. ND features are not inferred.

## Follow-up checks

Method: primary sources only in this pass — Microsoft Learn, official
Guacamole/Accessibility Insights/pywinauto documentation, OWASP/MDN for
transport/security. Q&A/forum results and unofficial forks are excluded
as facts. "Confirmed" means consistent with primary documentation; it does
not mean proven on the target PC.

### Windows 11 Start XAML / UIA selectors, processes, classes, virtualisation

- **Confirmed**: do not assume a stable Start tree. No primary Microsoft
  specification was found for Windows 11 Start selectors/processes/
  classes, so process+class detection and Custom list-mode remain
  heuristic until an empirical dump on the real build/language validates
  them. Accessibility Insights Live Inspect shows properties/patterns and
  Pause UIA Tree freezes the selection during inspection: the right tool
  for Start closed/open/search/all-apps dumps.
  - https://www.accessibilityinsights.io/docs/windows/getstarted/inspect/
- **Confirmed**: virtualisation is real. Virtualised items do not exist
  in the tree; FindItemByProperty can return a placeholder with only
  VirtualizedItem; Realize makes the element complete but does not
  guarantee scrolling/visibility: a separate ScrollIntoView is needed for
  a coordinated click.
  - https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-workingwithvirtualizeditems
- **Residual risk**: pinned/all-apps Start entries can be Custom without
  AutomationId, virtualised, or in an unexpected process/host; name+bounds
  dedup can collapse shell copies or discard the actionable copy.
  pywinauto confirms the UIA backend limit: custom controls/properties are
  unsupported due to comtypes restrictions; the Desktop object is needed
  to cross process boundaries.
  - https://pywinauto.readthedocs.io/en/latest/getting_started.html
- **Targeted PC tests**: Raw/Control dumps with Start closed, open,
  searching with text, and All apps; record process, FrameworkId,
  ClassName, ControlType, AutomationId, Name, bounds, IsOffscreen,
  patterns, ancestors; verify Realize+ScrollIntoView on an off-view entry;
  single Esc with structure/focus verification, never bursts.

### Windows 11 desktop context menu

- **Confirmed**: context menus can be desktop children or top-level, not
  children of the clicked element; MenuOpened/MenuClosed are required
  events. Searching only under the foreground/clicked element is wrong.
  - https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-supportmenucontroltype
- **Refuted / do not assume**: that a desktop MenuItem must appear as a
  classic MenuItem with an Invoke pattern. Menu has no required patterns;
  entries must be probed live, including Custom/list-mode.
- **Targeted PC tests**: atomic context_menu on an empty desktop on both
  monitors; capture the event/top-level snapshot within a time window;
  hover "New" and its submenu; Esc closes one level at a time; verify the
  right-click is not light-dismissed by polling/refresh/page focus.

### SendInput VIRTUALDESK / DPI / UIPI / browser queue

- **Confirmed**: exact cbSize, inserted-event return value, UIPI can block
  without any indication in the return value/GetLastError, serial
  non-interleaved events, keyboard state not reset. Inserted/requested
  diagnostics are necessary but not sufficient to prove delivery to an
  elevated/UAC target.
  - https://learn.microsoft.com/pl-pl/windows/win32/api/winuser/nf-winuser-sendinput
- **Confirmed**: absolute multi-monitor coordinates map onto the virtual
  screen with MOUSEEVENTF_ABSOLUTE + MOUSEEVENTF_VIRTUALDESKTOP; negative
  coordinates are normal in multi-monitor setups.
  - https://learn.microsoft.com/en-us/windows/win32/gdi/multiple-monitor-applications-on-different-systems
- **Residual risk**: PerMonitorV2 DPI set after HWND creation, or in a
  different process/worker than the one enumerating monitors/UIA, can mix
  coordinate spaces. A locally correct browser queue does not prove
  Windows focus/foreground: Esc/letters can be inserted yet delivered to
  the browser or a different shell surface.
- **Targeted PC tests**: clicks at 4 corners + centre of each monitor with
  pixel→normalised logs, SM_*VIRTUALSCREEN, process/thread DPI,
  inserted/requested; desktop right-click; typing in Notepad and Start
  search; Esc on Start/menu; elevated target declared uncontrollable, not
  a false success.

### DXGI Desktop Duplication LastPresentTime / ACCESS_LOST / cursor

- **Confirmed**: LastPresentTime=0 means the desktop is not updated;
  pointer-only zeroes AccumulatedFrames/TotalMetadataBufferSize;
  PointerPosition is the shape top-left, not the hotspot; move rects before
  dirty rects.
  - https://learn.microsoft.com/en-us/windows/win32/api/dxgi1_2/ns-dxgi1_2-dxgi_outdupl_frame_info
- **Confirmed**: ACCESS_LOST requires releasing and recreating the
  duplication; a monitor switch is a new session/output, not object reuse.
  - https://learn.microsoft.com/en-us/windows/win32/api/DXGI1_2/nf-dxgi1_2-idxgioutputduplication-releaseframe
- **Residual risk**: presented fps can look high with static content; frame
  age must come from LastPresentTime/QPC and the last new content, not loop
  arrival. The hardware cursor/shape can be missing or hotspot-offset.
- **Targeted PC tests**: static screen 10 s, cursor-only movement, dragged
  window, video/game/overlay, switch 1→2→Both, resolution/fullscreen change
  for ACCESS_LOST; log HRESULT, LastPresentTime, LastMouseUpdateTime,
  AccumulatedFrames and the declared fallback.

### WASAPI IAudioMeterInformation ctypes/COM vtable

- **Confirmed**: the official path is CoInitialize → enumerator →
  GetDefaultAudioEndpoint(eRender,eConsole) → Activate(IAudioMeterInformation,
  CLSCTX_ALL, NULL) → GetPeakValue polling → Release → CoUninitialize.
  Values 0.0–1.0, peak of the previous period, exclusive mode without a
  hardware meter = 0.0.
  - https://learn.microsoft.com/en-us/windows/win32/coreaudio/peak-meters
- **Confirmed**: the interface methods include GetChannelsPeakValues,
  GetMeteringChannelCount, GetPeakValue and QueryHardwareSupport; vtable
  order must be checked against the SDK endpointvolume.h, not deduced from
  the documentation's alphabetical listing.
  - https://learn.microsoft.com/en-us/windows/win32/api/endpointvolume/nf-endpointvolume-iaudiometerinformation-queryhardwaresupport
- **Residual risk**: direct ctypes COM moves the risk to
  vtable/signatures/ownership/apartment; a circuit breaker prevents repeated
  crashes but does not make the reading valid. Declare the audio capability
  only after a successful read with device/scale.
- **Targeted PC tests**: silence, a known tone, default-device change,
  exclusive mode if available; verify peak 0..1, channels,
  QueryHardwareSupport, no AccessViolation, honest fallback.

### Windows Graphics Capture alternative

- **Confirmed**: CreateForMonitor(HMONITOR) Win32 interop since Windows 10
  1903; IsCursorCaptureEnabled since 2004. WGC is a real monitor/cursor
  alternative, but needs WinRT interop, a frame pool, Closed/Recreate
  handling and consent/capability per scenario.
  - https://learn.microsoft.com/en-us/windows/win32/api/windows.graphics.capture.interop/nf-windows-graphics-capture-interop-igraphicscaptureiteminterop-createformonitor
  - https://learn.microsoft.com/en-us/uwp/api/windows.graphics.capture.graphicscapturesession.iscursorcaptureenabled?view=winrt-28000
- **Assessment**: do not replace DXGI before field evidence; WGC is a
  candidate if DXGI cursor/overlay/fullscreen stays weak. Sunshine documents
  DXGI as primary and WGC as partial on Windows, which supports caution, not
  automatic superiority.
- **Future targeted tests**: a separate CreateForMonitor prototype on both
  monitors, cursor on/off, switching, fullscreen, latency/freshness
  comparison with DXGI.

### WebSocket vs. polling for input/state

- **Confirmed**: Guacamole uses an HTTP or WebSocket tunnel for
  text/protocol streaming and browser mouse/keyboard input. WebSocket suits
  bidirectional input/state; POST polling stays simpler and more verifiable
  for discrete commands.
  - https://guacamole.apache.org/doc/1.4.0/gug/introduction.html
- **Residual risk**: WebSocket without strict Origin/auth creates CSWSH: the
  browser sends cookies on the handshake, so the server must validate an
  exact Origin allowlist and authorisation per message. Avoid tokens in URLs.
  - https://cheatsheetseries.owasp.org/cheatsheets/WebSocket_Security_Cheat_Sheet.html
  - https://wstg.owasp.org/latest/15-Client-side/09-WebSockets/
- **Assessment**: do not introduce WebSocket before the input queue is proven
  correct; if latency/turns remain the bottleneck, authenticated WebSocket
  for input/state only, MJPEG separate, permission handshake and kill switch.

### Loopback token security

- **Confirmed**: loopback is not authorisation. Browser Origin must be
  validated exactly; non-browser agents can forge Origin, so token/cookie
  plus Host/Origin remain necessary. SameSite Strict + HttpOnly reduce
  CSRF/CSWSH but do not replace server validation.
  - https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Origin
  - https://cheatsheetseries.owasp.org/cheatsheets/WebSocket_Security_Cheat_Sheet.html
- **Targeted PC tests**: request without token, wrong token, foreign Origin,
  foreign Host, second tab, reload after token rotation, visible armed input
  and immediate agent stop.

### Project comparison, official sources only

- RustDesk/Sunshine/noVNC/Guacamole: the confirmed lesson is modularity and
  transport, not relay/stack. Sunshine DXGI/WGC and explicit display
  selection remain the Windows pipeline reference. FlaUI UIA3 confirms
  cache/root/FromPoint/FromHandle as primitives but does not solve Start
  selectors. pywinauto confirms cross-process Desktop and custom limits.
  Accessibility Insights is empirical verification, not a runtime.
  - https://github.com/FlaUI/FlaUI/blob/f1cd3a31/src/FlaUI.UIA3/UIA3Automation.cs
  - https://pywinauto.readthedocs.io/en/latest/getting_started.html
  - https://www.accessibilityinsights.io/docs/windows/getstarted/inspect/

### Targeted field-test order

1. Input coordinates at corners/centre of both monitors, desktop
   right-click, keyboard in Notepad, Esc on Start/menu.
2. Semantic Start dump open/search/all-apps, Realize a virtualised entry,
   verified dismiss.
3. Top-level desktop menu, "New" submenu, Esc by levels.
4. Static/cursor/video/switch/fullscreen stream, LastPresentTime/fallback
   metrics.
5. WASAPI silence/tone/device change, no crash.
6. Token/Origin/Host/second-tab security.
7. Quick workspace/policy/export/bring-window-here regression.

If 1–3 still fail, the problem is not transport: it is input delivery/focus
or empirical shell selectors. If 4–5 fail, COM/capture still need isolating
in a dedicated helper or a WGC prototype.
