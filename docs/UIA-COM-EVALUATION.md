# UI Automation COM (ctypes) vs. PowerShell worker

Decision: the PowerShell worker remains the full UI Automation engine.
It lives in `src/muse_uia_worker.ps1` and is covered by a real parser
over the runtime-generated payloads (local gate plus the Windows
self-test with PowerShell 5.1), so the embedded-syntax error class is
closed by a gate rather than by hope. See
[GATE-WINDOWS.md](GATE-WINDOWS.md).

A COM prototype exists in `src/muse_uia_com.py`: a dedicated STA thread,
`CoCreateInstance(CUIAutomation)`, root/focused/element-from-handle,
property snapshots and direct children, with GUIDs and vtable slots
checked against the public `uiautomationclient.h` headers. HRESULT
errors are reported explicitly, there is no silent fallback, and the
user's mouse/keyboard are never touched.

The prototype is not the default: tree/invoke/set-value/pattern parity
on Notepad and Explorer must be proven by the real Windows self-test
before it can replace the worker. Migration order:

1. Green COM self-test (ping/children/focused).
2. Tree comparison, PowerShell vs. COM, on the same windows.
3. Invoke/Value/Toggle patterns.
4. COM as default with a declared PowerShell fallback.
5. Worker removal.
