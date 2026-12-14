
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try {
  $utf8 = New-Object System.Text.UTF8Encoding($false)
  [Console]::OutputEncoding = $utf8
  [Console]::InputEncoding = $utf8
} catch {}
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
try { Add-Type -AssemblyName WindowsBase } catch {}
# LegacyIAccessiblePattern vive in UIAutomationProvider, non caricata da
# Client/Types: riferirla per nome dava "impossibile trovare il tipo" a
# ogni clic Start (batteria v33) e il pattern non veniva mai tentato.
# LookupById(10018) risolve il pattern senza nominare il tipo assente.
try { Add-Type -AssemblyName UIAutomationProvider } catch {}
$script:LegacyPattern = $null
try {
  $script:LegacyPattern =
    [System.Windows.Automation.AutomationPattern]::LookupById(10018)
} catch { $script:LegacyPattern = $null }
Add-Type @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Threading;
public static class MuseControlUiaNative {
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr hWnd, uint uCmd);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern int GetWindowLong(IntPtr hWnd, int nIndex);
  [DllImport("user32.dll")] public static extern int GetSystemMetrics(int nIndex);
  [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
  [DllImport("user32.dll")] public static extern IntPtr WindowFromPoint(POINT point);
  public delegate bool WindowEnumProc(IntPtr hWnd, IntPtr data);
  [DllImport("user32.dll")] public static extern bool EnumWindows(WindowEnumProc proc, IntPtr data);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)]
  public static extern int GetClassNameW(IntPtr hWnd, System.Text.StringBuilder text, int maxCount);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)]
  public static extern int GetWindowTextW(IntPtr hWnd, System.Text.StringBuilder text, int maxCount);
  [DllImport("user32.dll")] public static extern bool IsWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT rect);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
  [DllImport("dwmapi.dll")]
  public static extern int DwmGetWindowAttribute(IntPtr hWnd, int attr, out int value, int size);

  // "hwnd|class|pid|width|height|visible|cloaked|foreground|titleB64;..."
  // per
  // ogni top-level: stessa enumerazione Win32 che lato agent rileva
  // Start in modo affidabile (dismiss_shell), mentre i figli UIA del
  // root possono non includere l'host XAML (verifica falso-negativa
  // batteria v31: Start aperto visivamente, Test-StartOpen False).
  public static string TopLevelWindowList() {
    var parts = new List<string>();
    IntPtr foreground = GetForegroundWindow();
    EnumWindows(delegate(IntPtr hWnd, IntPtr data) {
      var cls = new System.Text.StringBuilder(256);
      GetClassNameW(hWnd, cls, 256);
      RECT rect; GetWindowRect(hWnd, out rect);
      uint pid; GetWindowThreadProcessId(hWnd, out pid);
      int cloaked = 0;
      try { DwmGetWindowAttribute(hWnd, 14, out cloaked, 4); } catch { }
      var title = new System.Text.StringBuilder(512);
      try { GetWindowTextW(hWnd, title, 512); } catch { }
      string titleB64 = Convert.ToBase64String(
        System.Text.Encoding.UTF8.GetBytes(title.ToString()));
      parts.Add(hWnd.ToInt64() + "|" + cls.ToString() + "|" + pid + "|" +
        (rect.Right - rect.Left) + "|" + (rect.Bottom - rect.Top) + "|" +
        (IsWindowVisible(hWnd) ? "1" : "0") + "|" +
        (cloaked != 0 ? "1" : "0") + "|" +
        (hWnd == foreground ? "1" : "0") + "|" + titleB64 + "|" +
        rect.Left + "|" + rect.Top);
      return true;
    }, IntPtr.Zero);
    return string.Join(";", parts.ToArray());
  }
  [DllImport("user32.dll")] public static extern IntPtr GetAncestor(IntPtr hWnd, uint gaFlags);

  [StructLayout(LayoutKind.Sequential)]
  public struct POINT { public int X; public int Y; }
  [StructLayout(LayoutKind.Sequential)]
  public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }
  [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Auto)]
  public struct MONITORINFO {
    public int cbSize; public RECT rcMonitor; public RECT rcWork; public uint dwFlags;
  }
  public delegate bool MonitorEnumProc(IntPtr hMonitor, IntPtr hdc, ref RECT rect, IntPtr data);
  [DllImport("user32.dll")]
  public static extern bool EnumDisplayMonitors(IntPtr hdc, IntPtr clip, MonitorEnumProc proc, IntPtr data);
  [DllImport("user32.dll", CharSet = CharSet.Auto)]
  public static extern bool GetMonitorInfo(IntPtr hMonitor, ref MONITORINFO info);

  // "left,top,width,height,primary;..." for every monitor, physical px.
  public static string MonitorList() {
    var parts = new List<string>();
    EnumDisplayMonitors(IntPtr.Zero, IntPtr.Zero,
      delegate(IntPtr hMonitor, IntPtr hdc, ref RECT rect, IntPtr data) {
        var info = new MONITORINFO();
        info.cbSize = Marshal.SizeOf(typeof(MONITORINFO));
        bool primary = false;
        if (GetMonitorInfo(hMonitor, ref info)) {
          rect = info.rcMonitor;
          primary = (info.dwFlags & 1) != 0;
        }
        parts.Add(rect.Left + "," + rect.Top + "," +
          (rect.Right - rect.Left) + "," + (rect.Bottom - rect.Top) +
          "," + (primary ? "1" : "0"));
        return true;
      }, IntPtr.Zero);
    return string.Join(";", parts.ToArray());
  }

  [StructLayout(LayoutKind.Sequential)]
  public struct MOUSEINPUT {
    public int dx; public int dy; public uint mouseData; public uint dwFlags;
    public uint time; public IntPtr dwExtraInfo;
  }
  [StructLayout(LayoutKind.Explicit)]
  public struct INPUT {
    [FieldOffset(0)] public uint type;
    [FieldOffset(8)] public MOUSEINPUT mi;
  }
  [DllImport("user32.dll", SetLastError = true)]
  public static extern uint SendInput(uint count, INPUT[] inputs, int size);
  [StructLayout(LayoutKind.Sequential)]
  public struct CURSORPOINT { public int X; public int Y; }
  [DllImport("user32.dll")] public static extern bool GetCursorPos(out CURSORPOINT point);
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  public static int LastCursorBeforeX = 0;
  public static int LastCursorBeforeY = 0;
  public static int LastCursorAfterX = 0;
  public static int LastCursorAfterY = 0;
  public static bool LastCursorRestored = false;
  public static bool CaptureCursor() {
    CURSORPOINT point;
    bool ok = GetCursorPos(out point);
    if (ok) { LastCursorBeforeX = point.X; LastCursorBeforeY = point.Y; }
    LastCursorRestored = false;
    return ok;
  }
  public static bool RestoreCursor() {
    bool ok = SetCursorPos(LastCursorBeforeX, LastCursorBeforeY);
    CURSORPOINT point;
    if (GetCursorPos(out point)) {
      LastCursorAfterX = point.X; LastCursorAfterY = point.Y;
    }
    LastCursorRestored = ok && LastCursorAfterX == LastCursorBeforeX &&
      LastCursorAfterY == LastCursorBeforeY;
    return LastCursorRestored;
  }

  // One left click at a physical point, absolute over the whole
  // virtual desktop (negative monitor origins included). Returns the
  // number of events injected (3 = move+down+up).
  public static uint ClickAt(int x, int y, int dwellMs) {
    CaptureCursor();
    int vx = GetSystemMetrics(76); int vy = GetSystemMetrics(77);
    int vw = GetSystemMetrics(78); int vh = GetSystemMetrics(79);
    if (vw <= 1 || vh <= 1) return 0;
    int nx = (int)Math.Round((x - vx) * 65535.0 / (vw - 1));
    int ny = (int)Math.Round((y - vy) * 65535.0 / (vh - 1));
    nx = Math.Max(0, Math.Min(65535, nx));
    ny = Math.Max(0, Math.Min(65535, ny));
    const uint ABS = 0x8000 | 0x4000; // ABSOLUTE | VIRTUALDESK
    // Move first, dwell, then down+up: an atomic move+down+up is
    // consumed by an auto-hide taskbar/Start surface just to raise
    // itself (first click only showed the tooltip). The dwell is
    // bounded by the caller (shell/Start longer, menus short).
    var move = new INPUT[1];
    move[0].type = 0; move[0].mi.dx = nx; move[0].mi.dy = ny;
    move[0].mi.dwFlags = 0x0001 | ABS; // MOVE
    uint sent = SendInput(1, move, Marshal.SizeOf(typeof(INPUT)));
    if (sent < 1) return sent;
    if (dwellMs > 0) Thread.Sleep(Math.Min(500, dwellMs));
    var inputs = new INPUT[2];
    inputs[0].type = 0; inputs[0].mi.dx = nx; inputs[0].mi.dy = ny;
    inputs[0].mi.dwFlags = 0x0002 | ABS; // LEFTDOWN
    inputs[1].type = 0; inputs[1].mi.dx = nx; inputs[1].mi.dy = ny;
    inputs[1].mi.dwFlags = 0x0004 | ABS; // LEFTUP
    sent += SendInput(2, inputs, Marshal.SizeOf(typeof(INPUT)));
    if (sent == 2) {
      // Move+down landed but up did not: never leave the physical
      // button pressed -- send one compensative LEFTUP.
      var up = new INPUT[1];
      up[0].type = 0; up[0].mi.dx = nx; up[0].mi.dy = ny;
      up[0].mi.dwFlags = 0x0004 | ABS; // LEFTUP
      sent += SendInput(1, up, Marshal.SizeOf(typeof(INPUT)));
    }
    RestoreCursor();
    return sent;
  }

  // Mouse move only (semantic hover fallback): no button events, so
  // a covered target can at worst highlight whatever is on top --
  // and the caller hit-tests the element before moving at all.
  public static uint MoveAt(int x, int y) {
    CaptureCursor();
    int vx = GetSystemMetrics(76); int vy = GetSystemMetrics(77);
    int vw = GetSystemMetrics(78); int vh = GetSystemMetrics(79);
    if (vw <= 1 || vh <= 1) return 0;
    int nx = (int)Math.Round((x - vx) * 65535.0 / (vw - 1));
    int ny = (int)Math.Round((y - vy) * 65535.0 / (vh - 1));
    nx = Math.Max(0, Math.Min(65535, nx));
    ny = Math.Max(0, Math.Min(65535, ny));
    const uint ABS = 0x8000 | 0x4000;
    var inputs = new INPUT[1];
    inputs[0].type = 0; inputs[0].mi.dx = nx; inputs[0].mi.dy = ny;
    inputs[0].mi.dwFlags = 0x0001 | ABS; // MOVE
    return SendInput(1, inputs, Marshal.SizeOf(typeof(INPUT)));
  }
}
"@
$script:dpiAwareness = 'unknown'
try {
  # Per-monitor DPI awareness v2: without it UIA bounding rectangles
  # are DPI-virtualized on scaled monitors and no longer line up with
  # the captured pixels / monitor origins the page overlays them on.
  # Fails harmlessly if the host already fixed its awareness; the
  # outcome is declared in tree debug either way, never assumed.
  $dpiOk = [MuseControlUiaNative]::SetProcessDpiAwarenessContext([IntPtr](-4))
  $script:dpiAwareness = if ($dpiOk) { 'per-monitor-v2' }
    else { 'rejected (already set or unsupported)' }
} catch {
  $script:dpiAwareness = "error: $($_.Exception.Message)"
}
$script:walker = $null
$script:root = $null
$script:lastCandidates = @()

function Reset-UiaRoot {
  # Recreate walker+root: cached ones go stale across Explorer
  # restarts / session changes and then return empty trees forever.
  # Called at every tree scan and invoke, and again if a root walk
  # comes back empty.
  try {
    $script:walker = [System.Windows.Automation.TreeWalker]::RawViewWalker
  } catch { $script:walker = $null }
  try {
    $script:root = [System.Windows.Automation.AutomationElement]::RootElement
  } catch { $script:root = $null }
  return ($null -ne $script:walker -and $null -ne $script:root)
}

function Get-RootFirstChild {
  if ($null -eq $script:walker -or $null -eq $script:root) {
    [void](Reset-UiaRoot)
  }
  $first = $null
  try { $first = $script:walker.GetFirstChild($script:root) } catch {}
  if ($null -eq $first) {
    # Empty root is the stale-root signature: recreate once and retry
    # before declaring the desktop empty.
    if (Reset-UiaRoot) {
      try { $first = $script:walker.GetFirstChild($script:root) } catch {}
    }
  }
  return $first
}
[void](Reset-UiaRoot)

function Send-Response($id, $ok, $result, $errorInfo) {
  $payload = @{ id = $id; ok = [bool]$ok }
  if ($ok) { $payload['result'] = $result } else { $payload['error'] = $errorInfo }
  [Console]::Out.WriteLine(($payload | ConvertTo-Json -Compress -Depth 8))
  [Console]::Out.Flush()
}

function Throw-UiError($kind, $message) { throw "$kind|$message" }

function Safe-Int($value) {
  try {
    $number = [double]$value
    if ([double]::IsNaN($number) -or [double]::IsInfinity($number)) { return 0 }
    return [int][Math]::Round($number)
  } catch { return 0 }
}

function Get-RuntimeId($el) {
  try { return ($el.GetRuntimeId() -join '.') } catch { return '' }
}

function Get-Role($el) {
  try {
    return [string]$el.Current.ControlType.ProgrammaticName.Replace('ControlType.','')
  } catch { return '' }
}

function Cap-Text($value, $max) {
  # Names/titles/help are capped at the source: one pathological
  # window title must not blow up the JSON line or the page.
  $text = [string]$value
  if ($text.Length -gt $max) { return $text.Substring(0, $max) }
  return $text
}

function Normalize-ProcessName($value) {
  # Basename, lowercased, .exe stripped: full path -> 'brave'.
  $text = ([string]$value).Trim().Trim('"')
  $text = $text.Replace('\', '/')
  $slash = $text.LastIndexOf('/')
  if ($slash -ge 0) { $text = $text.Substring($slash + 1) }
  $text = $text.Trim().ToLowerInvariant()
  if ($text.EndsWith('.exe')) { $text = $text.Substring(0, $text.Length - 4) }
  return (Cap-Text $text 100)
}

function Test-IsBraveProcess($processName) {
  $normalized = Normalize-ProcessName $processName
  return ($normalized -in @('brave','brave-browser','brave_browser'))
}

# --- tree collection -------------------------------------------------------
# Bounded by construction: no FindAll on the desktop root (that walks
# every app, Brave's DOM included, and cannot be interrupted), no
# uninterruptible FindAll at all in tree collection. A manual
# RawViewWalker walk checks the phase deadline, depth/breadth/visited
# caps between nodes and declares every truncation. Open menus and
# popups are top-level windows in their own right (classic #32768, but
# also owned XAML popups such as the Windows 11 desktop context menu,
# dialogs, dropdowns, tooltips): they are classified from the root's
# children, never assumed to live under the foreground window.
$script:elements = $null
$script:seen = $null
$script:truncated = $false
$script:truncationReasons = $null
$script:softTruncationReasons = $null
$script:debug = $null
$script:sourceCounts = $null
$script:visitedCounts = $null
$script:surfaceCounts = $null
$script:surfaceVisited = $null
$script:shellReserve = 0
$script:shellVisitedReserve = 0
$script:visited = 0
$script:skippedOffscreen = 0
$script:omittedCounts = $null
$script:desktopOmittedUnknown = $false
$script:stopwatch = $null
$script:budgetMs = 1400
$script:phaseDeadlineMs = 1400
$script:processNames = @{}
$script:targetedCache = @{}
# v43 budget ripartito: somma cap <= cap globali (900/7000), nessuna
# fase puo' affamare le successive per ordine di arrivo.
$script:sourceCaps = @{
  focused = 20; menu = 140; popup = 80; shell = 320
  foreground = 230; 'next-foreground' = 230; 'desktop-list' = 30; window = 30
}
$script:visitedCaps = @{
  focused = 150; menu = 1200; popup = 700; shell = 2600
  foreground = 1800; 'next-foreground' = 1800; 'desktop-list' = 250; window = 100
}
# Win11 shell surfaces are XAML islands: the Start button and the
# Start-menu items sit well below depth 6, and a desktop context menu
# below depth 8. The old caps cut the walk before reaching them, so
# the menu counted in raw totals from other scopes but its items
# never arrived. Leaf pruning below keeps the deeper walk affordable.
$script:depthCaps = @{
  focused = 2; menu = 16; popup = 16; shell = 16
  foreground = 7; 'next-foreground' = 7; 'desktop-list' = 4; window = 0
}
$script:breadthCaps = @{
  focused = 60; menu = 400; popup = 400; shell = 400
  foreground = 300; 'next-foreground' = 300; 'desktop-list' = 200; window = 1
}
$script:totalCap = 900
$script:visitedCap = 7000
# Roles whose children are never worth walking (icon/text inside a
# button or menu item): pruning them is what pays for the deeper
# menu/shell walk inside the same budget. MenuItem stays a container
# only via its submenu, handled by the ExpandCollapse check in Walk.
$script:leafRoles = @{}
foreach ($roleName in @(
    'Button','SplitButton','Edit','Text','Image','Hyperlink',
    'CheckBox','RadioButton','ProgressBar','Slider','Spinner',
    'HeaderItem','ScrollBar','Thumb')) {
  $script:leafRoles[$roleName] = $true
}
$script:interestingRoles = @{}
foreach ($roleName in @(
    'Menu','MenuBar','MenuItem','Popup','ToolTip','Button','SplitButton',
    'Edit','Document','List','ListItem','DataItem','Tree','TreeItem',
    'Tab','TabItem','CheckBox','RadioButton','ComboBox','Hyperlink',
    'Text','ToolBar','StatusBar','Header','HeaderItem','ProgressBar','Custom',
    'Slider','Spinner','Image','Window','Dialog')) {
  $script:interestingRoles[$roleName] = $true
}

function Test-SoftTruncation($reason) {
  # Planned bulk limits (foreground/desktop-list/title-only windows
  # and the reserves protecting later shell surfaces) are budgeted
  # by design. Declaring them as hard truncation made every scan
  # complete=false and carried stale menu/window ghosts for surfaces
  # that had in fact been scanned completely. Menu/popup/shell and
  # actionable-surface limits stay hard. Mirror of the Python
  # _is_soft_truncation_reason.
  return ([string]$reason -in @(
    'budget:desktop-list','budget:window',
    'budget:foreground','budget:next-foreground',
    'budget:shell-secondary',
    'source_cap:foreground','source_cap:next-foreground','source_cap:desktop-list',
    'source_cap:window','source_cap:focused',
    'visited_cap:foreground','visited_cap:next-foreground','visited_cap:desktop-list',
    'visited_cap:window','visited_cap:focused',
    'breadth_cap:foreground','breadth_cap:next-foreground','breadth_cap:desktop-list',
    'breadth_cap:window',
    'child_error:foreground','child_error:next-foreground','child_error:desktop-list',
    'sibling_error:foreground','sibling_error:next-foreground','sibling_error:desktop-list',
    'surface_cap:Progman','surface_cap:WorkerW',
    'surface_visited_cap:Progman','surface_visited_cap:WorkerW',
    'shell_reserve:Progman','shell_reserve:WorkerW',
    'shell_visited_reserve:Progman','shell_visited_reserve:WorkerW'))
}

function Add-Truncation($reason) {
  if (Test-SoftTruncation $reason) {
    if ($null -ne $script:softTruncationReasons -and
        $script:softTruncationReasons.Count -lt 64 -and
        -not $script:softTruncationReasons.Contains($reason)) {
      [void]$script:softTruncationReasons.Add($reason)
    }
    return
  }
  $script:truncated = $true
  if ($null -ne $script:truncationReasons -and
      $script:truncationReasons.Count -lt 64 -and
      -not $script:truncationReasons.Contains($reason)) {
    [void]$script:truncationReasons.Add($reason)
  }
}

# Per-surface shell caps/reserves: one shell surface (Start menu,
# taskbar, secondary taskbar, overflow, desktop) must not consume the
# whole shared shell cap/visited budget and starve the others.
$script:surfaceCaps = @{
  'StartMenuExperienceHost' = 180; 'ShellExperienceHost' = 50
  'SearchHost' = 60; 'SearchMenuExperienceHost' = 60; 'Widgets' = 30; 'WidgetBoard' = 30; 'Shell_TrayWnd' = 70
  'Shell_SecondaryTrayWnd' = 40; 'NotifyIconOverflowWindow' = 25
  'Progman' = 30; 'WorkerW' = 30
}
$script:surfaceVisitedCaps = @{
  'StartMenuExperienceHost' = 1100; 'ShellExperienceHost' = 350
  'SearchHost' = 350; 'SearchMenuExperienceHost' = 350; 'Widgets' = 250; 'WidgetBoard' = 250; 'Shell_TrayWnd' = 450
  'Shell_SecondaryTrayWnd' = 300; 'NotifyIconOverflowWindow' = 200
  'Progman' = 250; 'WorkerW' = 250
}
$script:surfaceReserves = @{
  'StartMenuExperienceHost' = 120; 'ShellExperienceHost' = 40
  'SearchHost' = 50; 'SearchMenuExperienceHost' = 50; 'Widgets' = 25; 'WidgetBoard' = 25; 'Shell_TrayWnd' = 45
  'Shell_SecondaryTrayWnd' = 25; 'NotifyIconOverflowWindow' = 15
  'Progman' = 10; 'WorkerW' = 10
}
$script:surfaceVisitedReserves = @{
  'StartMenuExperienceHost' = 700; 'ShellExperienceHost' = 250
  'SearchHost' = 250; 'SearchMenuExperienceHost' = 250; 'Widgets' = 150; 'WidgetBoard' = 150; 'Shell_TrayWnd' = 350
  'Shell_SecondaryTrayWnd' = 200; 'NotifyIconOverflowWindow' = 120
  'Progman' = 150; 'WorkerW' = 150
}
# Deadline per superficie shell (ms a budget 2200, scalate sul budget):
# StartMenu non puo' consumare tutta la slice shell prima della tray.
$script:surfaceSliceMs = @{
  'StartMenuExperienceHost' = 220; 'ShellExperienceHost' = 90
  'SearchHost' = 90; 'SearchMenuExperienceHost' = 90; 'Widgets' = 50; 'WidgetBoard' = 50
  'Shell_TrayWnd' = 340; 'Shell_SecondaryTrayWnd' = 130
  'NotifyIconOverflowWindow' = 50; 'Progman' = 70; 'WorkerW' = 70
}

function Add-Omitted($source, $surface) {
  # v45 Desktop omessi conteggiati: ogni skip da cap/budget/offscreen
  # e' contato per sorgente; il totale vero resta unknown quando il
  # walk si ferma prima di enumerare i fratelli rimasti.
  if ($null -eq $script:omittedCounts) { return }
  $key = [string]$source
  if ((Get-SurfaceClass $surface) -in @('Progman','WorkerW')) {
    $key = 'desktop-list'
  }
  $script:omittedCounts[$key] = [int]$script:omittedCounts[$key] + 1
}

function Get-SurfaceClass($surface) {
  if (-not $surface) { return '' }
  return ([string]$surface -split '\|')[0]
}

function Test-BudgetExpired($source, $surface) {
  if ($null -eq $script:stopwatch) { return $false }
  $deadline = [Math]::Min($script:budgetMs, $script:phaseDeadlineMs)
  if ($script:stopwatch.ElapsedMilliseconds -ge $deadline) {
    # Motivo per superficie vera: Desktop (Progman/WorkerW) e
    # secondarie (Widgets/overflow) sono slice pianificate soft,
    # non budget:shell duro della tray/Start prioritaria.
    $reasonSource = [string]$source
    $surfaceClass = Get-SurfaceClass $surface
    if ($reasonSource -eq 'shell' -and
        $surfaceClass -in @('Progman','WorkerW')) {
      $reasonSource = 'desktop-list'
    } elseif ($reasonSource -eq 'shell' -and
        $surfaceClass -in @('Widgets','WidgetBoard',
          'NotifyIconOverflowWindow')) {
      $reasonSource = 'shell-secondary'
    }
    Add-Truncation "budget:$reasonSource"
    return $true
  }
  return $false
}

function Get-ProcessName($processId) {
  if (-not $processId) { return '' }
  $key = [string]$processId
  if ($script:processNames.ContainsKey($key)) {
    return [string]$script:processNames[$key]
  }
  $name = ''
  try {
    $name = Normalize-ProcessName (
      [string](Get-Process -Id $processId -ErrorAction Stop).ProcessName)
  } catch { $name = '' }
  # Cache is capped, and empty results are never cached: a lookup
  # that fails while StartMenuExperienceHost is still starting must
  # not poison every later verification in this invoke/scan.
  if ($name -and $script:processNames.Count -lt 128) {
    $script:processNames[$key] = $name
  }
  return $name
}

function Get-CopyScore($label, $width, $height, $offscreen, $enabled,
                       $aid, $patternCount, $handle) {
  # Lexicographic-ish quality of one copy of a control: label, valid
  # bounds, on-screen, enabled, automation id, patterns, handle.
  $score = 0.0
  if ($label) { $score += 100000 }
  if ($width -gt 0 -and $width -le 30000 -and
      $height -gt 0 -and $height -le 30000) { $score += 10000 }
  if (-not $offscreen) { $score += 1000 }
  if ($enabled) { $score += 100 }
  if ($aid) { $score += 10 }
  $score += [Math]::Min(9, [int]$patternCount)
  if ($handle) { $score += 0.1 }
  return $score
}

function Test-CapsReached($source, $surface) {
  if ($script:elements.Count -ge $script:totalCap) { return 'total_cap' }
  $cap = $script:sourceCaps[$source]
  if ($null -ne $cap -and [int]$script:sourceCounts[$source] -ge $cap) {
    return "source_cap:$source"
  }
  if ($surface -and $null -ne $script:surfaceCounts) {
    $surfaceCap = $script:surfaceCaps[(Get-SurfaceClass $surface)]
    if ($null -ne $surfaceCap -and
        [int]$script:surfaceCounts[$surface] -ge $surfaceCap) {
      return "surface_cap:$(Get-SurfaceClass $surface)"
    }
  }
  if ($script:visited -ge $script:visitedCap) { return 'visited_cap' }
  return ''
}

function Get-ChildLabel($el) {
  # Bounded peek for an unnamed shell/menu entry (Start pinned apps
  # are often an unnamed Custom/ListItem whose label lives on a
  # child Text): depth <= 3, visited <= 24, first named Text/Custom/
  # ListItem wins. Without this the entry was dropped as unlabelled
  # and the pinned Custom voices simply never appeared.
  $stack = New-Object System.Collections.ArrayList
  try { $first = $script:walker.GetFirstChild($el) } catch { return '' }
  if ($null -ne $first) { [void]$stack.Add(@{ el = $first; depth = 1 }) }
  $visited = 0
  while ($stack.Count -gt 0 -and $visited -lt 48) {
    $node = $stack[$stack.Count - 1]
    $stack.RemoveAt($stack.Count - 1)
    $visited += 1
    try {
      $childCurrent = $node.el.Current
      $childRole = [string]$childCurrent.ControlType.ProgrammaticName.Replace('ControlType.','')
      $childName = [string]$childCurrent.Name
      if ($childName -and $childRole -in @('Text','Custom','ListItem','Button')) {
        return (Cap-Text $childName 500)
      }
      # DFS vero: fratello sotto i figli nello stack, altrimenti
      # la label annidata restava oltre il budget (pinnate assenti).
      try {
        $sibling = $script:walker.GetNextSibling($node.el)
        if ($null -ne $sibling) {
          [void]$stack.Add(@{ el = $sibling; depth = [int]$node.depth })
        }
      } catch {}
      if ([int]$node.depth -lt 3) {
        $kids = New-Object System.Collections.ArrayList
        $grand = $script:walker.GetFirstChild($node.el)
        # Bounded enumeration: the visited cap below only counts
        # popped nodes, so collecting children of a node with
        # thousands of siblings was an unbounded cross-process walk
        # inside one label peek (scan/invoke budget blow-up).
        while ($null -ne $grand -and $kids.Count -lt 64) {
          [void]$kids.Add($grand)
          try { $grand = $script:walker.GetNextSibling($grand) } catch { break }
        }
        for ($ki = $kids.Count - 1; $ki -ge 0; $ki--) {
          [void]$stack.Add(@{ el = $kids[$ki]
            depth = ([int]$node.depth + 1) })
        }
      }
    } catch {}
  }
  return ''
}

function Add-Element($el, $depth, $source, $knownCurrent, $knownRole,
                     $surface, $labelOverride) {
  # Returns: added | duplicate | offscreen | cap | skipped | error
  # Dedup keeps the best copy: a later scope reporting the same
  # runtime id with real bounds replaces the offscreen/zero-bounds
  # first copy in place (priority source/order preserved) instead of
  # being discarded before Python could merge it.
  if ($null -eq $el) { return 'error' }
  try {
    $current = $knownCurrent
    if ($null -eq $current) { $current = $el.Current }
  } catch { return 'error' }
  $role = $knownRole
  if (-not $role) { $role = Get-Role $el }
  $runtimeId = Get-RuntimeId $el
  $bounds = $current.BoundingRectangle
  $width = Safe-Int $bounds.Width; $height = Safe-Int $bounds.Height
  $label = [string]$current.Name
  if (-not $label -and $labelOverride) { $label = [string]$labelOverride }
  if (-not $label) { $label = [string]$current.HelpText }
  # Unnamed decoration never renders and only eats caps/budget that
  # actionable entries need (Start Custom voices starved behind it).
  if ($depth -gt 0 -and -not $label -and -not $current.AutomationId -and
      $role -in @('Text','Image','ProgressBar','ToolTip','Popup','Dialog')) {
    return 'skipped'
  }
  if ($runtimeId) {
    $key = "rid|$runtimeId"
  } else {
    # No runtime id: only dedup within the same scope/surface.
    # Cross-scope copies are emitted and merged in Python, where
    # distinct-id / empty-bounds rules can be applied properly.
    $key = "geo|$source|$surface|$role|$(Cap-Text $label 500)|" +
      "$($current.AutomationId)|$($current.ClassName)|" +
      "$([int64]$current.NativeWindowHandle)|" +
      "$(Safe-Int $bounds.X),$(Safe-Int $bounds.Y),$width,$height"
  }
  $existing = $null
  if ($script:seen.ContainsKey($key)) { $existing = $script:seen[$key] }
  $isReplacement = $false
  if ($null -ne $existing) {
    $candidateScore = Get-CopyScore $label $width $height `
      ([bool]$current.IsOffscreen) ([bool]$current.IsEnabled) `
      ([string]$current.AutomationId) 0 ([int64]$current.NativeWindowHandle)
    $existingScore = Get-CopyScore ([string]$existing.name) `
      ([int]$existing.width) ([int]$existing.height) `
      ([bool]$existing.offscreen) ([bool]$existing.enabled) `
      ([string]$existing.automation_id) `
      (@($existing.patterns).Count) ([int64]$existing.native_handle)
    if ($candidateScore -le $existingScore) {
      $existing.duplicate_count = [int]$existing.duplicate_count + 1
      return 'duplicate'
    }
    $isReplacement = $true
  }
  if (-not $isReplacement) {
    # Container protection: once a surface is 70% full, containers
    # (List/Menu/Tree/...) stop consuming the cap; their children
    # are still walked, so actionable leaves keep the remaining room.
    if ($depth -gt 0 -and $role -in @(
        'Window','Menu','MenuBar','List','Tree','Tab','Document',
        'ToolBar','StatusBar','Header')) {
      $sourceCap = $script:sourceCaps[$source]
      if ($null -ne $sourceCap -and
          [int]$script:sourceCounts[$source] -ge [int]($sourceCap * 0.7)) {
        return 'skipped'
      }
      if ($surface -and $null -ne $script:surfaceCounts) {
        $surfaceCap = $script:surfaceCaps[(Get-SurfaceClass $surface)]
        if ($null -ne $surfaceCap -and
            [int]$script:surfaceCounts[$surface] -ge
              [int]($surfaceCap * 0.7)) {
          return 'skipped'
        }
      }
    }
    # v45 budget: Start/Edit prioritari. I non-prioritari shell/
    # foreground si fermano prima del cap, lasciando riserva reale
    # a StartButton e campi Edit che arrivano dopo nel walk.
    $aidNorm = ([string]$current.AutomationId).ToLowerInvariant() -replace '[^a-z0-9]', ''
    $isPriority = ($role -in @('Edit','Document','ComboBox') -or
      ($aidNorm.EndsWith('startbutton') -and -not $aidNorm.Contains('restart')) -or
      ($source -eq 'shell' -and $label -in @('Start','Avvio')))
    if (-not $isPriority -and $source -in @('shell','foreground','next-foreground')) {
      $reserveCap = if ($source -eq 'shell') { 40 } else { 30 }
      $sourceCap = $script:sourceCaps[$source]
      if ($null -ne $sourceCap -and
          [int]$script:sourceCounts[$source] -ge ($sourceCap - $reserveCap)) {
        Add-Truncation "source_cap:$source"; Add-Omitted $source $surface
        return 'cap'
      }
      if ($surface) {
        $surfaceCap = $script:surfaceCaps[(Get-SurfaceClass $surface)]
        if ($null -ne $surfaceCap -and
            [int]$script:surfaceCounts[$surface] -ge ($surfaceCap - 10)) {
          Add-Truncation "surface_cap:$(Get-SurfaceClass $surface)"
          Add-Omitted $source $surface; return 'cap'
        }
      }
    }
    $capReason = Test-CapsReached $source $surface
    if ($capReason) {
      Add-Truncation $capReason; Add-Omitted $source $surface
      return 'cap'
    }
    if ($source -eq 'shell' -and $script:shellReserve -gt 0) {
      # Later reserves are minimums, but their sum can exceed the
      # shared cap when every surface is present: the current
      # surface always keeps at least its own reserve.
      $ownReserve = [int]$script:surfaceReserves[(Get-SurfaceClass $surface)]
      $shellLimit = [Math]::Max($ownReserve,
        [int]$script:sourceCaps['shell'] - $script:shellReserve)
      if ([int]$script:sourceCounts['shell'] -ge $shellLimit) {
        Add-Truncation "shell_reserve:$(Get-SurfaceClass $surface)"
        Add-Omitted $source $surface; return 'cap'
      }
    }
  }
  $earlyValue = $null; $hasEarlyValue = $false
  if ($current.IsOffscreen -and $source -notin @('menu','popup','focused') -and
      -not $isReplacement) {
    # Offscreen foreground/desktop rows are virtualized bulk: skip.
    # But shell controls (Start button, taskbar apps) routinely report
    # offscreen from the XAML island while being perfectly clickable,
    # and dropping them here is why Start vanished from the overlay.
    # Keep shell controls labelled by name, help text or value, or
    # carrying an automation id / Start identity; Python renders
    # them in list mode. SplitButton and Custom included.
    $keepLabel = $label
    if (-not $keepLabel -and
        $role -in @('Edit','ComboBox','Document')) {
      if ($current.IsPassword) {
        $keepLabel = '[password]'
      } else {
        try {
          $probe = $null
          if ($el.TryGetCurrentPattern(
              [System.Windows.Automation.ValuePattern]::Pattern,
              [ref]$probe)) {
            $earlyValue = Cap-Text ([string]$probe.Current.Value) 1000
            $hasEarlyValue = $true
            $keepLabel = $earlyValue
          }
        } catch {}
      }
    }
    $keepShell = ($source -eq 'shell' -and
      ($keepLabel -or $current.AutomationId) -and
      ($current.AutomationId -or $label -in @('Start','Avvio') -or
       $role -in @('ListItem','Button','SplitButton','MenuItem',
                   'Hyperlink','TabItem','Custom','CheckBox',
                   'RadioButton','ComboBox','Edit')))
    # v45 Edit instabile: Edit foreground offscreen con identita'
    # (label/aid/valore) resta, Python lo rende in list mode.
    $keepEdit = ($role -in @('Edit','ComboBox','Document') -and
      ($keepLabel -or $current.AutomationId))
    if (-not $keepShell -and -not $keepEdit) {
      $script:skippedOffscreen += 1
      Add-Omitted $source $surface
      return 'offscreen'
    }
  }
  # Pattern/value/state queries are cross-process calls: only ask for
  # what this role can actually support, instead of probing everything
  # on every element (a major part of the old multi-second scan).
  $patterns = @()
  $patternsKnown = $true
  $state = @{}
  $pattern = $null
  # Virtualized Start entries: Realize only when the item is not
  # already realized (offscreen or empty bounds) -- realizing every
  # taskbar/menu item on every scan burned the budget that the
  # pinned Custom entries needed, for no information gain.
  if ($source -in @('shell','menu','popup') -and
      $role -in @('ListItem','Custom') -and
      ($current.IsOffscreen -or $width -le 0 -or $height -le 0)) {
    try {
      $virt = $null
      if ($el.TryGetCurrentPattern(
          [System.Windows.Automation.VirtualizedItemPattern]::Pattern,
          [ref]$virt)) {
        try { $virt.Realize() } catch {}
      }
    } catch {}
  }
  if ($role -in @('Button','SplitButton','MenuItem','Hyperlink','ListItem',
                  'TreeItem','TabItem','CheckBox','RadioButton','Image',
                  'Custom')) {
    try {
      if ($el.TryGetCurrentPattern(
          [System.Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) {
        $patterns += 'Invoke'
      }
    } catch {}
  }
  # Each probe is a cross-process call and a 30-item menu used to pay
  # five of them per item, expiring the budget mid-menu (one scan
  # complete, the next truncated). Probe only what invoke would use:
  # Invoke first; ExpandCollapse where a submenu/state matters;
  # Selection/Toggle only when Invoke is absent (checkable items).
  if ($role -in @('MenuItem','Menu','ComboBox','SplitButton','TreeItem') -or
      ($role -in @('Button','Custom','ListItem') -and
       $patterns -notcontains 'Invoke')) {
    try {
      $pattern = $null
      if ($el.TryGetCurrentPattern(
          [System.Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$pattern)) {
        $patterns += 'ExpandCollapse'
        $state['expand_collapse'] = [string]$pattern.Current.ExpandCollapseState
      }
    } catch {}
  }
  # Selection state is diagnostic when Invoke exists; probing it on
  # every ListItem was a cross-process call per pinned app.
  if (($role -in @('ListItem','TreeItem') -and
       $patterns -notcontains 'Invoke') -or
      $role -in @('TabItem','RadioButton')) {
    try {
      $pattern = $null
      if ($el.TryGetCurrentPattern(
          [System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pattern)) {
        $patterns += 'SelectionItem'
        $state['selected'] = [bool]$pattern.Current.IsSelected
      }
    } catch {}
  }
  if ($role -eq 'CheckBox' -or
      ($role -in @('MenuItem','Button') -and $patterns -notcontains 'Invoke')) {
    try {
      $pattern = $null
      if ($el.TryGetCurrentPattern(
          [System.Windows.Automation.TogglePattern]::Pattern, [ref]$pattern)) {
        $patterns += 'Toggle'
        $state['toggle'] = [string]$pattern.Current.ToggleState
      }
    } catch {}
  }
  if ($patterns.Count -eq 0 -and $role -in @(
      'Button','SplitButton','MenuItem','ListItem','TreeItem','TabItem',
      'Hyperlink','Custom')) {
    try {
      $pattern = $null
      if ($script:LegacyPattern -and $el.TryGetCurrentPattern(
          $script:LegacyPattern, [ref]$pattern)) {
        $patterns += 'LegacyIAccessible'
      }
    } catch {}
  }
  if ($role -eq 'Custom' -and -not $label -and
      -not $current.AutomationId -and -not $isReplacement) {
    return 'skipped'  # unlabelled Custom can never render or resolve
  }
  $value = $null
  if ($current.IsPassword) {
    # Password check FIRST, before ValuePattern and above all before
    # TextPattern: a password field without ValuePattern used to leak
    # its text through the DocumentRange fallback below.
    $value = '[password]'
  } elseif ($hasEarlyValue) {
    $value = $earlyValue
  } elseif ($role -in @('Edit','ComboBox','Document')) {
    try {
      $valuePattern = $null
      if ($el.TryGetCurrentPattern(
          [System.Windows.Automation.ValuePattern]::Pattern, [ref]$valuePattern)) {
        $patterns += 'Value'
        $state['read_only'] = [bool]$valuePattern.Current.IsReadOnly
        $value = Cap-Text ([string]$valuePattern.Current.Value) 1000
      }
    } catch { $patternsKnown = $false }
    if ($null -eq $value -and $role -in @('Document','Edit')) {
      try {
        $textPattern = $null
        if ($el.TryGetCurrentPattern(
            [System.Windows.Automation.TextPattern]::Pattern, [ref]$textPattern)) {
          $patterns += 'Text'
          $value = $textPattern.DocumentRange.GetText(1000)
        }
      } catch { $patternsKnown = $false }
    }
  }
  $element = @{
    id = $runtimeId
    name = Cap-Text $(if ($current.Name) { [string]$current.Name }
                      else { $label }) 500
    name_source = $(if ($current.Name) { 'name' }
                    elseif ($labelOverride) { 'child-text' }
                    else { 'help' })
    role = $role
    automation_id = Cap-Text ([string]$current.AutomationId) 500
    class_name = Cap-Text ([string]$current.ClassName) 200
    native_handle = [int64]$current.NativeWindowHandle
    x = Safe-Int $bounds.X; y = Safe-Int $bounds.Y
    width = $width; height = $height
    enabled = [bool]$current.IsEnabled
    offscreen = [bool]$current.IsOffscreen
    focused = [bool]$current.HasKeyboardFocus
    password = [bool]$current.IsPassword
    value = $value
    patterns = $patterns
    patterns_known = [bool]$patternsKnown
    editable_unknown = [bool](-not $patternsKnown -and $role -in @('Edit','Document','ComboBox','Custom') -and -not $current.IsPassword)
    editable = [bool]($patterns -contains 'Value' -and -not $state['read_only'] -and -not $current.IsPassword)
    read_only = [bool]$state['read_only']
    state = $state
    access_key = Cap-Text ([string]$current.AccessKey) 100
    accelerator_key = Cap-Text ([string]$current.AcceleratorKey) 100
    help_text = Cap-Text ([string]$current.HelpText) 500
    depth = $depth
    source = $source
    surface = Get-SurfaceClass $surface
    duplicate_count = 0
  }
  if ($isReplacement) {
    $element.duplicate_count = [int]$existing.duplicate_count + 1
    foreach ($field in @($element.Keys)) {
      if ($field -notin @('source','depth','surface')) {
        $existing[$field] = $element[$field]
      }
    }
    return 'added'
  }
  [void]$script:elements.Add($element)
  $script:seen[$key] = $element
  $script:sourceCounts[$source] = [int]$script:sourceCounts[$source] + 1
  if ($surface -and $null -ne $script:surfaceCounts) {
    $script:surfaceCounts[$surface] =
      [int]$script:surfaceCounts[$surface] + 1
  }
  return 'added'
}

function Walk-Element($el, $depth, $source, $surface) {
  if ($null -eq $el) { return }
  if (Test-BudgetExpired $source $surface) { return }
  $maxDepth = [int]$script:depthCaps[$source]
  if ($depth -gt $maxDepth) { return }
  $script:visited += 1
  $script:visitedCounts[$source] = [int]$script:visitedCounts[$source] + 1
  if ($surface -and $null -ne $script:surfaceVisited) {
    $script:surfaceVisited[$surface] =
      [int]$script:surfaceVisited[$surface] + 1
  }
  if ($script:visited -ge $script:visitedCap) {
    Add-Truncation 'visited_cap'; return
  }
  $visitedCap = $script:visitedCaps[$source]
  if ($null -ne $visitedCap -and
      [int]$script:visitedCounts[$source] -ge $visitedCap) {
    Add-Truncation "visited_cap:$source"; return
  }
  if ($surface -and $null -ne $script:surfaceVisited) {
    $surfaceVisitedCap = $script:surfaceVisitedCaps[(Get-SurfaceClass $surface)]
    if ($null -ne $surfaceVisitedCap -and
        [int]$script:surfaceVisited[$surface] -ge $surfaceVisitedCap) {
      Add-Truncation "surface_visited_cap:$(Get-SurfaceClass $surface)"
      return
    }
    if ($source -eq 'shell' -and $script:shellVisitedReserve -gt 0) {
      $ownVisitedReserve = [int]$script:surfaceVisitedReserves[
        (Get-SurfaceClass $surface)]
      $shellVisitedLimit = [Math]::Max($ownVisitedReserve,
        [int]$script:visitedCaps['shell'] - $script:shellVisitedReserve)
      if ([int]$script:visitedCounts['shell'] -ge $shellVisitedLimit) {
        Add-Truncation "shell_visited_reserve:$(Get-SurfaceClass $surface)"
        return
      }
    }
  }
  try { $current = $el.Current } catch { return }
  $role = ''
  try {
    $role = [string]$current.ControlType.ProgrammaticName.Replace('ControlType.','')
  } catch {}
  $effectiveSource = $source
  if ($source -eq 'shell' -and $current.ClassName -eq 'SysListView32') {
    # The desktop icon list lives under Progman/WorkerW; label its
    # subtree desktop-list instead of scanning the root for the class.
    $effectiveSource = 'desktop-list'
  }
  $status = 'skipped'
  # Unnamed Custom/ListItem/Button/MenuItem in shell/menu/popup may
  # carry their label on a child Text (Start pinned apps): peek
  # boundedly instead of dropping the entry before Add-Element.
  $labelOverride = ''
  if (-not $current.Name -and -not $current.HelpText -and
      $effectiveSource -in @('shell','menu','popup','focused') -and
      $role -in @('Custom','ListItem','Button','MenuItem','SplitButton')) {
    $labelOverride = Get-ChildLabel $el
  }
  $customOk = ($role -ne 'Custom' -or $current.Name -or
    $current.HelpText -or $current.AutomationId -or $labelOverride)
  if ($depth -eq 0 -or
      ($script:interestingRoles.ContainsKey($role) -and $customOk) -or
      $current.ClassName -eq 'SysListView32') {
    $status = Add-Element $el $depth $effectiveSource $current $role `
      $surface $labelOverride
  }
  if ($depth -ge $maxDepth) { return }
  if ($status -eq 'offscreen' -and
      $effectiveSource -in @('foreground','next-foreground','desktop-list')) {
    return  # invisible subtree: do not spend budget inside it
  }
  # Shell/menu/popup containers routinely report offscreen from their
  # XAML island while their children are on screen: pruning there
  # amputated the taskbar/Start/menu subtrees scan-dependently.
  if ($script:leafRoles.ContainsKey($role)) { return }
  if ($role -eq 'MenuItem') {
    # A menu item's children are its submenu, present only when it can
    # expand; otherwise they are icon/text decoration.
    $expandable = $false
    try {
      $probe = $null
      $expandable = $el.TryGetCurrentPattern(
        [System.Windows.Automation.ExpandCollapsePattern]::Pattern,
        [ref]$probe)
    } catch {}
    if (-not $expandable) { return }
  }
  if ($role -in @('ListItem','TreeItem','TabItem','DataItem') -and
      $effectiveSource -notin @('menu','popup','shell')) {
    return  # row content is decoration; the row itself is the control
  }
  $breadthCap = [int]$script:breadthCaps[$effectiveSource]
  $childCount = 0
  try { $child = $script:walker.GetFirstChild($el) } catch {
    Add-Truncation "child_error:$effectiveSource"; return
  }
  while ($null -ne $child) {
    $childCount += 1
    if ($childCount -gt $breadthCap) {
      Add-Truncation "breadth_cap:$effectiveSource"
      Add-Omitted $effectiveSource $surface
      if ($effectiveSource -eq 'desktop-list') {
        $script:desktopOmittedUnknown = $true
      }
      break
    }
    if (Test-BudgetExpired $effectiveSource $surface) { break }
    Walk-Element $child ($depth + 1) $effectiveSource $surface
    # Once a cap is hit, stop walking siblings instead of paying a
    # cross-process Current call per remaining sibling to rediscover
    # it; the truncation is declared, not silent.
    $capReason = Test-CapsReached $effectiveSource $surface
    if ($capReason) { Add-Truncation $capReason; break }
    if (Test-BudgetExpired $effectiveSource $surface) { break }
    try { $child = $script:walker.GetNextSibling($child) } catch {
      Add-Truncation "sibling_error:$effectiveSource"; break
    }
  }
}

function Get-TopLevel {
  # Classify root children once. Menus, popups and every taskbar
  # (primary + each Shell_SecondaryTrayWnd) are returned separately so
  # callers process them before bulk foreground content. A popup is
  # any visible owned top-level window (GW_OWNER), a known popup class
  # (#32768 classic menu, ComboLBox dropdown, XAML popup bridge,
  # dialog, tooltip), a Menu/Popup/ToolTip control type, or a visible
  # tool window: the Windows 11 desktop context menu is an owned XAML
  # popup, not #32768 and not a child of the foreground window, so
  # foreground-only enumeration can never see its MenuItems.
  # ``windows`` metadata includes Brave, flagged as the control
  # browser and not movable by default, instead of dropping it.
  $menus = New-Object System.Collections.ArrayList
  $popups = New-Object System.Collections.ArrayList
  $shells = New-Object System.Collections.ArrayList
  $others = New-Object System.Collections.ArrayList
  $windows = New-Object System.Collections.ArrayList
  $foregroundEl = $null
  $foregroundKind = ''
  $foregroundIsControl = $false
  $nextCandidates = New-Object System.Collections.ArrayList
  $nextForegroundEl = $null
  $nextForegroundHwnd = [int64]0
  $nextForegroundTitle = ''
  $foregroundHwnd = [MuseControlUiaNative]::GetForegroundWindow()
  $shellClasses = @(
    'Progman','WorkerW','Shell_TrayWnd','Shell_SecondaryTrayWnd',
    'NotifyIconOverflowWindow','ShellExperienceHost','StartMenuExperienceHost',
    'SearchHost','Widgets','WidgetBoard','SearchMenuExperienceHost'
  )
  # Win11 Search/Widgets often hide behind a generic CoreWindow class;
  # the process identity is the reliable shell signal there.
  $shellProcesses = @{
    'searchhost' = 'SearchHost'; 'widgets' = 'Widgets'
    'widgetservice' = 'Widgets'
    'startmenuexperiencehost' = 'StartMenuExperienceHost'
    'shellexperiencehost' = 'ShellExperienceHost'
    'textinputhost' = 'ShellExperienceHost'
  }
  $menuClasses = @('#32768','ComboLBox')
  $popupClasses = @(
    'Microsoft.UI.Content.PopupWindowSiteBridge',
    'XamlExplorerHostIslandWindow','#32770','tooltips_class32'
  )
  $ignoreClasses = @('SysShadow','IME','MSCTFIME UI','Default IME','Shell_Dim')
  $script:processNames = @{}  # pid reuse must not resurrect old names
  # EnumWindows ground truth (same enumeration that detects Start):
  # UIA root children can miss the XAML Start host / a menu / a
  # window entirely, which made Custom entries and Porta qui rows
  # vanish scan-dependently. Parsed once, merged after the UIA walk.
  $enumByHandle = @{}
  $enumList = New-Object System.Collections.ArrayList
  try {
    foreach ($part in ([MuseControlUiaNative]::TopLevelWindowList() -split ';')) {
      if (-not $part) { continue }
      $f = $part -split '\|'
      if ($f.Count -lt 8) { continue }
      $enumTitle = ''
      if ($f.Count -ge 9 -and $f[8]) {
        try {
          $enumTitle = [System.Text.Encoding]::UTF8.GetString(
            [Convert]::FromBase64String($f[8]))
        } catch {}
      }
      $entry = @{
        handle = [int64]$f[0]; class_name = [string]$f[1]
        pid = [int]$f[2]; width = [int]$f[3]; height = [int]$f[4]
        visible = ($f[5] -eq '1'); cloaked = ($f[6] -eq '1')
        foreground = ($f[7] -eq '1'); title = (Cap-Text $enumTitle 500)
        x = $(if ($f.Count -ge 10) { [int]$f[9] } else { 0 })
        y = $(if ($f.Count -ge 11) { [int]$f[10] } else { 0 })
      }
      $enumByHandle[[int64]$f[0]] = $entry
      [void]$enumList.Add($entry)
    }
  } catch {}
  $seenHandles = @{}
  $closedShellSkipped = 0
  # v45 self-scan: handle pannello MUSE//CONTROL da EnumWindows,
  # prima del walk UIA. Menu/popup posseduti dal pannello e la sua
  # finestra non entrano negli elementi (restano in windows).
  $controlHandles = @{}
  foreach ($entry in $enumList) {
    if ([string]$entry.title -match 'MUSE//CONTROL') {
      $controlHandles[[int64]$entry.handle] = $true
    }
  }
  $top = Get-RootFirstChild
  $topCount = 0
  while ($null -ne $top) {
    $topCount += 1
    # Deadline + hard cap: enumerating top-level windows is a
    # cross-process call per window and must not eat the whole scan
    # (or invoke) budget before menus/shell are even reached.
    if ($topCount -gt 400) { Add-Truncation 'toplevel_cap'; break }
    if (Test-BudgetExpired 'toplevel') { break }
    try {
      $current = $top.Current
      $className = Cap-Text ([string]$current.ClassName) 200
      if ($className -notin $ignoreClasses) {
        $handle = [IntPtr]$current.NativeWindowHandle
        if ($handle -ne [IntPtr]::Zero) {
          $seenHandles[[int64]$handle] = $true
        }
        $isForeground = ($handle -eq $foregroundHwnd)
        $visible = $true; $minimized = $false; $owner = [IntPtr]::Zero
        $exStyle = 0
        if ($handle -ne [IntPtr]::Zero) {
          try { $visible = [MuseControlUiaNative]::IsWindowVisible($handle) } catch {}
          try { $minimized = [MuseControlUiaNative]::IsIconic($handle) } catch {}
          try { $owner = [MuseControlUiaNative]::GetWindow($handle, 4) } catch {}
          try { $exStyle = [MuseControlUiaNative]::GetWindowLong($handle, -20) } catch {}
        }
        $isToolWindow = (($exStyle -band 0x80) -ne 0)
        $isAppWindow = (($exStyle -band 0x40000) -ne 0)
        $controlType = $current.ControlType
        $processName = Get-ProcessName $current.ProcessId
        $isMenu = ($className -in $menuClasses -or
          $controlType -eq [System.Windows.Automation.ControlType]::Menu)
        $isShell = ($className -in $shellClasses -or
          $shellProcesses.ContainsKey($processName))
        $surfaceClass = $className
        if ($className -notin $shellClasses -and
            $shellProcesses.ContainsKey($processName)) {
          $surfaceClass = $shellProcesses[$processName]
        }
        $isPopup = (-not $isMenu -and -not $isShell -and $visible -and (
          $className -in $popupClasses -or
          $controlType -eq [System.Windows.Automation.ControlType]::ToolTip -or
          ($owner -ne [IntPtr]::Zero) -or
          ($isToolWindow -and -not $isAppWindow -and -not $isForeground)))
        $kind = 'window'
        # v38: host XAML cloaked non-foreground = chiuso a qualsiasi
        # dimensione (menu Nuovo/switcher Alt+Tab/Start fantasma).
        # Prima solo shell piccola era saltata: i Custom residui e
        # popupMenuOpen sopprimevano Porta qui. Foreground = apertura.
        $enumInfoTop = $enumByHandle[[int64]$handle]
        $cloakedClosed = (-not $isForeground -and $null -ne $enumInfoTop -and
          [bool]$enumInfoTop.cloaked)
        $enumTitleTop = if ($null -ne $enumInfoTop) {
          [string]$enumInfoTop.title } else { '' }
        $isControlTop = ($controlHandles.ContainsKey([int64]$handle) -or
          ([string]$current.Name -match 'MUSE//CONTROL') -or
          ($enumTitleTop -match 'MUSE//CONTROL'))
        if ($isControlTop -and $handle -ne [IntPtr]::Zero) {
          $controlHandles[[int64]$handle] = $true
        }
        $ownedByControl = ($owner -ne [IntPtr]::Zero -and
          $controlHandles.ContainsKey([int64]$owner))
        if ($isControlTop -or $ownedByControl) {
          # v47 finestra controllo pinnata: mai scope scan, anche
          # foreground/popup. Resta solo nei metadati windows.
          $kind = 'control'; $closedShellSkipped += 1
        }
        elseif ($cloakedClosed -and ($isMenu -or $isPopup)) {
          $kind = 'closed-popup'; $closedShellSkipped += 1
        }
        elseif ($isMenu) { $kind = 'menu'; [void]$menus.Add($top) }
        elseif ($isPopup) { $kind = 'popup'; [void]$popups.Add($top) }
        elseif ($isShell) {
          $kind = 'shell'
          # A closed/cloaked Start/Search/Widgets/ShellExperience
          # host stays in the tree with its last items: walking it
          # emitted ghost Custom entries and burned the shell budget
          # on every scan. Foreground (opening animation) still walks.
          $enumInfo = $enumByHandle[[int64]$handle]
          $closedHost = ($surfaceClass -in @(
              'StartMenuExperienceHost','ShellExperienceHost',
              'SearchHost','Widgets','WidgetBoard',
              'SearchMenuExperienceHost','NotifyIconOverflowWindow') -and
            -not $isForeground -and $null -ne $enumInfo -and
            (-not $enumInfo.visible -or
             $enumInfo.width -lt 40 -or $enumInfo.height -lt 40 -or
             ($enumInfo.cloaked -and -not ($enumInfo.visible -and
               $enumInfo.width -ge 120 -and $enumInfo.height -ge 80))))
          if ($closedHost) {
            $closedShellSkipped += 1
          } else {
            [void]$shells.Add(@{ el = $top; surface_class = $surfaceClass
              class_name = $className; handle = [int64]$handle })
          }
        }
        elseif ($isForeground) { $kind = 'foreground' }
        else {
          [void]$others.Add($top)
          if ($visible -and -not $minimized -and -not $cloakedClosed) {
            [void]$nextCandidates.Add(@{
              el = $top; handle = [int64]$handle
              title = Cap-Text ([string]$current.Name) 500
              process_name = $processName; class_name = $className })
          }
        }
        if ($isForeground) {
          $foregroundEl = $top
          $foregroundKind = $kind
          $fgTitle = (Cap-Text ([string]$current.Name) 500).ToLowerInvariant()
          # Known process wins over the title heuristic: a Notepad
          # window titled '...Brave...' is not the control browser.
          $fgIsBrave = if ($processName) {
            Test-IsBraveProcess $processName
          } else { $fgTitle.Contains('brave') }
          $foregroundIsControl = [bool]($isControlTop -or $ownedByControl -or $fgTitle.Contains('muse//control'))
        }
        $title = Cap-Text ([string]$current.Name) 500
        if ($visible -and $title) {
          if ($windows.Count -ge 120) {
            Add-Truncation 'windows_cap'
          } else {
            $bounds = $current.BoundingRectangle
            $lowered = $title.ToLowerInvariant()
            $isBrave = if ($processName) {
              Test-IsBraveProcess $processName
            } else { $lowered.Contains('brave') }
            $isControl = [bool]($isControlTop -or $ownedByControl -or $lowered.Contains('muse//control'))
            [void]$windows.Add(@{
              title = $title; name = $title
              class_name = $className
              native_handle = [int64]$handle
              pid = [int]$current.ProcessId
              process_name = $processName
              x = Safe-Int $bounds.X; y = Safe-Int $bounds.Y
              width = Safe-Int $bounds.Width; height = Safe-Int $bounds.Height
              foreground = [bool]$isForeground
              visible = [bool]$visible
              minimized = [bool]$minimized
              owner_handle = [int64]$owner
              kind = $kind
              is_popup = [bool]($isMenu -or $isPopup)
              is_shell = [bool]$isShell
              is_brave = [bool]$isBrave
              is_control_browser = [bool]($isBrave -and $isControl)
              is_control_window = [bool]$isControl
              movable = [bool](-not $isControl -and -not $isMenu -and
                -not $isPopup -and -not $isShell)
              external = [bool](-not $isControl)
              maximized = $false
            })
          }
        }
      }
    } catch {}
    try { $top = $script:walker.GetNextSibling($top) } catch {
      Add-Truncation 'toplevel_sibling_error'; break
    }
  }
  # Merge EnumWindows surfaces/windows the UIA root walk missed.
  $enumAdded = 0
  foreach ($entry in $enumList) {
    if ($enumAdded -ge 40) { break }
    # Process lookup per titled window is cross-process work: the
    # merge must respect the same deadline as the UIA walk, or a
    # desktop with many windows eats the scan/invoke budget here.
    if (Test-BudgetExpired 'toplevel') { break }
    if ($seenHandles.ContainsKey([int64]$entry.handle)) { continue }
    if (-not $entry.visible -or $entry.cloaked) { continue }
    if ($entry.width -lt 40 -or $entry.height -lt 40) { continue }
    if ($entry.class_name -in $ignoreClasses) { continue }
    # Process lookup only where it can change classification:
    # titled windows, known shell/menu/popup classes, and generic
    # XAML classes that can hide a shell process.
    if (-not $entry.title -and
        $entry.class_name -notin $shellClasses -and
        $entry.class_name -notin $menuClasses -and
        $entry.class_name -notin $popupClasses -and
        $entry.class_name -notin @(
          'Windows.UI.Core.CoreWindow',
          'Microsoft.UI.Content.DesktopChildSiteBridge')) { continue }
    $entryProcess = Get-ProcessName $entry.pid
    $entryIsShell = ($entry.class_name -in $shellClasses -or
      $shellProcesses.ContainsKey($entryProcess))
    $entrySurface = $entry.class_name
    if ($entry.class_name -notin $shellClasses -and
        $shellProcesses.ContainsKey($entryProcess)) {
      $entrySurface = $shellProcesses[$entryProcess]
    }
    $entryIsMenu = ($entry.class_name -in $menuClasses)
    $entryIsPopup = ($entry.class_name -in $popupClasses)
    if ($entryIsShell -or $entryIsMenu -or $entryIsPopup) {
      try {
        $recovered = [System.Windows.Automation.AutomationElement]::FromHandle(
          [IntPtr][int64]$entry.handle)
      } catch { $recovered = $null }
      if ($null -eq $recovered) { continue }
      if ($entryIsShell) {
        [void]$shells.Add(@{ el = $recovered
          surface_class = $entrySurface
          class_name = $entry.class_name; handle = [int64]$entry.handle })
      } elseif ($entryIsMenu) {
        [void]$menus.Add($recovered)
      } else {
        [void]$popups.Add($recovered)
      }
      $enumAdded += 1
      if ($entry.foreground -and $null -eq $foregroundEl) {
        $foregroundEl = $recovered
        $foregroundKind = if ($entryIsShell) { 'shell' }
          elseif ($entryIsMenu) { 'menu' } else { 'popup' }
      }
      continue
    }
    if ($entry.title -and $windows.Count -lt 120) {
      $lowered = $entry.title.ToLowerInvariant()
      $isBrave = if ($entryProcess) {
        Test-IsBraveProcess $entryProcess
      } else { $lowered.Contains('brave') }
      $isControl = [bool]($controlHandles.ContainsKey([int64]$entry.handle) -or $lowered.Contains('muse//control'))
      [void]$windows.Add(@{
        title = $entry.title; name = $entry.title
        class_name = $entry.class_name
        native_handle = [int64]$entry.handle
        pid = [int]$entry.pid; process_name = $entryProcess
        x = [int]$entry.x; y = [int]$entry.y
        width = [int]$entry.width; height = [int]$entry.height
        foreground = [bool]$entry.foreground
        visible = $true; minimized = $false; owner_handle = 0
        kind = 'window'; is_popup = $false; is_shell = $false
        is_brave = [bool]$isBrave
        is_control_browser = [bool]($isBrave -and $isControl)
        is_control_window = [bool]$isControl
        movable = [bool](-not $isControl)
        external = [bool](-not $isControl); maximized = $false
      })
      $enumAdded += 1
    }
  }
  if ($foregroundIsControl) {
    # v47: foreground = pannello self. Il budget foreground va alla
    # prossima finestra app in z-order (non shell/menu/controllo),
    # preferendo non-browser; shell/Desktop restano prioritari.
    $orderedNext = @($nextCandidates | Sort-Object -Property @{
      Expression = {
        if (Test-IsBraveProcess ([string]$_.process_name)) { 1 } else { 0 }
      } })
    foreach ($candidate in $orderedNext) {
      if ([int64]$candidate.handle -eq [int64]$foregroundHwnd) { continue }
      if ($controlHandles.ContainsKey([int64]$candidate.handle)) { continue }
      $nextForegroundEl = $candidate.el
      $nextForegroundHwnd = [int64]$candidate.handle
      $nextForegroundTitle = [string]$candidate.title
      break
    }
  }
  if ($null -ne $script:debug -and
      ($closedShellSkipped -gt 0 -or $enumAdded -gt 0)) {
    [void]$script:debug.Add(
      "enum_merge added $enumAdded closed_shell_skipped $closedShellSkipped")
  }
  return @{
    menus = $menus; popups = $popups; shells = $shells; others = $others
    windows = $windows
    foreground = $foregroundEl; foreground_kind = $foregroundKind
    foreground_is_control = [bool]$foregroundIsControl
    foreground_hwnd = [int64]$foregroundHwnd
    closed_shell_skipped = $closedShellSkipped
    enum_added = $enumAdded
    control_handles = @($controlHandles.Keys)
    next_foreground = $nextForegroundEl
    next_foreground_hwnd = [int64]$nextForegroundHwnd
    next_foreground_title = $nextForegroundTitle
  }
}


function Get-Monitors {
  $monitors = New-Object System.Collections.ArrayList
  try {
    foreach ($part in ([MuseControlUiaNative]::MonitorList() -split ';')) {
      if (-not $part) { continue }
      $fields = $part -split ','
      if ($fields.Count -lt 5) { continue }
      [void]$monitors.Add(@{
        left = [int]$fields[0]; top = [int]$fields[1]
        x = [int]$fields[0]; y = [int]$fields[1]
        width = [int]$fields[2]; height = [int]$fields[3]
        primary = ($fields[4] -eq '1')
        index = $monitors.Count
      })
    }
  } catch {}
  $virtual = $null
  try {
    $virtual = @{
      left = [MuseControlUiaNative]::GetSystemMetrics(76)
      top = [MuseControlUiaNative]::GetSystemMetrics(77)
      width = [MuseControlUiaNative]::GetSystemMetrics(78)
      height = [MuseControlUiaNative]::GetSystemMetrics(79)
    }
    $virtual['x'] = $virtual.left; $virtual['y'] = $virtual.top
  } catch {}
  return @{ monitors = $monitors; virtual_screen = $virtual }
}

function Set-PhaseDeadline($budget, $sliceMs, $reserveAfterMs) {
  # v43 piano ripartito (budget 2200): focused 100, finestre 300,
  # menu 260, popup 140, shell 700, foreground/Edit 600, margine 100.
  # Una fase puo' prendere in prestito tempo inutilizzato ma MAI la
  # riserva minima delle successive: shell non lascia piu' 176 ms a
  # foreground/Edit. Slice scalate proporzionalmente al budget.
  $elapsed = $script:stopwatch.ElapsedMilliseconds
  $scale = $budget / 2200.0
  $slice = [int]($sliceMs * $scale)
  $reserve = [int]($reserveAfterMs * $scale)
  # v44 pavimento reale: mai elapsed+1 (budget:<fase> garantito).
  $minSlice = [Math]::Max(40, [int]($sliceMs * $scale * 0.5))
  $deadline = [Math]::Min($budget - $reserve,
    [Math]::Max($elapsed + $slice, $elapsed + 40))
  $script:phaseDeadlineMs = [Math]::Min($budget,
    [Math]::Max($elapsed + $minSlice, $deadline))
}

function Get-UiTree($params) {
  $budget = 1400
  try { if ($params -and $params.budget_ms) { $budget = [int]$params.budget_ms } } catch {}
  if ($budget -lt 200) { $budget = 200 }
  if ($budget -gt 8000) { $budget = 8000 }
  $script:budgetMs = $budget
  $script:phaseDeadlineMs = $budget
  $script:stopwatch = [System.Diagnostics.Stopwatch]::StartNew()
  $script:elements = New-Object System.Collections.ArrayList
  $script:seen = @{}
  $script:truncated = $false
  $script:truncationReasons = New-Object System.Collections.ArrayList
  $script:softTruncationReasons = New-Object System.Collections.ArrayList
  $script:debug = New-Object System.Collections.ArrayList
  $script:sourceCounts = @{}
  $script:visitedCounts = @{}
  $script:surfaceCounts = @{}
  $script:surfaceVisited = @{}
  $script:shellReserve = 0
  $script:shellVisitedReserve = 0
  $script:visited = 0
  $script:skippedOffscreen = 0
  $script:omittedCounts = @{}
  $script:desktopOmittedUnknown = $false
  # Fresh walker/root every scan: a stale root returns empty trees.
  [void](Reset-UiaRoot)
  [void]$script:debug.Add("dpi_awareness ${script:dpiAwareness}")
  Set-PhaseDeadline $budget 300 1900
  $top = Get-TopLevel
  [void]$script:debug.Add(
    "top menus $($top.menus.Count) popups $($top.popups.Count) " +
    "shells $($top.shells.Count) others $($top.others.Count) " +
    "windows $($top.windows.Count) foreground $($top.foreground_kind) " +
    "control=$($top.foreground_is_control) next=$($top.next_foreground_title)")
  $focused = $null
  try {
    $focusedElement = [System.Windows.Automation.AutomationElement]::FocusedElement
    if ($focusedElement) {
      $fc = $focusedElement.Current
      $focused = @{
        name = Cap-Text ([string]$fc.Name) 500
        role = Get-Role $focusedElement
        automation_id = Cap-Text ([string]$fc.AutomationId) 500
        class_name = Cap-Text ([string]$fc.ClassName) 200
      }
      # Contaminazione workspace: se il focus è nel browser di
      # controllo, il walk 'focused' raccoglie i controlli DOM della
      # pagina (select Esegui, ListItem job) e li spaccia per
      # semantica desktop. Browser = mai walk focused.
      $focusedProcess = Get-ProcessName $fc.ProcessId
      # v45: focus dentro il pannello = antenato handle MUSE//CONTROL
      # da EnumWindows, anche se il nome del controllo DOM e' comune
      # (Esegui, Cerca): mai walk focused del self.
      $focusedIsSelf = $false
      if ($focusedProcess -in @('brave','chrome','msedge','firefox',
          'opera','vivaldi','arc')) {
        try {
          $ancestorHandles = Get-AncestorHandles $focusedElement
          foreach ($part in ([MuseControlUiaNative]::TopLevelWindowList() -split ';')) {
            $f = $part -split '\|'
            if ($f.Count -ge 9 -and $f[8]) {
              $t = [System.Text.Encoding]::UTF8.GetString(
                [Convert]::FromBase64String($f[8]))
              if ($t -match 'MUSE//CONTROL' -and
                  $ancestorHandles.ContainsKey([int64]$f[0])) {
                $focusedIsSelf = $true; break
              }
            }
          }
        } catch {}
      }
      $focusedAid = [string]$fc.AutomationId
      if ($focusedIsSelf -or
          ($top.foreground_is_control -and $focusedProcess -in @(
            'brave','chrome','msedge','firefox','opera','vivaldi','arc')) -or
          $focusedAid -match '^ws[A-Z]' -or $focusedAid -eq 'moveHere' -or
          ($focusedProcess -in @('brave','chrome','msedge','firefox',
          'opera','vivaldi','arc') -and
          (([string]$fc.Name) -match 'MUSE//CONTROL' -or
           ([string]$fc.Name) -match '^(Button|Edit|MenuItem|ListItem|Custom|SplitButton|ComboBox):'))) {
        [void]$script:debug.Add(
          "focused_skipped_browser $focusedProcess")
      } else {
        Set-PhaseDeadline $budget 100 2000
        Walk-Element $focusedElement 0 'focused'
      }
    }
  } catch {}
  # Priority order is the point, with a phase deadline each: open
  # menus/popups first, then the foreground window element itself (so
  # its title is known even if bulk collection truncates), taskbars
  # and desktop list, then foreground content. Background windows are
  # title-only by declaration (see limits), never bulk-scanned.
  # Reserved slices, not first-come-first-served: menus/popups may
  # not starve the shell (Start/taskbar) and the shell may not starve
  # the foreground. Deadlines are relative to phase start (capped to
  # reserve later phases): absolute deadlines meant a slow top-level
  # enumeration left menus an expired deadline and zero items, which
  # is why consecutive scans alternated 0/N renderable.
  Set-PhaseDeadline $budget 260 1540
  foreach ($menu in $top.menus) {
    if (Test-BudgetExpired 'menu') { break }
    Walk-Element $menu 0 'menu'
  }
  Set-PhaseDeadline $budget 140 1400
  foreach ($popup in $top.popups) {
    if (Test-BudgetExpired 'popup') { break }
    Walk-Element $popup 0 'popup'
  }
  $script:phaseDeadlineMs = $budget
  if ($null -ne $top.foreground -and $top.foreground_kind -eq 'foreground' -and
      -not $top.foreground_is_control) {
    [void](Add-Element $top.foreground 0 'foreground' $null '')
  } elseif ($top.foreground_is_control -and
      $null -ne $top.next_foreground) {
    [void](Add-Element $top.next_foreground 0 'next-foreground' $null '')
  }
  $foregroundReserve = if ($top.foreground_is_control -and
      $null -eq $top.next_foreground) { 150 }
    elseif ($top.foreground_is_control) { 500 } else { 700 }
  Set-PhaseDeadline $budget 900 $foregroundReserve
  # Shell order matters: Start menu and taskbars before Progman/
  # WorkerW, whose desktop icon list used to consume the shell cap
  # and budget before the Start button was ever reached. Each surface
  # also has its own cap, and reserves guarantee later surfaces a
  # share of the shared shell cap/visited budget.
  $orderedShells = New-Object System.Collections.ArrayList
  # v44: tray/Start PRIMA delle superfici secondarie; budget piccolo
  # salta Widgets/Search/overflow (dichiarato), niente scaling lineare
  # che affama Start/Edit.
  $shellOrder = @('Shell_TrayWnd','StartMenuExperienceHost',
      'Shell_SecondaryTrayWnd','ShellExperienceHost',
      'SearchHost','SearchMenuExperienceHost','Widgets','WidgetBoard',
      'NotifyIconOverflowWindow','Progman','WorkerW')
  if ($budget -lt 1200) {
    $shellOrder = @('Shell_TrayWnd','StartMenuExperienceHost',
      'Shell_SecondaryTrayWnd','Progman','WorkerW')
    [void]$script:debug.Add('shell secondary skipped small budget')
  }
  foreach ($shellClass in $shellOrder) {
    foreach ($shell in $top.shells) {
      if ([string]$shell.surface_class -eq $shellClass) {
        [void]$orderedShells.Add($shell)
      }
    }
  }
  # v45 budget shell: tray/Start/Search prima, foreground/Edit
  # subito dopo, Desktop (Progman/WorkerW) e secondarie con il
  # residuo: il Desktop non affama piu' Start/Edit e gli omessi
  # sono conteggiati sotto.
  $priorityShells = New-Object System.Collections.ArrayList
  $deferredShells = New-Object System.Collections.ArrayList
  foreach ($shell in $orderedShells) {
    if ([string]$shell.surface_class -in @(
        'Progman','WorkerW','Widgets','WidgetBoard',
        'NotifyIconOverflowWindow')) {
      [void]$deferredShells.Add($shell)
    } else {
      [void]$priorityShells.Add($shell)
    }
  }
  $orderedShells = $priorityShells
  for ($shellIndex = 0; $shellIndex -lt $orderedShells.Count; $shellIndex++) {
    if (Test-BudgetExpired 'shell') { break }
    $shell = $orderedShells[$shellIndex]
    $reserve = 0; $visitedReserve = 0
    for ($later = $shellIndex + 1; $later -lt $orderedShells.Count; $later++) {
      $laterClass = [string]$orderedShells[$later].surface_class
      $reserve += [int]$script:surfaceReserves[$laterClass]
      $visitedReserve += [int]$script:surfaceVisitedReserves[$laterClass]
    }
    $script:shellReserve = $reserve
    $script:shellVisitedReserve = $visitedReserve
    $surface = "$($shell.surface_class)|$($shell.handle)"
    $slice = $script:surfaceSliceMs[[string]$shell.surface_class]
    if (-not $slice) { $slice = 35 }
    # Deadline superficie: non oltre la riserva foreground (700 ms).
    $surfElapsed = $script:stopwatch.ElapsedMilliseconds
    $laterSliceMs = 0
    for ($later = $shellIndex + 1; $later -lt $orderedShells.Count; $later++) {
      $ls = $script:surfaceSliceMs[[string]$orderedShells[$later].surface_class]
      if ($ls) { $laterSliceMs += [int]$ls }
    }
    $script:phaseDeadlineMs = [Math]::Min(
      $budget - [int](($foregroundReserve + $laterSliceMs) * $budget / 2200.0),
      $surfElapsed + [int]($slice * $budget / 2200.0))
    if ($script:phaseDeadlineMs -lt $surfElapsed + 30) {
      $script:phaseDeadlineMs = [Math]::Min($budget, $surfElapsed + 30)
    }
    Walk-Element $shell.el 0 'shell' $surface
  }
  $script:shellReserve = 0
  $script:shellVisitedReserve = 0
  # v47 ordine: shell prioritaria, Desktop, poi foreground/next.
  # Il pannello self non consuma slice foreground; se non c'e' una
  # prossima app la riserva torna a shell/Desktop.
  $desktopShells = @($deferredShells | Where-Object {
    [string]$_.surface_class -in @('Progman','WorkerW') })
  $secondaryShells = @($deferredShells | Where-Object {
    [string]$_.surface_class -notin @('Progman','WorkerW') })
  Set-PhaseDeadline $budget 250 $foregroundReserve
  foreach ($shell in $desktopShells) {
    $surface = "$($shell.surface_class)|$($shell.handle)"
    if (Test-BudgetExpired 'shell' $surface) {
      Add-Omitted 'shell' $surface
      $script:desktopOmittedUnknown = $true
      continue
    }
    Walk-Element $shell.el 0 'shell' $surface
  }
  Set-PhaseDeadline $budget 600 100
  if ($top.foreground_is_control) {
    if ($null -ne $top.next_foreground) {
      Walk-Element $top.next_foreground 0 'next-foreground'
    } else {
      [void]$script:debug.Add(
        'foreground control: nessuna prossima app, budget a shell/Desktop')
    }
  } elseif ($null -ne $top.foreground -and
      $top.foreground_kind -eq 'foreground') {
    Walk-Element $top.foreground 0 'foreground'
  }
  $script:phaseDeadlineMs = $budget
  foreach ($shell in $secondaryShells) {
    $surface = "$($shell.surface_class)|$($shell.handle)"
    if (Test-BudgetExpired 'shell' $surface) {
      Add-Omitted 'shell' $surface
      continue
    }
    Walk-Element $shell.el 0 'shell' $surface
  }
  foreach ($shell in $top.shells) {
    if ($priorityShells -notcontains $shell -and
        $deferredShells -notcontains $shell) {
      # Secondarie saltate a budget piccolo: omesse dichiarate.
      Add-Omitted 'shell' "$($shell.surface_class)|$($shell.handle)"
      [void]$script:debug.Add(
        "shell surface omitted $($shell.surface_class)")
    }
  }
  foreach ($other in $top.others) {
    if (Test-BudgetExpired 'window') { break }
    [void](Add-Element $other 0 'window' $null '')
  }
  $geometry = Get-Monitors
  $script:stopwatch.Stop()
  [void]$script:debug.Add(
    "visited $($script:visited) skipped_offscreen $($script:skippedOffscreen)")
  # Icone Desktop soltanto: il contenitore SysListView32/List
  # non e' un'icona (14 file + contenitore = falso 15/15).
  $desktopListShown = @($script:elements | Where-Object {
    $_.source -eq 'desktop-list' -and
    $_.class_name -ne 'SysListView32' -and $_.role -ne 'List'
  }).Count
  return @{
    supported = $true
    platform = 'Windows'
    focused = $focused
    elements = @($script:elements)
    windows = @($top.windows)
    monitors = @($geometry.monitors)
    virtual_screen = $geometry.virtual_screen
    truncated = [bool]$script:truncated
    truncation_reasons = @($script:truncationReasons)
    soft_truncation_reasons = @($script:softTruncationReasons)
    debug = @($script:debug)
    source_counts = $script:sourceCounts
    surface_counts = $script:surfaceCounts
    dpi_awareness = $script:dpiAwareness
    visited = [int]$script:visited
    skipped_offscreen = [int]$script:skippedOffscreen
    omitted_counts = $script:omittedCounts
    # v48 Desktop fonte unica: shown/omitted/total dichiarati
    # insieme dallo stesso walk; desktop_* alias identici.
    desktop_list_shown = [int]$desktopListShown
    desktop_list_omitted = [int]$script:omittedCounts['desktop-list']
    desktop_list_total = [int]$desktopListShown + [int]$script:omittedCounts['desktop-list']
    desktop_omitted = [int]$script:omittedCounts['desktop-list']
    desktop_omitted_unknown = [bool]$script:desktopOmittedUnknown
    desktop_shown = [int]$desktopListShown
    scan_schema = 51
    foreground_handle = $top.foreground_hwnd
    foreground_kind = $top.foreground_kind
    foreground_is_control = [bool]$top.foreground_is_control
    control_handles = @($top.control_handles)
    next_foreground_handle = [int64]$top.next_foreground_hwnd
    next_foreground_title = [string]$top.next_foreground_title
    scan_target_kind = $(if ($top.foreground_is_control -and
        $null -ne $top.next_foreground) { 'next-foreground' }
      elseif ($top.foreground_is_control) { 'shell-desktop' }
      else { [string]$top.foreground_kind })
    elapsed_ms = [int]$script:stopwatch.ElapsedMilliseconds
    limits = @{
      budget_ms = $budget
      total_cap = $script:totalCap
      visited_cap = $script:visitedCap
      source_caps = $script:sourceCaps
      visited_caps = $script:visitedCaps
      depth_caps = $script:depthCaps
      breadth_caps = $script:breadthCaps
      surface_caps = $script:surfaceCaps
      surface_reserves = $script:surfaceReserves
      background_windows = 'title-only'
      root_scan = $false
    }
  }
}

# --- semantic invoke -------------------------------------------------------
function Test-AncestorHandle($el, $handle) {
  if (-not $handle) { return $true }
  $node = $el
  for ($i = 0; $i -lt 14 -and $null -ne $node; $i++) {
    try {
      if ([int64]$node.Current.NativeWindowHandle -eq [int64]$handle) {
        return $true
      }
    } catch { return $false }
    try { $node = $script:walker.GetParent($node) } catch { return $false }
  }
  return $false
}

function Describe-Candidate($el, $scope) {
  try {
    $current = $el.Current
  } catch {
    return @{
      id = Get-RuntimeId $el; name = ''; role = ''; automation_id = ''
      class_name = ''; x = 0; y = 0; width = 0; height = 0
      enabled = $false; offscreen = $true; scope = $scope
      stale = $true
    }
  }
  $bounds = $current.BoundingRectangle
  return @{
    id = Get-RuntimeId $el
    name = Cap-Text ([string]$current.Name) 500
    role = Get-Role $el
    automation_id = Cap-Text ([string]$current.AutomationId) 500
    class_name = Cap-Text ([string]$current.ClassName) 200
    x = Safe-Int $bounds.X; y = Safe-Int $bounds.Y
    width = Safe-Int $bounds.Width; height = Safe-Int $bounds.Height
    enabled = [bool]$current.IsEnabled
    offscreen = [bool]$current.IsOffscreen
    scope = $scope
  }
}

function Normalize-UiName($value) {
  # Win32 menu names carry '&' mnemonics ('&Apri'); the page label and
  # the tree display_name do not. Compare normalized on both sides.
  $text = ([string]$value).Replace('&', '')
  $text = [regex]::Replace($text, '\s+', ' ').Trim()
  # v44 prefissi ruolo ricorsivi da overlay re-importato.
  while ($text -match '^(Button|Edit|MenuItem|ListItem|Custom|SplitButton|ComboBox|Document|Text|Hyperlink|TabItem|CheckBox|RadioButton|TreeItem|DataItem|HeaderItem|Menu|List|Tree):\s+') {
    $text = $text.Substring($Matches[0].Length)
  }
  # Marcatore duplicato pagina (voce 1/2, voce 2/2): non identita'.
  $text = [regex]::Replace($text, '\s+\d+\s*/\s*\d+\s*$', '')
  return $text.ToLowerInvariant()
}

function Test-StartOpen($fast) {
  # Primary: EnumWindows process+class (the UIA root children can
  # miss the XAML host entirely -- false-negative verification with
  # Start visibly open). Signal strength matters: foreground host is
  # open even while DWM still reports it cloaked during the opening
  # animation (cloaked must not veto foreground), keyboard focus
  # inside the Start process is open even when the island child
  # window handle differs from the host handle, and only the
  # visibility-only signal requires not-cloaked + real size.
  $startHandles = @{}
  try {
    foreach ($part in ([MuseControlUiaNative]::TopLevelWindowList() -split ';')) {
      if (-not $part) { continue }
      $f = $part -split '\|'
      if ($f.Count -lt 8) { continue }
      if ($f[1] -ne 'StartMenuExperienceHost') {
        $procName = Get-ProcessName ([int]$f[2])
        if ($procName -ne 'startmenuexperiencehost') { continue }
      }
      $startHandles[[int64]$f[0]] = $true
      $w = [int]$f[3]; $h = [int]$f[4]
      $visible = $f[5] -eq '1'; $cloaked = $f[6] -eq '1'
      $isForeground = $f[7] -eq '1'
      if ($isForeground -and $w -ge 40 -and $h -ge 40) { return $true }
      if (-not $cloaked -and $visible -and $w -ge 80 -and $h -ge 60) {
        return $true
      }
    }
  } catch {}
  # Focus signal by process, not only by handle equality: the XAML
  # island child that holds focus often has a different native
  # handle from the StartMenuExperienceHost top-level window.
  try {
    $focused = [System.Windows.Automation.AutomationElement]::FocusedElement
    if ($null -ne $focused) {
      $focusedProcess = Get-ProcessName $focused.Current.ProcessId
      if ($focusedProcess -eq 'startmenuexperiencehost') { return $true }
      $focusedHandles = Get-AncestorHandles $focused
      foreach ($handle in @($focusedHandles.Keys)) {
        if ($startHandles.ContainsKey([int64]$handle)) { return $true }
      }
    }
  } catch {}
  if ($fast) { return $false }
  # Full UIA fallback (final check only; polling uses the fast path
  # so verification itself does not eat the toggle wait).
  $foregroundHwnd = [MuseControlUiaNative]::GetForegroundWindow()
  try {
    $top = Get-RootFirstChild
    $count = 0
    while ($null -ne $top) {
      $count += 1
      if ($count -gt 400) { break }
      try {
        $current = $top.Current
        $procName = Get-ProcessName $current.ProcessId
        if ([string]$current.ClassName -eq 'StartMenuExperienceHost' -or
            $procName -eq 'startmenuexperiencehost') {
          $bounds = $current.BoundingRectangle
          $handle = [IntPtr]$current.NativeWindowHandle
          $visible = ($handle -ne [IntPtr]::Zero) -and
            [MuseControlUiaNative]::IsWindowVisible($handle)
          $isForeground = ($handle -ne [IntPtr]::Zero -and
            $handle -eq $foregroundHwnd)
          if ($bounds.Width -gt 80 -and $bounds.Height -gt 80 -and
              ($isForeground -or
               ($visible -and -not $current.IsOffscreen -and
                $bounds.Height -gt 160))) {
            return $true
          }
        }
      } catch {}
      try { $top = $script:walker.GetNextSibling($top) } catch { break }
    }
  } catch {}
  return $false
}

function Wait-StartToggle($wasOpen, $timeoutMs) {
  # Poll fast, decide with one full check: a slow full UIA walk per
  # 50 ms poll delayed the very transition being verified.
  $watch = [System.Diagnostics.Stopwatch]::StartNew()
  while ($true) {
    $open = Test-StartOpen $true
    if ($open -ne $wasOpen) { return $open }
    if ($watch.ElapsedMilliseconds -ge $timeoutMs) {
      return (Test-StartOpen $false)
    }
    Start-Sleep -Milliseconds 50
  }
}

function Test-StaleError($errorRecord) {
  # ElementNotAvailable / stale COM reference, EN + IT messages.
  # A stale reference before anything acted is recoverable by
  # re-resolving on a fresh root; after an action it is not.
  try {
    $exception = $errorRecord.Exception
    $typeName = $exception.GetType().FullName
    if ($typeName -like '*ElementNotAvailable*') { return $true }
    $message = [string]$exception.Message
    if ($message -match 'ElementNotAvailable|stale|no longer available|non.*disponibile|non esiste piu|RPC_E_DISCONNECTED|0x80010108|0x80040201') {
      return $true
    }
    $inner = $exception.InnerException
    if ($null -ne $inner -and
        $inner.GetType().FullName -like '*ElementNotAvailable*') {
      return $true
    }
  } catch {}
  return $false
}

function Get-AncestorHandles($el) {
  $handles = @{}
  $node = $el
  for ($i = 0; $i -lt 14 -and $null -ne $node; $i++) {
    try {
      $handle = [int64]$node.Current.NativeWindowHandle
      if ($handle) { $handles[$handle] = $true }
    } catch { break }
    try { $node = $script:walker.GetParent($node) } catch { break }
  }
  return $handles
}

$script:lastClickRefusal = ''
function Test-PointHitsTarget($target, $current, $px, $py) {
  # Element-level hit test: root-window ancestry alone let a stale
  # rectangle click the *adjacent* menu item in the same #32768
  # window, and a covered item click whatever covered it. The
  # element actually under the point must be the target, its child
  # (label/icon), or an unlabelled container of it.
  $targetRid = Get-RuntimeId $target
  $targetName = Normalize-UiName $current.Name
  $ancestorRids = @{}
  $node = $target
  for ($i = 0; $i -lt 10 -and $null -ne $node; $i++) {
    $rid = Get-RuntimeId $node
    if ($rid) { $ancestorRids[$rid] = $true }
    try { $node = $script:walker.GetParent($node) } catch { break }
  }
  $hitEl = $null
  try {
    $point = New-Object System.Windows.Point($px, $py)
    $hitEl = [System.Windows.Automation.AutomationElement]::FromPoint($point)
  } catch {
    return "FromPoint fallito: $($_.Exception.Message)"
  }
  if ($null -eq $hitEl) { return 'FromPoint vuoto' }
  $node = $hitEl
  for ($i = 0; $i -lt 10 -and $null -ne $node; $i++) {
    $rid = Get-RuntimeId $node
    if ($rid -and $ancestorRids.ContainsKey($rid)) { return '' }
    try { $node = $script:walker.GetParent($node) } catch { break }
  }
  try {
    $hitCurrent = $hitEl.Current
    $hitName = Normalize-UiName $hitCurrent.Name
    $hitRole = Get-Role $hitEl
    if ($targetName -and $hitName -eq $targetName) { return '' }
    if (-not $hitName -and $hitRole -notin @(
        'Menu','MenuBar','List','Tree','ToolBar','Window','Dialog',
        'Pane','Group','Separator','ScrollBar','Thumb')) {
      return ''  # icon/image/unlabelled child of the target area
    }
    return "elemento coperto/adiacente: $hitRole '$($hitCurrent.Name)'"
  } catch {
    return "hit-test elemento fallito: $($_.Exception.Message)"
  }
}

function Get-SafePoint($target, $current, $params) {
  # First candidate point inside the target rectangle that passes
  # virtual-screen, expected-bounds, root-window and element-level
  # hit tests. Centre first; off-centre points rescue a centre
  # covered by a submenu arrow/badge without ever leaving the rect.
  $script:lastClickRefusal = ''
  $bounds = $current.BoundingRectangle
  $x = Safe-Int $bounds.X; $y = Safe-Int $bounds.Y
  $width = Safe-Int $bounds.Width; $height = Safe-Int $bounds.Height
  if ($current.IsOffscreen -and $width -lt 4) {
    $script:lastClickRefusal = 'controllo offscreen senza bounds'
    return $null
  }
  if ($width -lt 4 -or $height -lt 4 -or $width -gt 2000 -or
      $height -gt 800) {
    $script:lastClickRefusal = "bounds non plausibili ${width}x${height}"
    return $null
  }
  $vx = [MuseControlUiaNative]::GetSystemMetrics(76)
  $vy = [MuseControlUiaNative]::GetSystemMetrics(77)
  $vw = [MuseControlUiaNative]::GetSystemMetrics(78)
  $vh = [MuseControlUiaNative]::GetSystemMetrics(79)
  $ancestors = Get-AncestorHandles $target
  $expectedHandle = 0
  try { if ($params) { $expectedHandle = [int64]$params.native_handle } } catch {}
  if ($expectedHandle) { $ancestors[$expectedHandle] = $true }
  if ($ancestors.Count -eq 0) {
    $script:lastClickRefusal = 'nessun handle antenato per hit-test'
    return $null
  }
  $fractions = @(
    @(0.5, 0.5), @(0.25, 0.5), @(0.75, 0.5),
    @(0.5, 0.25), @(0.5, 0.75), @(0.15, 0.5))
  $lastReason = 'nessun punto sicuro nel rettangolo'
  foreach ($fraction in $fractions) {
    $px = $x + [int]($width * $fraction[0])
    $py = $y + [int]($height * $fraction[1])
    if ($px -lt $vx -or $py -lt $vy -or $px -ge $vx + $vw -or
        $py -ge $vy + $vh) {
      $lastReason = 'punto fuori dallo schermo virtuale'; continue
    }
    try {
      if ($params -and $params.expected_width) {
        $ex = [int]$params.expected_x; $ey = [int]$params.expected_y
        $ew = [int]$params.expected_width
        $eh = [int]$params.expected_height
        # Tight tolerance: +24px used to include the adjacent menu
        # item's centre below a 28px-high entry.
        if ($px -lt $ex - 6 -or $py -lt $ey - 6 -or
            $px -gt $ex + $ew + 6 -or $py -gt $ey + $eh + 6) {
          $lastReason = 'bounds cambiati rispetto alla scansione'
          continue
        }
      }
    } catch {}
    try {
      $winPoint = New-Object 'MuseControlUiaNative+POINT'
      $winPoint.X = $px; $winPoint.Y = $py
      $hit = [MuseControlUiaNative]::WindowFromPoint($winPoint)
      if ($hit -eq [IntPtr]::Zero) {
        $lastReason = 'hit-test vuoto'; continue
      }
      $hitRoot = [int64][MuseControlUiaNative]::GetAncestor($hit, 2)
      if (-not $ancestors.ContainsKey($hitRoot) -and
          -not $ancestors.ContainsKey([int64]$hit)) {
        $lastReason = 'hit-test su altra finestra'; continue
      }
    } catch {
      $lastReason = "hit-test fallito: $($_.Exception.Message)"
      continue
    }
    $elementReason = Test-PointHitsTarget $target $current $px $py
    if ($elementReason) { $lastReason = $elementReason; continue }
    return @{ x = $px; y = $py }
  }
  $script:lastClickRefusal = $lastReason
  return $null
}

function Invoke-CoordinateClick($target, $current, $params, $dwellMs = 60) {
  if (-not [bool]$params.allow_physical_input) {
    $script:lastClickRefusal = 'physical_not_armed: coordinate click disarmato, mouse utente protetto'
    return $null
  }
  # Safe coordinate fallback: uniquely identified, enabled control
  # whose rectangle contains a point that hit-tests (window *and*
  # element) to the target itself. Anything else is refused, never
  # blind-clicked: a stale rectangle over the adjacent item or a
  # covering window must not receive the click.
  $safe = Get-SafePoint $target $current $params
  if ($null -eq $safe) { return $null }
  $sent = [MuseControlUiaNative]::ClickAt($safe.x, $safe.y, [int]$dwellMs)
  if ($sent -lt 3) {
    $script:lastClickRefusal = "SendInput ha iniettato $sent eventi"
    return $null
  }
  $safe['mouse_used'] = $true
  $safe['mouse_restored'] = [bool][MuseControlUiaNative]::LastCursorRestored
  $safe['user_cursor_before'] = @([MuseControlUiaNative]::LastCursorBeforeX, [MuseControlUiaNative]::LastCursorBeforeY)
  $safe['user_cursor_after'] = @([MuseControlUiaNative]::LastCursorAfterX, [MuseControlUiaNative]::LastCursorAfterY)
  return $safe
}

function Invoke-CoordinateHover($target, $current, $params) {
  if (-not [bool]$params.allow_physical_input) {
    $script:lastClickRefusal = 'physical_not_armed: hover coordinato disarmato, mouse utente protetto'
    return $null
  }
  # Mouse move only, same safe-point rules: hovering a covered item
  # is refused instead of highlighting/clicking its neighbour.
  $safe = Get-SafePoint $target $current $params
  if ($null -eq $safe) { return $null }
  $sent = [MuseControlUiaNative]::MoveAt($safe.x, $safe.y)
  if ($sent -lt 1) {
    $script:lastClickRefusal = "SendInput move ha iniettato $sent eventi"
    return $null
  }
  return $safe
}

function Get-ControlType($role) {
  switch ($role) {
    'MenuItem' { return [System.Windows.Automation.ControlType]::MenuItem }
    'Menu' { return [System.Windows.Automation.ControlType]::Menu }
    'MenuBar' { return [System.Windows.Automation.ControlType]::MenuBar }
    'Button' { return [System.Windows.Automation.ControlType]::Button }
    'SplitButton' { return [System.Windows.Automation.ControlType]::SplitButton }
    'ListItem' { return [System.Windows.Automation.ControlType]::ListItem }
    'List' { return [System.Windows.Automation.ControlType]::List }
    'TreeItem' { return [System.Windows.Automation.ControlType]::TreeItem }
    'Tree' { return [System.Windows.Automation.ControlType]::Tree }
    'TabItem' { return [System.Windows.Automation.ControlType]::TabItem }
    'Tab' { return [System.Windows.Automation.ControlType]::Tab }
    'CheckBox' { return [System.Windows.Automation.ControlType]::CheckBox }
    'RadioButton' { return [System.Windows.Automation.ControlType]::RadioButton }
    'ComboBox' { return [System.Windows.Automation.ControlType]::ComboBox }
    'Hyperlink' { return [System.Windows.Automation.ControlType]::Hyperlink }
    'Edit' { return [System.Windows.Automation.ControlType]::Edit }
    'Document' { return [System.Windows.Automation.ControlType]::Document }
    'Text' { return [System.Windows.Automation.ControlType]::Text }
    'DataItem' { return [System.Windows.Automation.ControlType]::DataItem }
    'Custom' { return [System.Windows.Automation.ControlType]::Custom }
    'Window' { return [System.Windows.Automation.ControlType]::Window }
    default { return $null }
  }
}

function Test-IsStartElement($current, $scope, $role) {
  # Start identity beyond the exact StartButton automation id:
  # prefixed/snake/kebab ids, class-carried identity, or the
  # localized shell label on a button-like control.
  $aid = ([string]$current.AutomationId).ToLowerInvariant() -replace '[^a-z0-9]', ''
  if ($aid -in @('start','startbutton','startmenu','startmenubutton') -or
      ($aid.EndsWith('startbutton') -and -not $aid.Contains('restart'))) { return $true }
  $className = ([string]$current.ClassName).ToLowerInvariant() -replace '[^a-z0-9]', ''
  if ($className.Contains('startbutton') -and -not $className.Contains('restart')) { return $true }
  if ($scope -ne 'shell') { return $false }
  if ($role -notin @('Button','SplitButton','Custom')) { return $false }
  return ((Normalize-UiName $current.Name) -in @(
    'start','avvio','start menu','menu start','pulsante start',
    'windows start'))
}

function Test-InvokeDeadline($watch, $budget, $scope, $role, $name) {
  if ($watch.ElapsedMilliseconds -ge $budget) {
    # Nothing has fired yet at the points this is checked before an
    # action: this timeout is not ambiguous.
    Throw-UiError 'timeout' "Invoke oltre budget di $budget ms in ambito ${scope}: $role $name"
  }
}

function Get-ScopePool($entry, $condition, $watch, $budget, $role, $name) {
  # Selective FindAll when a condition exists; a bounded manual walk
  # when it does not (element_id-only search), instead of an
  # uninterruptible FindAll(TrueCondition) over the whole scope.
  $pool = New-Object System.Collections.ArrayList
  [void]$pool.Add($entry.el)
  if ($null -ne $condition) {
    try {
      $descendants = $entry.el.FindAll(
        [System.Windows.Automation.TreeScope]::Descendants, $condition)
      foreach ($item in $descendants) { [void]$pool.Add($item) }
    } catch {}
    return $pool
  }
  $stack = New-Object System.Collections.ArrayList
  [void]$stack.Add($entry.el)
  $visited = 0
  while ($stack.Count -gt 0) {
    $node = $stack[$stack.Count - 1]
    $stack.RemoveAt($stack.Count - 1)
    $visited += 1
    if ($visited -gt 3000) { break }
    if (($visited % 64) -eq 0) {
      Test-InvokeDeadline $watch $budget $entry.scope $role $name
    }
    if ($node -ne $entry.el) { [void]$pool.Add($node) }
    try { $child = $script:walker.GetFirstChild($node) } catch { continue }
    $children = New-Object System.Collections.ArrayList
    while ($null -ne $child -and $children.Count -lt 256) {
      [void]$children.Add($child)
      try { $child = $script:walker.GetNextSibling($child) } catch { break }
    }
    for ($i = $children.Count - 1; $i -ge 0; $i--) {
      [void]$stack.Add($children[$i])
    }
  }
  return $pool
}

$script:lastSearchStale = $false
function Collect-Matches($pool, $found, $seenHere, $search) {
  # Identity is scored, not hard-filtered: a stale runtime id or a
  # Button<->Custom role reclassification between scan and click
  # must re-resolve by name/automation_id instead of failing the
  # first click (Start stale_reference). Hard refusals remain for a
  # different automation_id (different control) and for a name that
  # matches nothing stronger.
  $checked = 0
  $compatibleRoles = @{
    'Button' = @('Button','Custom','SplitButton','ListItem')
    'Custom' = @('Custom','Button','SplitButton','ListItem','MenuItem')
    'MenuItem' = @('MenuItem','Custom','ListItem')
    'ListItem' = @('ListItem','Custom','Button','MenuItem')
    'SplitButton' = @('SplitButton','Button','Custom')
    'Edit' = @('Edit','Document','ComboBox','Custom')
    'ComboBox' = @('ComboBox','Edit','Custom')
  }
  foreach ($item in $pool) {
    if ($found.Count -ge 200) { break }
    $checked += 1
    if (($checked % 32) -eq 0) {
      Test-InvokeDeadline $search.watch $search.budget $search.scope `
        $search.role $search.name
    }
    try {
      $itemCurrent = $item.Current
      $itemRole = Get-Role $item
      $itemAid = [string]$itemCurrent.AutomationId
      $rid = Get-RuntimeId $item
      $aidNorm = ($itemAid.ToLowerInvariant() -replace '[^a-z0-9]', '')
      $searchAidNorm = ([string]$search.aid).ToLowerInvariant() `
        -replace '[^a-z0-9]', ''
      $aidMatch = [bool]($searchAidNorm -and $aidNorm -eq $searchAidNorm)
      $elementMatch = [bool](
        $search.elementId -and $rid -eq $search.elementId)
      $nameMatch = [bool]($search.normalizedName -and (
        (Normalize-UiName $itemCurrent.Name) -eq $search.normalizedName -or
        (Normalize-UiName $itemCurrent.HelpText) -eq $search.normalizedName))
      if (-not $nameMatch -and $search.normalizedName -and
          -not $itemCurrent.Name -and
          $itemRole -in @('Custom','ListItem','Button','MenuItem')) {
        # Pinnate Start: label da figlio Text (name_source child-text).
        # Senza questo match la voce mostrata era irrisolvibile al
        # clic appena il runtime id cambiava: not_found v34.
        $childLabel = Get-ChildLabel $item
        if ($childLabel -and
            (Normalize-UiName $childLabel) -eq $search.normalizedName) {
          $nameMatch = $true
        }
      }
      $isStartItem = Test-IsStartElement $itemCurrent $search.scope $itemRole
      # v48 Start fallback: source shell/taskbar dichiarata dal
      # chiamante + label Start su controllo button-like = Start
      # anche se la copia vive in scope foreground/window
      # (host taskbar misclassificato, fallback not_visible).
      if (-not $isStartItem -and $search.source -in @('shell','taskbar') -and
          $itemRole -in @('Button','SplitButton','Custom') -and
          (Normalize-UiName $itemCurrent.Name) -in @('start','avvio')) {
        $isStartItem = $true
      }
      $startMatch = [bool](
        $search.normalizedName -in @('start','avvio') -and $isStartItem)
      if ($search.aid -and -not $aidMatch -and -not $elementMatch -and
          -not $startMatch) { continue }
      if ($search.name -and -not $nameMatch -and -not $aidMatch -and
          -not $elementMatch -and -not $startMatch) { continue }
      if (-not $search.name -and -not $search.aid -and
          $search.elementId -and -not $elementMatch) { continue }
      if ($search.role -and $itemRole -ne $search.role) {
        $compatible = $compatibleRoles[[string]$search.role]
        $roleOk = ($null -ne $compatible -and $itemRole -in $compatible) -or
          $startMatch
        if (-not $roleOk) { continue }
        if (-not ($nameMatch -or $aidMatch -or $elementMatch -or
                  $startMatch)) { continue }
      }
      if (-not (Test-AncestorHandle $item $search.handle)) { continue }
      if ($search.mode -in @('set_value','focus') -and
          $search.elementId -and -not $elementMatch -and
          -not $aidMatch) {
        # v44: runtime-id ruotato ma aid esatto = stesso campo;
        # senza aid resta filtro duro (mai omonimo stale).
        continue
      }
      if ($search.mode -eq 'resolve' -and $search.elementId -and
          -not $elementMatch -and -not $aidMatch -and
          -not $nameMatch) {
        # v48 resolve Edit non-self: un element_id stale (magari
        # del pannello self da cache vecchia) non deve impedire
        # di risolvere il campo non-self con nome/ruolo/source/
        # bounds coincidenti; ambiguita' resta rifiutata a valle
        # e i candidati self sono esclusi sotto. Senza nome
        # coincidente resta filtro duro.
        continue
      }
      if ($search.mode -in @('set_value','focus','resolve')) {
        # Selezione campo esplicita: source e bounds sono vincoli,
        # non hint. Un omonimo in altra finestra/posizione non deve
        # ricevere testo/focus al posto del campo scelto.
        $sourceScopes = @{
          'menu' = @('menu'); 'popup' = @('popup')
          # Start/Edit: scan source shell, resolver puo' vederlo come
          # foreground/window quando l'host XAML e' attivo (v46
          # SearchTextBox not_found). Identita' resta vincolante.
          'shell' = @('shell','foreground','window','next-foreground')
          'taskbar' = @('shell','foreground','window')
          'foreground' = @('foreground','window','shell','next-foreground')
          'next-foreground' = @('window','foreground','shell')
          'window' = @('window','foreground','shell','next-foreground')
          'desktop-list' = @('foreground','window','shell')
          'focused' = @('menu','popup','shell','foreground','window','next-foreground')
          'target-window' = @('target-window')
        }
        if ($search.source -and $sourceScopes.ContainsKey(
            [string]$search.source) -and
            $search.scope -notin $sourceScopes[[string]$search.source]) {
          continue
        }
        if ($null -ne $search.expected_width -and
            [int]$search.expected_width -gt 0 -and
            $null -ne $search.expected_height -and
            [int]$search.expected_height -gt 0 -and
            -not $elementMatch -and -not $aidMatch) {
          # bounds vincolo solo senza identita' forte; con aid
          # esatto sono tie-break, ambiguita' rifiutata a valle.
          $eb = $itemCurrent.BoundingRectangle
          $cx = (Safe-Int $eb.X) + [int]((Safe-Int $eb.Width) / 2)
          $cy = (Safe-Int $eb.Y) + [int]((Safe-Int $eb.Height) / 2)
          if ($cx -lt [int]$search.expected_x - 12 -or
              $cy -lt [int]$search.expected_y - 12 -or
              $cx -gt [int]$search.expected_x +
                [int]$search.expected_width + 12 -or
              $cy -gt [int]$search.expected_y +
                [int]$search.expected_height + 12) { continue }
        }
      }
      if ($search.mode -in @('resolve','set_value','focus')) {
        # v48: mai un campo del pannello MUSE//CONTROL, anche se
        # handle pinnato o scope lo lasciano passare: resolve
        # Edit deve trovare il campo non-self o fallire onesto.
        if (([string]$itemCurrent.Name) -match 'MUSE//CONTROL') {
          continue
        }
        if ($null -ne $search.controlHandles -and
            $search.controlHandles.Count -gt 0) {
          $ancestorHandles = Get-AncestorHandles $item
          $isSelfCandidate = $false
          foreach ($controlHandle in $search.controlHandles) {
            if ($ancestorHandles.ContainsKey([int64]$controlHandle)) {
              $isSelfCandidate = $true; break
            }
          }
          if ($isSelfCandidate) { continue }
        }
      }
      if ($rid -and $seenHere.ContainsKey("rid|$rid")) { continue }
      if ($rid) { $seenHere["rid|$rid"] = $true }
      # Overlapping copies of one control (MSAA+UIA proxies, menu+
      # popup scopes, role reclassification) must not read as an
      # ambiguous tie; adjacent disjoint entries stay distinct.
      $itemBounds = $itemCurrent.BoundingRectangle
      $iw = Safe-Int $itemBounds.Width; $ih = Safe-Int $itemBounds.Height
      $isDuplicateCopy = $false
      if ($iw -le 0 -or $ih -le 0) {
        # Copia zero-bounds stessa identita' forte (aid/handle+nome
        # normalizzato): non e' ambiguita', e' la stessa voce.
        foreach ($kept in @($found)) {
          try {
            $keptCurrent = $kept.Current
            if ((Normalize-UiName $keptCurrent.Name) -ne
                (Normalize-UiName $itemCurrent.Name)) { continue }
            $keptAidNorm = ([string]$keptCurrent.AutomationId).ToLowerInvariant() -replace '[^a-z0-9]', ''
            $keptHandle = [int64]$keptCurrent.NativeWindowHandle
            $itemHandle = [int64]$itemCurrent.NativeWindowHandle
            if (($aidNorm -and $keptAidNorm -eq $aidNorm) -or
                ($itemHandle -and $keptHandle -eq $itemHandle)) {
              $isDuplicateCopy = $true; break
            }
          } catch { continue }
        }
      }
      if (-not $isDuplicateCopy -and $iw -gt 0 -and $ih -gt 0) {
        foreach ($kept in @($found)) {
          try {
            $keptCurrent = $kept.Current
            if ((Normalize-UiName $keptCurrent.Name) -ne
                (Normalize-UiName $itemCurrent.Name)) { continue }
            $keptAidNorm = ([string]$keptCurrent.AutomationId).ToLowerInvariant() -replace '[^a-z0-9]', ''
            if ($aidNorm -and $keptAidNorm -and
                $aidNorm -ne $keptAidNorm) { continue }
            $kb = $keptCurrent.BoundingRectangle
            $kw = Safe-Int $kb.Width; $kh = Safe-Int $kb.Height
            if ($kw -le 0 -or $kh -le 0) { continue }
            $overlapW = [Math]::Max(0,
              [Math]::Min((Safe-Int $itemBounds.X) + $iw,
                          (Safe-Int $kb.X) + $kw) -
              [Math]::Max((Safe-Int $itemBounds.X), (Safe-Int $kb.X)))
            $overlapH = [Math]::Max(0,
              [Math]::Min((Safe-Int $itemBounds.Y) + $ih,
                          (Safe-Int $kb.Y) + $kh) -
              [Math]::Max((Safe-Int $itemBounds.Y), (Safe-Int $kb.Y)))
            $smaller = [Math]::Min($iw * $ih, $kw * $kh)
            if ($smaller -gt 0 -and
                ($overlapW * $overlapH) -ge 0.5 * $smaller) {
              $isDuplicateCopy = $true; break
            }
          } catch { continue }
        }
      }
      if ($isDuplicateCopy) { continue }
      [void]$found.Add($item)
    } catch {
      if ($_.Exception.Message -like 'timeout|*') { throw }
      if (Test-StaleError $_) { $script:lastSearchStale = $true }
      continue
    }
  }
}

function Invoke-PatternOnce($target, $kind, $targetRole, $attempts) {
  # One pattern attempt; returns the method name or '' when the
  # pattern is absent / a leaf. Throws on pattern error (caller
  # classifies stale vs final). ExpandCollapse state logic lives
  # here so invoke and hover share it.
  $pattern = $null
  switch ($kind) {
    'invoke' {
      if ($target.TryGetCurrentPattern(
          [System.Windows.Automation.InvokePattern]::Pattern,
          [ref]$pattern)) {
        $pattern.Invoke()
        [void]$attempts.Add('invoke:ok')
        return 'invoke'
      }
    }
    'expand' {
      if ($target.TryGetCurrentPattern(
          [System.Windows.Automation.ExpandCollapsePattern]::Pattern,
          [ref]$pattern)) {
        $expandState = $pattern.Current.ExpandCollapseState
        if ($expandState -eq [System.Windows.Automation.ExpandCollapseState]::Collapsed -or
            $expandState -eq [System.Windows.Automation.ExpandCollapseState]::PartiallyExpanded) {
          $pattern.Expand()
          [void]$attempts.Add('expand:ok')
          return 'expand'
        } elseif ($expandState -eq [System.Windows.Automation.ExpandCollapseState]::Expanded) {
          if ($targetRole -in @('MenuItem','Menu','ComboBox','SplitButton','Custom')) {
            # Activating an already-open submenu/combo must not
            # close it (Invoke on Nuovo did exactly that / nothing).
            [void]$attempts.Add('already-expanded:ok')
            return 'already-expanded'
          }
          $pattern.Collapse()
          [void]$attempts.Add('collapse:ok')
          return 'collapse'
        }
        [void]$attempts.Add('expand:leaf')
        return ''
      }
    }
    'select' {
      if ($target.TryGetCurrentPattern(
          [System.Windows.Automation.SelectionItemPattern]::Pattern,
          [ref]$pattern)) {
        $pattern.Select()
        [void]$attempts.Add('select:ok')
        return 'select'
      }
    }
    'toggle' {
      if ($target.TryGetCurrentPattern(
          [System.Windows.Automation.TogglePattern]::Pattern,
          [ref]$pattern)) {
        $pattern.Toggle()
        [void]$attempts.Add('toggle:ok')
        return 'toggle'
      }
    }
    'legacy' {
      if ($script:LegacyPattern -and $target.TryGetCurrentPattern(
          $script:LegacyPattern, [ref]$pattern)) {
        $pattern.DoDefaultAction()
        [void]$attempts.Add('legacy-default-action:ok')
        return 'legacy-default-action'
      }
    }
  }
  return ''
}

function Invoke-Target($target, $targetScope, $params, $watch, $budget,
                       $attempts) {
  $mode = 'invoke'
  try { if ($params -and $params.mode) { $mode = [string]$params.mode } } catch {}
  try {
    $current = $target.Current
  } catch {
    if (Test-StaleError $_) {
      Throw-UiError 'stale_reference' (
        "Elemento stale in ambito ${targetScope}: " +
        "$($_.Exception.Message)")
    }
    throw
  }
  if (-not $current.IsEnabled) {
    Throw-UiError 'not_enabled' "Controllo disabilitato in ambito $targetScope"
  }
  $targetRole = Get-Role $target
  $isStart = Test-IsStartElement $current $targetScope $targetRole
  if (-not $isStart -and $params -and
      [string]$params.source -in @('shell','taskbar') -and
      $targetRole -in @('Button','SplitButton','Custom') -and
      (Normalize-UiName $current.Name) -in @('start','avvio') -and
      (Normalize-UiName ([string]$params.name)) -in @('start','avvio','')) {
    # v48: copia Start in scope foreground/window ma invocata come
    # shell: verifica toggle e fallback pattern Start, mai un
    # invoke generico senza verifica anti-doppio-toggle.
    $isStart = $true
  }
  $method = ''
  $acted = $true
  $verified = $null
  $submenuExpanded = $null
  $startWasOpen = $null
  $startIsOpen = $null
  $click = $null
  $hoverPoint = $null
  $fallbackReason = ''
  Test-InvokeDeadline $watch $budget $targetScope $targetRole `
    ([string]$current.Name)

  if ($mode -eq 'resolve') {
    if ($current.IsPassword) {
      Throw-UiError 'password' 'Campo password: resolve rifiutato'
    }
    $bounds = $current.BoundingRectangle
    $valuePattern = $null
    $hasValue = $target.TryGetCurrentPattern(
      [System.Windows.Automation.ValuePattern]::Pattern,
      [ref]$valuePattern)
    $readOnly = if ($hasValue) {
      [bool]$valuePattern.Current.IsReadOnly } else { $false }
    [void]$attempts.Add("resolve:ok;value:$hasValue;readonly:$readOnly")
    return @{
      invoked = $false; acted = $false; resolved = $true
      verified = $true; method = 'resolve'; mode = 'resolve'
      name = Cap-Text ([string]$current.Name) 500
      role = $targetRole
      automation_id = Cap-Text ([string]$current.AutomationId) 500
      id = Get-RuntimeId $target; element_id = Get-RuntimeId $target
      native_handle = [int64]$current.NativeWindowHandle
      scope = $targetScope; source = $targetScope
      patterns = $(if ($hasValue) { @('Value') } else { @() })
      set_value_capable = [bool]($hasValue -and -not $readOnly)
      read_only = [bool]$readOnly; password = $false
      bounds = @{
        x = Safe-Int $bounds.X; y = Safe-Int $bounds.Y
        width = Safe-Int $bounds.Width; height = Safe-Int $bounds.Height }
      attempts = @($attempts)
      mouse_used = $false; keyboard_used = $false; focus_used = $false
      input_mode = 'semantic-uia'; fallback_reason = ''
    }
  }
  if ($mode -in @('set_value','focus')) {
    # Campo esatto già risolto dal resolver con element_id/handle/
    # bounds/source e rifiuto ambiguo: qui mai primo omonimo, mai
    # fallback mouse/tastiera/clipboard. Password prima di Value.
    if ($current.IsPassword) {
      Throw-UiError 'password' 'Campo password: azione semantica rifiutata'
    }
    if ($mode -eq 'set_value' -and
        $targetRole -notin @('Edit','Document','ComboBox','Custom')) {
      Throw-UiError 'no_pattern' (
        "SetValue rifiutato su ruolo ${targetRole}: seleziona un campo Edit")
    }
    $bounds = $current.BoundingRectangle
    $identity = @{
      name = Cap-Text ([string]$current.Name) 500
      role = $targetRole
      automation_id = Cap-Text ([string]$current.AutomationId) 500
      id = Get-RuntimeId $target
      scope = $targetScope
      bounds = @{
        x = Safe-Int $bounds.X; y = Safe-Int $bounds.Y
        width = Safe-Int $bounds.Width; height = Safe-Int $bounds.Height
      }
    }
    if ($mode -eq 'focus') {
      try { $target.SetFocus() } catch {
        if (Test-StaleError $_) {
          Throw-UiError 'stale_reference' 'Campo stale prima del focus'
        }
        throw
      }
      Start-Sleep -Milliseconds 80
      $focused = $false
      try { $focused = [bool]$target.Current.HasKeyboardFocus } catch {}
      [void]$attempts.Add("focus:ok;verify-focus:$focused")
      return @{
        invoked = $false; acted = $focused; method = 'focus'
        mode = 'focus'; attempts = @($attempts)
        verified = $focused; focus_verified = $focused
        foreground_changed = $false
        mouse_used = $false; keyboard_used = $false; focus_used = $true
        input_mode = 'semantic-uia'; fallback_reason = ''
      } + $identity
    }
    $valuePattern = $null
    if (-not $target.TryGetCurrentPattern(
        [System.Windows.Automation.ValuePattern]::Pattern,
        [ref]$valuePattern)) {
      Throw-UiError 'no_pattern' (
        'ValuePattern non disponibile: nessun fallback mouse/tastiera')
    }
    if ($valuePattern.Current.IsReadOnly) {
      Throw-UiError 'read_only' 'Campo in sola lettura'
    }
    $text = [string]$params.text
    $foregroundBefore = [int64][MuseControlUiaNative]::GetForegroundWindow()
    try { $valuePattern.SetValue($text) } catch {
      if (Test-StaleError $_) {
        Throw-UiError 'stale_reference' 'Campo stale prima di SetValue'
      }
      throw
    }
    Start-Sleep -Milliseconds 80
    $after = $null
    try { $after = [string]$valuePattern.Current.Value } catch {}
    $verified = ($after -ceq $text)
    $foregroundAfter = [int64][MuseControlUiaNative]::GetForegroundWindow()
    $foregroundChanged = ($foregroundAfter -ne $foregroundBefore)
    [void]$attempts.Add("set-value:ok;verify-value:$verified;foreground-changed:$foregroundChanged")
    if (-not $verified) {
      Throw-UiError 'verify_failed' (
        'Valore dopo SetValue diverso dal richiesto: campo non confermato')
    }
    return @{
      invoked = $false; acted = $true; method = 'set-value'
      mode = 'set_value'; attempts = @($attempts)
      verified = $true; value_verified = $true
      foreground_before = $foregroundBefore
      foreground_after = $foregroundAfter
      foreground_changed = [bool]$foregroundChanged
      chars = $text.Length
      mouse_used = $false; keyboard_used = $false; focus_used = $false
      input_mode = 'semantic-uia'; fallback_reason = ''
    } + $identity
  }

  if ($mode -eq 'hover') {
    # Semantic hover: expand the submenu, never Invoke/Toggle/click.
    # A covered item therefore cannot fire its neighbour.
    $shellHoverOnly = ($isStart -or
      ($targetScope -in @('shell','taskbar') -and
       $targetRole -in @('Button','Custom')))
    try {
      $hoverMethod = if ($shellHoverOnly) { '' } else {
        Invoke-PatternOnce $target 'expand' $targetRole $attempts }
    } catch {
      if (Test-StaleError $_) {
        Throw-UiError 'stale_reference' (
          "Elemento stale in hover ${targetScope}: " +
          "$($_.Exception.Message)")
      }
      [void]$attempts.Add("hover-expand:error:$($_.Exception.Message)")
      $hoverMethod = ''
    }
    if ($hoverMethod -eq 'expand' -or $hoverMethod -eq 'already-expanded') {
      $method = if ($hoverMethod -eq 'expand') { 'hover-expand' }
        else { 'already-expanded' }
      $acted = ($hoverMethod -eq 'expand')
      # Verify Expanded, bounded; the element may be recreated as
      # the submenu opens, which is success-shaped, not a retry.
      $submenuExpanded = $false
      $hoverWatch = [System.Diagnostics.Stopwatch]::StartNew()
      while ($hoverWatch.ElapsedMilliseconds -lt 900) {
        try {
          $probe = $null
          if ($target.TryGetCurrentPattern(
              [System.Windows.Automation.ExpandCollapsePattern]::Pattern,
              [ref]$probe)) {
            if ($probe.Current.ExpandCollapseState -eq
                [System.Windows.Automation.ExpandCollapseState]::Expanded) {
              $submenuExpanded = $true; break
            }
          } else { break }
        } catch {
          if (Test-StaleError $_) { $submenuExpanded = $null; break }
          break
        }
        Start-Sleep -Milliseconds 50
      }
      $verified = $submenuExpanded
      [void]$attempts.Add("verify-hover-expand:$verified")
    } else {
      # No expandable submenu: focus + hit-tested mouse move only.
      try {
        if (-not $shellHoverOnly -and [bool]$params.allow_physical_input) { $target.SetFocus() }
        [void]$attempts.Add('hover-focus:ok')
      } catch {
        if (Test-StaleError $_) {
          Throw-UiError 'stale_reference' (
            "Elemento stale in hover ${targetScope}: " +
            "$($_.Exception.Message)")
        }
        [void]$attempts.Add("hover-focus:error:$($_.Exception.Message)")
      }
      try { $current = $target.Current } catch {}
      $hoverPoint = Invoke-CoordinateHover $target $current $params
      if ($null -ne $hoverPoint) {
        $method = 'hover-move'; $acted = $false
        [void]$attempts.Add(
          "hover-move:ok:$($hoverPoint.x),$($hoverPoint.y)")
        Start-Sleep -Milliseconds 350
        try {
          $probe = $null
          if ($target.TryGetCurrentPattern(
              [System.Windows.Automation.ExpandCollapsePattern]::Pattern,
              [ref]$probe)) {
            $submenuExpanded = ($probe.Current.ExpandCollapseState -eq
              [System.Windows.Automation.ExpandCollapseState]::Expanded)
            $verified = $submenuExpanded
          }
        } catch {}
        [void][MuseControlUiaNative]::RestoreCursor()
      } else {
        [void]$attempts.Add(
          "hover-move:refused:${script:lastClickRefusal}")
        $fallbackReason = $script:lastClickRefusal
        $method = 'focus'; $acted = $false
      }
    }
    return @{
      invoked = $false; acted = [bool]$acted
      name = Cap-Text ([string]$current.Name) 500
      role = $targetRole
      automation_id = Cap-Text ([string]$current.AutomationId) 500
      id = Get-RuntimeId $target
      method = $method; mode = 'hover'; scope = $targetScope
      attempts = @($attempts); verified = $verified
      submenu_expanded = $submenuExpanded
      is_start = [bool]$isStart
      start_open_before = $null; start_open_after = $null
      click_x = $null; click_y = $null
      hover_x = if ($null -ne $hoverPoint) { $hoverPoint.x } else { $null }
      hover_y = if ($null -ne $hoverPoint) { $hoverPoint.y } else { $null }
      fallback_reason = $fallbackReason
      mouse_used = [bool]($method -eq 'hover-move')
      mouse_restored = [bool][MuseControlUiaNative]::LastCursorRestored
      user_cursor_before = @([MuseControlUiaNative]::LastCursorBeforeX, [MuseControlUiaNative]::LastCursorBeforeY)
      user_cursor_after = @([MuseControlUiaNative]::LastCursorAfterX, [MuseControlUiaNative]::LastCursorAfterY)
      keyboard_used = $false
      input_mode = if ($method -eq 'hover-move') { 'physical-sendinput' } else { 'semantic-uia' }
    }
  }

  if ($isStart) { $startWasOpen = Test-StartOpen $false }
  # Expandable entries expand BEFORE Invoke: Invoke on a submenu
  # item (Nuovo) closes the menu or does nothing, and the old order
  # never reached ExpandCollapse because Invoke "succeeded".
  $expandFirst = ($targetRole -in @(
      'MenuItem','Menu','ComboBox','SplitButton','TreeItem') -or
    ($targetRole -eq 'Custom' -and
     $targetScope -in @('menu','popup')))
  $expandOnly = [bool]$params.expand_only
  $patternOrder = if ($expandOnly) {
    @('expand')
  } elseif ($isStart) {
    # Fallback semantico Start: pattern UIA soltanto, mai key_down
    # disarmato (coordinate solo se allow_physical_input).
    @('invoke','toggle','legacy','expand','select')
  } elseif ($expandFirst) {
    @('expand','invoke','select','toggle','legacy')
  } else {
    @('invoke','expand','select','toggle','legacy')
  }
  $actedMethods = New-Object System.Collections.ArrayList
  foreach ($kind in $patternOrder) {
    if ($method -and -not $isStart) { break }
    if ($isStart -and $verified) { break }
    if ($isStart -and $actedMethods.Count -gt 0) {
      # Next Start pattern only while the state is provably
      # unchanged; a late toggle must never be toggled back.
      if ((Test-StartOpen $true) -ne $startWasOpen) {
        $verified = $true
        $startIsOpen = -not $startWasOpen
        break
      }
    }
    $attemptMethod = ''
    try {
      $attemptMethod = Invoke-PatternOnce $target $kind $targetRole $attempts
    } catch {
      [void]$attempts.Add("${kind}:error:$($_.Exception.Message)")
      if (Test-StaleError $_) {
        if ($isStart) {
          # The pattern may have fired and then the element was
          # recreated: verify state before any stale retry, or the
          # retry would toggle Start back.
          $startIsOpen = Test-StartOpen $false
          if ($startIsOpen -ne $startWasOpen) {
            $method = $kind; $acted = $true; $verified = $true
            [void]$attempts.Add("verify-after-${kind}-stale:True")
            break
          }
        }
        if ($actedMethods.Count -eq 0) {
          # Nothing fired yet: re-resolve on a fresh copy/root.
          Throw-UiError 'stale_reference' (
            "Elemento stale prima dell'azione in ambito " +
            "${targetScope}: $($_.Exception.Message)")
        }
        break  # an action may have fired; verify, never retry it
      }
      if (-not $isStart) { throw }
      # Pattern may have acted before raising: never try another
      # Start pattern (double-toggle risk); verify below instead.
      break
    }
    if (-not $attemptMethod) { continue }
    if ($attemptMethod -eq 'already-expanded') {
      $method = 'already-expanded'; $acted = $false
      $submenuExpanded = $true; $verified = $true
      break
    }
    $method = $attemptMethod
    $acted = $true
    [void]$actedMethods.Add($attemptMethod)
    if ($attemptMethod -eq 'expand') { $submenuExpanded = $true }
    if ($isStart) {
      # Win11 Start patterns can no-op, and the menu can also open
      # slowly: verify with a minimum wait before declaring failure
      # (a too-early verdict made the fallback click close the menu
      # the pattern had just opened). The wait may exceed the
      # nominal search budget; it is bounded and the Python invoke
      # timeout is the outer guard.
      $waitMs = [Math]::Max(900, [Math]::Min(1500,
        $budget - $watch.ElapsedMilliseconds))
      $startIsOpen = Wait-StartToggle $startWasOpen $waitMs
      $verified = ($startIsOpen -ne $startWasOpen)
      [void]$attempts.Add("verify-after-${attemptMethod}:$verified")
      # Un solo pattern acted per clic Start: se il rilevatore e'
      # cieco (cloaked/non-foreground) un secondo pattern o un clic
      # coordinato puo' richiudere Start appena aperto. Esito
      # acted_unverified dichiarato, mai doppio toggle.
      break
    }
  }

  if ($isStart) {
    if (-not $verified) {
      # One last state check before any coordinate click.
      $startIsOpen = Test-StartOpen $false
      $verified = ($startIsOpen -ne $startWasOpen)
    }
    if (-not $verified -and $actedMethods.Count -eq 0) {
      try {
        $current = $target.Current
        $click = Invoke-CoordinateClick $target $current $params 220
      } catch {
        if (Test-StaleError $_) {
          $script:lastClickRefusal = 'elemento Start stale per click'
        } else {
          $script:lastClickRefusal = $_.Exception.Message
        }
        $click = $null
      }
      if ($null -ne $click) {
        [void]$attempts.Add("coordinate-click:ok:$($click.x),$($click.y)")
        $fallbackReason = if ($method) {
          "pattern $method senza effetto verificato su Start"
        } else { 'nessun pattern azionabile su Start' }
        $method = if ($method) { "$method+coordinate-click" }
          else { 'coordinate-click' }
        $acted = $true
        $waitMs = [Math]::Max(900, [Math]::Min(1500,
          $budget - $watch.ElapsedMilliseconds))
        $startIsOpen = Wait-StartToggle $startWasOpen $waitMs
        $verified = ($startIsOpen -ne $startWasOpen)
        [void]$attempts.Add("verify-after-coordinate-click:$verified")
      } else {
        [void]$attempts.Add(
          "coordinate-click:refused:${script:lastClickRefusal}")
        $fallbackReason = $script:lastClickRefusal
      }
    }
    if (-not $verified) {
      if ($actedMethods.Count -gt 0) {
        $fallbackReason = 'acted_unverified: pattern azionato ma ' +
          'stato Start non verificabile; nessun secondo tentativo'
        [void]$attempts.Add('acted_unverified:True')
      } elseif ($actedMethods.Count -eq 0 -and $null -eq $click -and
          $fallbackReason -like '*physical_not_armed*') {
        Throw-UiError 'physical_not_armed' (
          "Start: nessun pattern semantico azionabile e fallback " +
          "coordinato DISARMATO; nessun key_down inviato " +
          "(tentativi: $($attempts -join '; '))")
      } elseif ($actedMethods.Count -eq 0 -and $null -eq $click -and
          $fallbackReason -like '*stale*') {
        Throw-UiError 'stale_reference' (
          "Start stale e non azionato (tentativi: " +
          "$($attempts -join '; '))")
      } else {
        Throw-UiError 'no_pattern' (
          "Start non ha cambiato stato (aperto prima=$startWasOpen, " +
          "dopo=$startIsOpen; tentativi: $($attempts -join '; '))")
      }
    }
  } elseif (-not $method -and
      $targetScope -in @('menu','popup','shell','foreground')) {
    # No semantic pattern at all: the user explicitly activated this
    # exact control, so a hit-tested click inside its rectangle is
    # the same intent -- with the element-level safety checks.
    Test-InvokeDeadline $watch $budget $targetScope $targetRole `
      ([string]$current.Name)
    try { $current = $target.Current } catch {
      if (Test-StaleError $_) {
        Throw-UiError 'stale_reference' (
          "Elemento stale prima del click in ambito ${targetScope}")
      }
      throw
    }
    $clickDwell = if ($targetScope -eq 'shell') { 220 } else { 60 }
    $click = Invoke-CoordinateClick $target $current $params $clickDwell
    if ($null -ne $click) {
      $method = 'coordinate-click'; $acted = $true
      $fallbackReason = 'nessun pattern azionabile'
      [void]$attempts.Add("coordinate-click:ok:$($click.x),$($click.y)")
    } else {
      [void]$attempts.Add(
        "coordinate-click:refused:${script:lastClickRefusal}")
      $fallbackReason = $script:lastClickRefusal
    }
  }
  if (-not $method) {
    try {
      $target.SetFocus(); $method = 'focus'; $acted = $false
      [void]$attempts.Add('focus:ok')
    } catch {
      if (Test-StaleError $_) {
        Throw-UiError 'stale_reference' (
          "Elemento stale in ambito ${targetScope}")
      }
      Throw-UiError 'no_pattern' (
        "Nessun pattern azionabile in ambito $targetScope" +
        $(if ($fallbackReason) { " (fallback coordinato rifiutato: $fallbackReason)" } else { '' }))
    }
  }
  return @{
    invoked = [bool]$acted
    acted = [bool]$acted
    name = Cap-Text ([string]$current.Name) 500
    role = $targetRole
    automation_id = Cap-Text ([string]$current.AutomationId) 500
    id = Get-RuntimeId $target
    method = $method
    mode = 'invoke'
    scope = $targetScope
    attempts = @($attempts)
    verified = $verified
    acted_unverified = [bool]($isStart -and $acted -and -not $verified)
    submenu_expanded = $submenuExpanded
    is_start = [bool]$isStart
    start_open_before = $startWasOpen
    start_open_after = $startIsOpen
    click_x = if ($null -ne $click) { $click.x } else { $null }
    click_y = if ($null -ne $click) { $click.y } else { $null }
    hover_x = $null; hover_y = $null
    fallback_reason = $fallbackReason
    mouse_used = [bool]($method -like '*coordinate-click*')
    mouse_restored = [bool][MuseControlUiaNative]::LastCursorRestored
    user_cursor_before = @([MuseControlUiaNative]::LastCursorBeforeX, [MuseControlUiaNative]::LastCursorBeforeY)
    user_cursor_after = @([MuseControlUiaNative]::LastCursorAfterX, [MuseControlUiaNative]::LastCursorAfterY)
    keyboard_used = $false
    input_mode = if ($method -like '*coordinate-click*') { 'physical-sendinput' } else { 'semantic-uia' }
  }
}

function Invoke-UiElement($params) {
  $name = Cap-Text ([string]$params.name) 500
  $role = Cap-Text ([string]$params.role) 100
  $aid = Cap-Text ([string]$params.automation_id) 500
  $elementId = Cap-Text ([string]$params.element_id) 200
  $handle = [int64]$params.native_handle
  $budget = 4000
  try { if ($params.budget_ms) { $budget = [int]$params.budget_ms } } catch {}
  if ($budget -lt 500) { $budget = 500 }
  if ($budget -gt 30000) { $budget = 30000 }
  $searchWatch = [System.Diagnostics.Stopwatch]::StartNew()
  $targetedWindow = [bool]($params.targeted_window -and $handle -gt 0 -and
    [string]$params.mode -in @('resolve','set_value','focus'))
  if (-not $name -and -not $aid -and -not $elementId -and
      -not $targetedWindow) {
    Throw-UiError 'invalid_request' 'Nome, automation_id o element_id mancante'
  }
  [void](Reset-UiaRoot)
  # Selective FindAll condition: automation_id and/or role, plus the
  # exact name only when no stronger identity exists. A name-only or
  # TrueCondition scan over a big scope is the uninterruptible cost
  # this avoids; normalized-name misses are recovered by the
  # found==0 rescan below.
  $conditions = @()
  if ($aid) {
    $conditions += New-Object System.Windows.Automation.PropertyCondition(
      [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $aid)
  }
  $roleType = Get-ControlType $role
  if ($null -ne $roleType) {
    $conditions += New-Object System.Windows.Automation.PropertyCondition(
      [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
      $roleType)
  }
  if ($name -and -not $aid -and -not $elementId) {
    $conditions += New-Object System.Windows.Automation.PropertyCondition(
      [System.Windows.Automation.AutomationElement]::NameProperty, $name)
  }
  if ($targetedWindow -and $conditions.Count -eq 0) {
    # Scoperta campo nella sola finestra hwnd: ruoli editabili,
    # mai FindAll desktop/scan globale.
    $editableConditions = @()
    foreach ($editableRole in @('Edit','Document','ComboBox','Custom')) {
      $editableConditions += New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        (Get-ControlType $editableRole))
    }
    $conditions += New-Object System.Windows.Automation.OrCondition(
      [System.Windows.Automation.Condition[]]$editableConditions)
  }
  $condition = $null
  if ($conditions.Count -eq 1) {
    $condition = $conditions[0]
  } elseif ($conditions.Count -gt 1) {
    $condition = New-Object System.Windows.Automation.AndCondition(
      [System.Windows.Automation.Condition[]]$conditions)
  }
  # Scope order: open menus, popups, shell/taskbars, foreground, then
  # each other top-level window. Never a FindAll on the desktop root:
  # it walks every app (Brave's DOM included) and cannot be bounded.
  # The Brave control window is skipped as a search scope unless the
  # caller pinned its handle: semantic targets live in the controlled
  # apps, and scanning the control page is the expensive false scope.
  $normalizedName = Normalize-UiName $name
  $attempts = New-Object System.Collections.ArrayList
  $disabledFound = $false
  $lastActionError = ''
  $sawStale = $false
  # Resolve loop: a stale reference before anything acted retries
  # once on a fresh root/top-level enumeration (Explorer/XAML host
  # recreated between scan and click -- the Start first-click
  # failure). Actions are never retried: Invoke-Target only reports
  # stale_reference when nothing has fired.
  for ($resolveAttempt = 0; $resolveAttempt -lt 2; $resolveAttempt++) {
    $sawStale = $false
    $triedRids = @{}
    $script:stopwatch = $searchWatch
    $script:budgetMs = $budget
    $script:phaseDeadlineMs = [int][Math]::Min($budget,
      [Math]::Max(400, $budget * 0.35))
    $script:truncated = $false
    $script:truncationReasons = New-Object System.Collections.ArrayList
    $script:softTruncationReasons = New-Object System.Collections.ArrayList
    $top = $null
    $scopes = New-Object System.Collections.ArrayList
    if ($targetedWindow) {
      # v53 targeted: AutomationElement.FromHandle(hwnd) e solo i
      # suoi discendenti. Indipendente da scan globale stale-cache
      # budget:shell (campo Blocco note assente in elenco v52).
      $script:phaseDeadlineMs = $budget
      $targetRoot = $null
      try {
        $targetRoot = [System.Windows.Automation.AutomationElement]::FromHandle(
          [IntPtr]$handle)
      } catch {
        Throw-UiError 'stale_reference' (
          "Finestra target hwnd $handle non risolvibile via " +
          "AutomationElement.FromHandle: $($_.Exception.Message)")
      }
      if ($null -eq $targetRoot) {
        Throw-UiError 'stale_reference' (
          "Finestra target hwnd $handle non trovata via FromHandle")
      }
      [void]$scopes.Add(@{ el = $targetRoot; scope = 'target-window' })
      $top = @{ menus = @(); popups = @(); shells = @(); others = @()
                foreground = $null; foreground_kind = ''
                foreground_hwnd = 0; foreground_is_control = $false
                next_foreground = $null; control_handles = @() }
    } else {
    $top = Get-TopLevel
    $script:phaseDeadlineMs = $budget
    foreach ($menu in $top.menus) { [void]$scopes.Add(@{ el = $menu; scope = 'menu' }) }
    foreach ($popup in $top.popups) { [void]$scopes.Add(@{ el = $popup; scope = 'popup' }) }
    # Shell scope order: the Start button lives on the taskbar, Start
    # menu items in the host; search the likely home first so a
    # same-named control in the other surface cannot win by scope order.
    $aidNormalized = $aid.ToLowerInvariant() -replace '[^a-z0-9]', ''
    $shellOrder = if (($aidNormalized.EndsWith('startbutton') -and -not $aidNormalized.Contains('restart')) -or
        (Normalize-UiName $name) -in @('start','avvio')) {
      @('Shell_TrayWnd','Shell_SecondaryTrayWnd','StartMenuExperienceHost',
        'ShellExperienceHost','SearchHost','SearchMenuExperienceHost',
        'Widgets','WidgetBoard',
        'NotifyIconOverflowWindow','Progman','WorkerW')
    } else {
      @('StartMenuExperienceHost','ShellExperienceHost','SearchHost',
        'SearchMenuExperienceHost','Widgets','WidgetBoard',
        'Shell_TrayWnd','Shell_SecondaryTrayWnd',
        'NotifyIconOverflowWindow','Progman','WorkerW')
    }
    foreach ($shellClass in $shellOrder) {
      foreach ($shell in $top.shells) {
        if ([string]$shell.surface_class -eq $shellClass) {
          [void]$scopes.Add(@{ el = $shell.el; scope = 'shell' })
        }
      }
    }
    if ($null -ne $top.foreground -and $top.foreground_kind -eq 'foreground') {
      $fgHandle = [int64]$top.foreground_hwnd
      if (-not $top.foreground_is_control -or $handle -eq $fgHandle) {
        [void]$scopes.Add(@{ el = $top.foreground; scope = 'foreground' })
      }
    }
    if ($top.foreground_is_control -and
        $null -ne $top.next_foreground) {
      [void]$scopes.Add(@{ el = $top.next_foreground; scope = 'window' })
    }
    $windowScopes = 0
    foreach ($other in $top.others) {
      if ($windowScopes -ge 12) { break }
      Test-InvokeDeadline $searchWatch $budget 'window' $role $name
      try {
        $otherCurrent = $other.Current
        $otherHandle = [int64]$otherCurrent.NativeWindowHandle
        $otherTitle = (Cap-Text ([string]$otherCurrent.Name) 500).ToLowerInvariant()
        $otherProcess = Get-ProcessName $otherCurrent.ProcessId
        $otherIsBrave = if ($otherProcess) {
          Test-IsBraveProcess $otherProcess
        } else { $otherTitle.Contains('brave') }
        $isControl = [bool]($otherTitle.Contains('muse//control') -or $top.control_handles -contains $otherHandle)
        if ($isControl -and $handle -ne $otherHandle) { continue }
      } catch {
        if ($_.Exception.Message -like 'timeout|*') { throw }
        continue
      }
      [void]$scopes.Add(@{ el = $other; scope = 'window' })
      $windowScopes += 1
    }
    }

    foreach ($entry in $scopes) {
      Test-InvokeDeadline $searchWatch $budget $entry.scope $role $name
      $search = @{
        name = $name; role = $role; aid = $aid; elementId = $elementId
        handle = $handle; normalizedName = $normalizedName
        watch = $searchWatch; budget = $budget; scope = $entry.scope
        mode = [string]$params.mode; source = [string]$params.source
        expected_x = $params.expected_x; expected_y = $params.expected_y
        expected_width = $params.expected_width
        expected_height = $params.expected_height
        controlHandles = @($top.control_handles)
      }
      $found = New-Object System.Collections.ArrayList
      $seenHere = @{}
      $script:lastSearchStale = $false
      try {
        $pool = Get-ScopePool $entry $condition $searchWatch $budget $role $name
        Collect-Matches $pool $found $seenHere $search
      } catch {
        if ($_.Exception.Message -like 'timeout|*') { throw }
        if (Test-StaleError $_) { $sawStale = $true }
        [void]$attempts.Add("search-error:$($entry.scope):$($_.Exception.Message)")
        continue
      }
      if ($script:lastSearchStale) { $sawStale = $true }
      if ($found.Count -eq 0 -and ($name -or $aid) -and
          $entry.scope -in @('menu','popup','shell','foreground','window','target-window')) {
        # Rescan broader whenever nothing matched: exact FindAll
        # misses '&Nuovo' asked as 'Nuovo', localized Start labels,
        # and role reclassification (Button vs Custom).
        Test-InvokeDeadline $searchWatch $budget $entry.scope $role $name
        $rescanCondition = $null
        $useManualRescan = $false
        if ($aid) {
          $rescanCondition = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::AutomationIdProperty,
            $aid)
        } elseif ($null -ne $roleType) {
          $rescanCondition = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            $roleType)
        } else {
          # Name-only: bounded manual walk recovers mnemonic/
          # localized names the exact condition missed, in every
          # scope (Start label localizzata in shell inclusa).
          $useManualRescan = $true
        }
        if ($null -ne $rescanCondition -or $useManualRescan) {
          try {
            $pool = Get-ScopePool $entry $rescanCondition $searchWatch `
              $budget $role $name
            Collect-Matches $pool $found $seenHere $search
          } catch {
            if ($_.Exception.Message -like 'timeout|*') { throw }
            if (Test-StaleError $_) { $sawStale = $true }
            [void]$attempts.Add(
              "rescan-error:$($entry.scope):$($_.Exception.Message)")
            continue
          }
          if ($script:lastSearchStale) { $sawStale = $true }
        }
        if ($found.Count -eq 0 -and -not $useManualRescan -and
            ([string]$params.mode -in @('resolve','set_value','focus') -or
             $role -in @('Edit','Document','ComboBox') -or
             (Normalize-UiName $name) -in @('start','avvio') -or
             ($aidNormalized.EndsWith('startbutton') -and
              -not $aidNormalized.Contains('restart')))) {
          # v48 rescan manuale limitato: FindAll aid+ruolo perde il
          # twin riclassificato (Start Button<->Custom, Edit<->
          # Custom) e il fallback Start/Edit restava not_visible/
          # not_found pur essendo il controllo in scope shell.
          # Walk limitato (visited/deadline in Get-ScopePool),
          # identita' verificata in Collect-Matches.
          Test-InvokeDeadline $searchWatch $budget $entry.scope $role $name
          try {
            $pool = Get-ScopePool $entry $null $searchWatch `
              $budget $role $name
            Collect-Matches $pool $found $seenHere $search
          } catch {
            if ($_.Exception.Message -like 'timeout|*') { throw }
            if (Test-StaleError $_) { $sawStale = $true }
            [void]$attempts.Add(
              "manual-rescan-error:$($entry.scope):$($_.Exception.Message)")
          }
          if ($script:lastSearchStale) { $sawStale = $true }
        }
      }
      if ($found.Count -eq 0) { continue }
      # Score every candidate; identity beats geometry, expected
      # bounds break ties toward the copy the caller actually saw,
      # and a stale copy scores below every live one.
      $scored = New-Object System.Collections.ArrayList
      foreach ($item in $found) {
        $score = 0
        $itemStale = $false
        try {
          $itemCurrent = $item.Current
          $itemRole = Get-Role $item
          if ($itemCurrent.IsEnabled) { $score += 2 }
          if (-not $itemCurrent.IsOffscreen) { $score += 2 }
          $itemBounds = $itemCurrent.BoundingRectangle
          if ($itemBounds.Width -gt 0 -and $itemBounds.Height -gt 0) {
            $score += 2
            try {
              if ($params -and $params.expected_width) {
                $cx = (Safe-Int $itemBounds.X) +
                  [int]((Safe-Int $itemBounds.Width) / 2)
                $cy = (Safe-Int $itemBounds.Y) +
                  [int]((Safe-Int $itemBounds.Height) / 2)
                if ($cx -ge [int]$params.expected_x - 6 -and
                    $cy -ge [int]$params.expected_y - 6 -and
                    $cx -le [int]$params.expected_x +
                      [int]$params.expected_width + 6 -and
                    $cy -le [int]$params.expected_y +
                      [int]$params.expected_height + 6) {
                  $score += 6
                }
              }
            } catch {}
          }
          if ($itemCurrent.HasKeyboardFocus) { $score += 1 }
          $itemAid = [string]$itemCurrent.AutomationId
          if ($itemAid) { $score += 1 }
          if ([string]$params.mode -in @('resolve','set_value','focus')) {
            # Campo targeted senza identita' forte: Value scrivibile
            # e ruolo Edit/Document vincono sui Custom contenitore;
            # pari punteggio resta ambiguo dichiarato.
            if ($itemRole -in @('Edit','Document')) { $score += 5 }
            elseif ($itemRole -eq 'ComboBox') { $score += 3 }
            $valueProbe = $null
            try {
              if ($item.TryGetCurrentPattern(
                  [System.Windows.Automation.ValuePattern]::Pattern,
                  [ref]$valueProbe) -and
                  -not $valueProbe.Current.IsReadOnly) {
                $score += 8
              }
            } catch {}
            if ($itemCurrent.IsPassword) { $score -= 100 }
          }
          if ($aid -and (($itemAid.ToLowerInvariant() -replace
                '[^a-z0-9]', '') -eq $aidNormalized)) { $score += 6 }
          if ($role -and $itemRole -eq $role) { $score += 3 }
          elseif ($role) { $score += 1 }
          if ($normalizedName -and
              (Normalize-UiName $itemCurrent.Name) -eq $normalizedName) {
            $score += 4
          }
          if (Test-IsStartElement $itemCurrent $entry.scope $itemRole) {
            $score += 8
          }
          if ($elementId -and (Get-RuntimeId $item) -eq $elementId) {
            $score += 8
          }
        } catch {
          if (Test-StaleError $_) {
            $itemStale = $true; $sawStale = $true; $score = -100
          }
        }
        [void]$scored.Add(@{
          el = $item; score = $score; stale = $itemStale })
      }
      $ordered = @($scored | Sort-Object -Property score -Descending)
      if ($ordered.Count -gt 1 -and
          $ordered[0].score -eq $ordered[1].score -and
          -not $ordered[0].stale -and -not $ordered[1].stale -and
          $ordered[0].score -ge 0) {
        # Genuine tie between live, distinct controls: refuse rather
        # than act on a guess. Overlapping duplicates were already
        # folded in Collect-Matches and never reach here.
        $script:lastCandidates = @(
          foreach ($candidate in @($ordered | Select-Object -First 20)) {
            Describe-Candidate $candidate.el $entry.scope
          }
        )
        Throw-UiError 'ambiguous' "Piu controlli corrispondono a '$role $name' in ambito $($entry.scope): specifica automation_id, element_id o native_handle"
      }
      foreach ($candidate in $ordered) {
        $best = $candidate.el
        $bestRid = Get-RuntimeId $best
        if ($bestRid -and $triedRids.ContainsKey($bestRid)) { continue }
        if ($bestRid) { $triedRids[$bestRid] = $true }
        $bestCurrent = $null
        try { $bestCurrent = $best.Current } catch {
          [void]$attempts.Add("stale:$($entry.scope):$($_.Exception.Message)")
          $sawStale = $true
          continue
        }
        if (-not $bestCurrent.IsEnabled) {
          # A disabled copy must not mask an enabled copy.
          $disabledFound = $true
          [void]$attempts.Add("disabled:$($entry.scope)")
          continue
        }
        try {
          return Invoke-Target $best $entry.scope $params $searchWatch `
            $budget $attempts
        } catch {
          $message = [string]$_.Exception.Message
          if ($message -like 'stale_reference|*') {
            # Nothing fired on this copy: try the next candidate,
            # then a fresh-root resolve.
            $sawStale = $true
            [void]$attempts.Add("stale-candidate:$($entry.scope)")
            continue
          }
          # Timeout/ambiguity and Start verification failures are
          # final: retrying could toggle Start back or start work
          # past the deadline. Other pattern errors try the next
          # candidate/scope.
          if ($message -like 'timeout|*' -or
              $message -like 'ambiguous|*' -or
              $message -like 'no_pattern|*Start non ha cambiato*') {
            throw
          }
          $lastActionError = $message
          [void]$attempts.Add("scope-error:$($entry.scope):$message")
          continue
        }
      }
    }
    if ($resolveAttempt -eq 0 -and $sawStale) {
      [void]$attempts.Add('retry:fresh-root')
      [void](Reset-UiaRoot)
      # Fresh resolve gets its own bounded slice; the Python invoke
      # timeout remains the outer guard.
      $budget = [Math]::Min(8000, [Math]::Max($budget,
        $searchWatch.ElapsedMilliseconds + 2000))
      continue
    }
    break
  }
  if ($sawStale -and -not $lastActionError) {
    Throw-UiError 'stale_reference' (
      "Riferimento stale non risolto per $role $name $aid " +
      "(tentativi: $($attempts -join '; ')); ri-scansionare")
  }
  if ($lastActionError) {
    Throw-UiError 'error' (
      "Invoke fallito in tutti gli ambiti: $lastActionError " +
      "(tentativi: $($attempts -join '; '))")
  }
  if ($disabledFound) {
    Throw-UiError 'not_enabled' "Controllo disabilitato: $role $name"
  }
  if ($script:truncationReasons -contains 'budget:toplevel' -or
      $script:truncationReasons -contains 'toplevel_cap') {
    Throw-UiError 'timeout' (
      "Enumerazione finestre oltre deadline: controllo non cercato " +
      "in tutti gli ambiti: $role $name")
  }
  foreach ($attempt in $attempts) {
    if ([string]$attempt -like 'search-error:*' -or
        [string]$attempt -like 'rescan-error:*') {
      Throw-UiError 'error' (
        "Ricerca controllo fallita: $($attempts -join '; ')")
    }
  }
  if ($elementId -and -not $name -and -not $aid) {
    Throw-UiError 'stale_reference' (
      "element_id non piu presente: $elementId; ri-scansionare")
  }
  Throw-UiError 'not_found' "Controllo non trovato: $role $name $aid"
}


function Get-WindowFields($params) {
  # v53 scoperta targeted: FromHandle(hwnd) + discendenti editabili
  # della sola finestra, indipendente dallo scan globale. Sola
  # lettura (pattern dichiarati, nessun focus/clic/tastiera).
  $handle = [int64]$params.native_handle
  if ($handle -le 0) {
    Throw-UiError 'invalid_request' 'window_fields: native_handle mancante'
  }
  $budget = 4000
  try { if ($params.budget_ms) { $budget = [int]$params.budget_ms } } catch {}
  if ($budget -lt 500) { $budget = 500 }
  if ($budget -gt 30000) { $budget = 30000 }
  $watch = [System.Diagnostics.Stopwatch]::StartNew()
  [void](Reset-UiaRoot)
  $root = $null
  try {
    $root = [System.Windows.Automation.AutomationElement]::FromHandle(
      [IntPtr]$handle)
  } catch {
    Throw-UiError 'stale_reference' (
      "Finestra hwnd $handle non risolvibile via FromHandle: " +
      "$($_.Exception.Message)")
  }
  if ($null -eq $root) {
    Throw-UiError 'stale_reference' "Finestra hwnd $handle non trovata via FromHandle"
  }
  $rootCurrent = $root.Current
  $windowTitle = Cap-Text ([string]$rootCurrent.Name) 500
  $processName = Get-ProcessName $rootCurrent.ProcessId
  $conditions = @()
  foreach ($editableRole in @('Edit','Document','ComboBox','Custom')) {
    $conditions += New-Object System.Windows.Automation.PropertyCondition(
      [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
      (Get-ControlType $editableRole))
  }
  $condition = New-Object System.Windows.Automation.OrCondition(
    [System.Windows.Automation.Condition[]]$conditions)
  $pool = New-Object System.Collections.ArrayList
  if ((Get-Role $root) -in @('Edit','Document','ComboBox','Custom')) {
    [void]$pool.Add($root)
  }
  try {
    $descendants = $root.FindAll(
      [System.Windows.Automation.TreeScope]::Descendants, $condition)
    foreach ($item in $descendants) {
      if ($pool.Count -ge 200) { break }
      [void]$pool.Add($item)
    }
  } catch {
    if (Test-StaleError $_) {
      Throw-UiError 'stale_reference' (
        "Finestra hwnd $handle stale durante window_fields: " +
        "$($_.Exception.Message)")
    }
    throw
  }
  $fields = New-Object System.Collections.ArrayList
  $seen = @{}
  foreach ($item in $pool) {
    if ($watch.ElapsedMilliseconds -ge $budget) {
      Throw-UiError 'timeout' "window_fields oltre budget di $budget ms per hwnd $handle"
    }
    try {
      $current = $item.Current
      $rid = Get-RuntimeId $item
      if ($rid -and $seen.ContainsKey($rid)) { continue }
      if ($rid) { $seen[$rid] = $true }
      $bounds = $current.BoundingRectangle
      $patterns = New-Object System.Collections.ArrayList
      $valuePattern = $null
      $hasValue = $false; $readOnly = $false
      try {
        $hasValue = $item.TryGetCurrentPattern(
          [System.Windows.Automation.ValuePattern]::Pattern,
          [ref]$valuePattern)
        if ($hasValue) {
          [void]$patterns.Add('Value')
          $readOnly = [bool]$valuePattern.Current.IsReadOnly
        }
      } catch {}
      $textPattern = $null
      try {
        if ($item.TryGetCurrentPattern(
            [System.Windows.Automation.TextPattern]::Pattern,
            [ref]$textPattern)) { [void]$patterns.Add('Text') }
      } catch {}
      $role = Get-Role $item
      [void]$fields.Add(@{
        name = Cap-Text ([string]$current.Name) 500
        display_name = Cap-Text ([string]$current.Name) 500
        role = $role
        automation_id = Cap-Text ([string]$current.AutomationId) 500
        class_name = Cap-Text ([string]$current.ClassName) 200
        id = $rid; element_id = $rid
        native_handle = $handle
        owner_native_handle = $handle
        element_native_handle = [int64]$current.NativeWindowHandle
        source = 'target-window'; scope = 'target-window'
        x = Safe-Int $bounds.X; y = Safe-Int $bounds.Y
        width = Safe-Int $bounds.Width; height = Safe-Int $bounds.Height
        bounds = @{ x = Safe-Int $bounds.X; y = Safe-Int $bounds.Y
                    width = Safe-Int $bounds.Width
                    height = Safe-Int $bounds.Height }
        enabled = [bool]$current.IsEnabled
        offscreen = [bool]$current.IsOffscreen
        focused = [bool]$current.HasKeyboardFocus
        password = [bool]$current.IsPassword
        read_only = [bool]$readOnly
        patterns = @($patterns); patterns_known = $true
        editable = [bool]($hasValue -and -not $readOnly -and
                          -not $current.IsPassword)
        set_value_capable = [bool]($hasValue -and -not $readOnly -and
                                   -not $current.IsPassword)
        process_name = $processName; window_title = $windowTitle
        title = $windowTitle
      })
    } catch {
      if ($_.Exception.Message -like 'timeout|*') { throw }
      continue
    }
  }
  return @{
    verified = $true; resolved = $true
    method = 'window-fields-from-handle'
    discovery = 'uia-from-handle'; targeted_window = $true
    native_handle = $handle; owner_native_handle = $handle
    window_title = $windowTitle; title = $windowTitle
    process_name = $processName
    fields = @($fields); total = $fields.Count; shown = $fields.Count
    elapsed_ms = [int]$watch.ElapsedMilliseconds
    mouse_used = $false; keyboard_used = $false; focus_used = $false
    input_mode = 'semantic-uia'
  }
}

function Get-PointPatternInfo($cand) {
  # v59: pattern/stato reali del candidato. Invoke e' un comando
  # senza stato; Toggle/ExpandCollapse mantengono stato e vanno
  # scelti prima per Start/dropdown/SplitButton/MenuItem.
  $patterns = New-Object System.Collections.ArrayList
  $state = @{}
  $pattern = $null
  try {
    if ($cand.TryGetCurrentPattern(
        [System.Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) {
      [void]$patterns.Add('Invoke')
    }
  } catch {}
  $pattern = $null
  try {
    if ($cand.TryGetCurrentPattern(
        [System.Windows.Automation.ExpandCollapsePattern]::Pattern,
        [ref]$pattern)) {
      [void]$patterns.Add('ExpandCollapse')
      $state['expand_collapse'] = [string]$pattern.Current.ExpandCollapseState
    }
  } catch {}
  $pattern = $null
  try {
    if ($cand.TryGetCurrentPattern(
        [System.Windows.Automation.TogglePattern]::Pattern, [ref]$pattern)) {
      [void]$patterns.Add('Toggle')
      $state['toggle'] = [string]$pattern.Current.ToggleState
    }
  } catch {}
  $pattern = $null
  try {
    if ($cand.TryGetCurrentPattern(
        [System.Windows.Automation.SelectionItemPattern]::Pattern,
        [ref]$pattern)) {
      [void]$patterns.Add('SelectionItem')
      $state['selected'] = [bool]$pattern.Current.IsSelected
    }
  } catch {}
  $pattern = $null
  try {
    if ($script:LegacyPattern -and $cand.TryGetCurrentPattern(
        $script:LegacyPattern, [ref]$pattern)) {
      [void]$patterns.Add('LegacyIAccessible')
      try { $state['legacy_default_action'] = [string]$pattern.Current.DefaultAction } catch {}
    }
  } catch {}
  return @{ patterns = @($patterns); state = $state }
}

function Test-IsDropdownElement($current, $role, $info) {
  if ($role -in @('SplitButton','MenuItem','Menu','ComboBox')) {
    return $true
  }
  if (@($info.patterns) -contains 'ExpandCollapse') { return $true }
  $identity = (([string]$current.AutomationId) + ' ' +
    ([string]$current.ClassName) + ' ' + ([string]$current.Name)
    ).ToLowerInvariant()
  return [bool]($identity -match 'dropdown|drop-down|splitbutton|split-button|menubutton|menu-button')
}

function Invoke-PointPatternOnce($cand, $kind, $role, $attempts) {
  # Una strategia stateful alla volta, con verifica stato prima/dopo.
  # Expand su tendina gia' aperta la chiude (semantica clic diretto),
  # non dichiara already-expanded come successo.
  $beforeInfo = Get-PointPatternInfo $cand
  $before = $beforeInfo.state
  $method = ''
  if ($kind -eq 'expand') {
    $pattern = $null
    if ($cand.TryGetCurrentPattern(
        [System.Windows.Automation.ExpandCollapsePattern]::Pattern,
        [ref]$pattern)) {
      $expandState = $pattern.Current.ExpandCollapseState
      if ($expandState -eq [System.Windows.Automation.ExpandCollapseState]::Expanded) {
        $pattern.Collapse(); $method = 'collapse'
      } elseif ($expandState -eq [System.Windows.Automation.ExpandCollapseState]::Collapsed -or
          $expandState -eq [System.Windows.Automation.ExpandCollapseState]::PartiallyExpanded) {
        $pattern.Expand(); $method = 'expand'
      } else {
        [void]$attempts.Add('expand:leaf')
      }
      if ($method) { [void]$attempts.Add("${method}:ok") }
    }
  } else {
    $method = Invoke-PatternOnce $cand $kind $role $attempts
  }
  if (-not $method) {
    return @{ method = ''; acted = $false; effect_verified = $false
      patterns = @($beforeInfo.patterns); state_before = $before
      state_after = $before }
  }
  $after = (Get-PointPatternInfo $cand).state
  $effect = $null
  $stateKey = if ($kind -eq 'expand') { 'expand_collapse' }
    elseif ($kind -eq 'toggle') { 'toggle' }
    elseif ($kind -eq 'select') { 'selected' } else { '' }
  if ($stateKey -and $before.ContainsKey($stateKey)) {
    $deadline = [DateTime]::UtcNow.AddMilliseconds(800)
    while ([DateTime]::UtcNow -lt $deadline -and
        [string]$after[$stateKey] -eq [string]$before[$stateKey]) {
      Start-Sleep -Milliseconds 50
      $after = (Get-PointPatternInfo $cand).state
    }
    $effect = [bool]([string]$after[$stateKey] -ne [string]$before[$stateKey])
  } elseif ($before.ContainsKey('expand_collapse') -or
      $before.ContainsKey('toggle')) {
    # Legacy/Invoke su controllo stateful: effetto osservabile.
    $deadline = [DateTime]::UtcNow.AddMilliseconds(800)
    while ([DateTime]::UtcNow -lt $deadline -and
        [string]$after['expand_collapse'] -eq [string]$before['expand_collapse'] -and
        [string]$after['toggle'] -eq [string]$before['toggle']) {
      Start-Sleep -Milliseconds 50
      $after = (Get-PointPatternInfo $cand).state
    }
    $effect = [bool](
      [string]$after['expand_collapse'] -ne [string]$before['expand_collapse'] -or
      [string]$after['toggle'] -ne [string]$before['toggle'])
  }
  return @{ method = $method; acted = $true; effect_verified = $effect
    patterns = @($beforeInfo.patterns); state_before = $before
    state_after = $after }
}

function Get-BoundsDistance($bounds, $px, $py) {
  $dx = 0.0; $dy = 0.0
  if ($px -lt [double]$bounds.X) { $dx = [double]$bounds.X - $px }
  elseif ($px -gt ([double]$bounds.X + [double]$bounds.Width)) {
    $dx = $px - ([double]$bounds.X + [double]$bounds.Width)
  }
  if ($py -lt [double]$bounds.Y) { $dy = [double]$bounds.Y - $py }
  elseif ($py -gt ([double]$bounds.Y + [double]$bounds.Height)) {
    $dy = $py - ([double]$bounds.Y + [double]$bounds.Height)
  }
  return [Math]::Sqrt(($dx * $dx) + ($dy * $dy))
}

function New-TargetedCandidateDiag($current, $role, $info, $isStart,
    $isDropdown, $source, $px, $py, $accepted) {
  $cb = $current.BoundingRectangle
  $distance = Get-BoundsDistance $cb $px $py
  $centerX = [double]$cb.X + ([double]$cb.Width / 2.0)
  $centerY = [double]$cb.Y + ([double]$cb.Height / 2.0)
  $centerDistance = [Math]::Sqrt(
    [Math]::Pow($centerX - $px, 2) + [Math]::Pow($centerY - $py, 2))
  return @{
    name = Cap-Text ([string]$current.Name) 200; role = $role
    automation_id = Cap-Text ([string]$current.AutomationId) 200
    class_name = Cap-Text ([string]$current.ClassName) 200
    process_id = [int]$current.ProcessId
    native_handle = [int64]$current.NativeWindowHandle
    is_start = [bool]$isStart; is_dropdown = [bool]$isDropdown
    patterns = @($info.patterns); state = $info.state
    enabled = [bool]$current.IsEnabled; depth = 90
    source = $source; accepted = [bool]$accepted
    distance_px = [Math]::Round($distance, 1)
    center_distance_px = [Math]::Round($centerDistance, 1)
    bounds = @{ x = Safe-Int $cb.X; y = Safe-Int $cb.Y
      width = Safe-Int $cb.Width; height = Safe-Int $cb.Height } }
}

function Find-TargetedPointCandidates($params, $px, $py,
    $hasStart, $hasDropdown) {
  # v59: FromPoint puo' restituire solo Pane sull'isola XAML della
  # taskbar (evidenza reale: Pane, nessun StartButton, solo
  # PostMessage). La risoluzione non dipende piu' da quel hit:
  # cerca AutomationId StartButton nel subtree Shell_TrayWnd /
  # InputSite, e dropdown nel subtree della finestra Explorer.
  # Accettazione stretta: nearest entro 32 px dai bounds, cosi' un
  # clic su Search/icone vicine non diventa Start per prossimita'.
  $entries = New-Object System.Collections.ArrayList
  $diag = @{
    searched = $false; kind = ''; root_handle = 0; root_class = ''
    child_handle = 0; child_class = ''; process_name = ''
    method = ''; visited = 0; found = 0; accepted = 0
    start_accepted = $false; dropdown_accepted = $false
    near_margin_px = 32; candidates = @(); error = ''
    cache_hit = $false; elapsed_ms = 0; deadline_ms = 0
    budget_ms = 0 }
  $rootHandle = 0; $childHandle = 0
  $rootClass = ''; $childClass = ''; $processName = ''
  try { $rootHandle = Safe-Int $params.root_handle } catch {}
  try { $childHandle = Safe-Int $params.child_handle } catch {}
  try { $rootClass = [string]$params.root_class } catch {}
  try { $childClass = [string]$params.child_class } catch {}
  try { $processName = [string]$params.process_name } catch {}
  $diag.root_handle = $rootHandle; $diag.root_class = $rootClass
  $diag.child_handle = $childHandle; $diag.child_class = $childClass
  $diag.process_name = $processName
  $isTray = $rootClass -in @('Shell_TrayWnd','Shell_SecondaryTrayWnd')
  $isExplorer = (-not $isTray) -and (
    $rootClass -eq 'CabinetWClass' -or
    (Normalize-ProcessName $processName) -eq 'explorer')
  if (-not $isTray -and -not $isExplorer) {
    $diag.error = 'contesto non tray/Explorer'
    return @{ entries = $entries; diag = $diag }
  }
  if ($isExplorer -and $hasDropdown) {
    $diag.kind = 'explorer-dropdown'
    $diag.error = 'dropdown gia risolto da FromPoint'
    return @{ entries = $entries; diag = $diag }
  }
  $diag.searched = $true
  $diag.kind = if ($isTray) { 'tray-start' } else { 'explorer-dropdown' }
  $targetedWatch = [System.Diagnostics.Stopwatch]::StartNew()
  $budgetMs = 4000
  try { if ($params.budget_ms) { $budgetMs = [int]$params.budget_ms } } catch {}
  $diag.budget_ms = $budgetMs
  # v62 cache targeted: le strategie pattern (toggle/expand/legacy/
  # invoke) NON ripetono FindAll/raw walk ogni volta (causa timeout
  # client v59). TTL 8 s, chiave root+punto+tipo; elemento COM
  # riusato, pattern riverificato a ogni uso.
  $cacheKey = "$($diag.kind)|$rootHandle|$childHandle|$px,$py"
  if ($script:targetedCache.ContainsKey($cacheKey)) {
    $cached = $script:targetedCache[$cacheKey]
    if (([DateTime]::UtcNow - $cached.at).TotalSeconds -lt 8) {
      $cachedDiag = $cached.diag
      $cachedDiag.cache_hit = $true
      $cachedDiag.elapsed_ms = [int]$targetedWatch.ElapsedMilliseconds
      return @{ entries = $cached.entries; diag = $cachedDiag }
    }
    $script:targetedCache.Remove($cacheKey)
  }
  $rootEl = $null
  foreach ($handle in @($rootHandle, $childHandle)) {
    if ($handle -eq 0) { continue }
    try {
      $rootEl = [System.Windows.Automation.AutomationElement]::FromHandle(
        [IntPtr]$handle)
    } catch { $diag.error = [string]$_.Exception.Message }
    if ($null -ne $rootEl) { break }
  }
  if ($null -eq $rootEl) {
    if (-not $diag.error) { $diag.error = 'FromHandle vuoto' }
    return @{ entries = $entries; diag = $diag }
  }
  $found = New-Object System.Collections.ArrayList
  $targetedDeadlineMs = [Math]::Min(700,
    [Math]::Max(150, [int]($budgetMs * 0.35)))
  $diag.deadline_ms = $targetedDeadlineMs
  $deadline = [DateTime]::UtcNow.AddMilliseconds($targetedDeadlineMs)
  if ($isTray) {
    # Prima query mirata AutomationId=StartButton nel subtree tray.
    try {
      $condition = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty,
        'StartButton')
      $match = $rootEl.FindFirst(
        [System.Windows.Automation.TreeScope]::Descendants, $condition)
      $diag.method = 'findfirst-automation-id-startbutton'
      if ($null -ne $match) { [void]$found.Add($match) }
    } catch { $diag.error = [string]$_.Exception.Message }
  }
  if ($found.Count -eq 0) {
    # Fallback bounded RawView: InputSite/XAML puo' non esporre il
    # figlio in ControlView o con AutomationId variante.
    if (-not $diag.method) { $diag.method = 'raw-subtree-walk' }
    else { $diag.method = $diag.method + '+raw-subtree-walk' }
    $stack = New-Object System.Collections.ArrayList
    [void]$stack.Add(@{ el = $rootEl; depth = 0 })
    $visited = 0
    while ($stack.Count -gt 0 -and $visited -lt 1500 -and
        [DateTime]::UtcNow -lt $deadline) {
      $node = $stack[$stack.Count - 1]
      $stack.RemoveAt($stack.Count - 1)
      $visited += 1
      $el = $node.el
      if ($visited -gt 1) {
        try {
          $current = $el.Current
          $role = Get-Role $el
          $cb = $current.BoundingRectangle
          $near = (Get-BoundsDistance $cb $px $py) -le 32
          if ($current.IsEnabled -and -not $current.IsOffscreen -and
              [double]$cb.Width -gt 0 -and [double]$cb.Height -gt 0) {
            if ($isTray) {
              if (Test-IsStartElement $current 'shell' $role) {
                [void]$found.Add($el)
              }
            } elseif ($near -and $role -in @(
                'SplitButton','MenuItem','Menu','ComboBox','Button',
                'Custom','TreeItem')) {
              $identity = (([string]$current.AutomationId) + ' ' +
                ([string]$current.ClassName) + ' ' +
                ([string]$current.Name)).ToLowerInvariant()
              if ($role -in @('SplitButton','MenuItem','Menu','ComboBox') -or
                  $identity -match 'dropdown|drop-down|splitbutton|split-button|menubutton|menu-button') {
                [void]$found.Add($el)
              }
            }
          }
        } catch {}
      }
      if ([int]$node.depth -ge 14) { continue }
      try { $child = $script:walker.GetFirstChild($el) } catch { continue }
      $children = New-Object System.Collections.ArrayList
      while ($null -ne $child -and $children.Count -lt 256) {
        [void]$children.Add($child)
        try { $child = $script:walker.GetNextSibling($child) } catch { break }
      }
      for ($i = $children.Count - 1; $i -ge 0; $i--) {
        [void]$stack.Add(@{ el = $children[$i]
          depth = ([int]$node.depth + 1) })
      }
    }
    $diag.visited = $visited
  }
  $scored = New-Object System.Collections.ArrayList
  $seen = @{}
  foreach ($el in $found) {
    try {
      $current = $el.Current
      if (-not $current.IsEnabled -or $current.IsOffscreen -or
          $current.IsPassword) { continue }
      $cb = $current.BoundingRectangle
      if ([double]$cb.Width -le 0 -or [double]$cb.Height -le 0 -or
          [double]$cb.Width -gt 10000 -or [double]$cb.Height -gt 10000) {
        continue
      }
      $role = Get-Role $el
      $isStart = $isTray -and (Test-IsStartElement $current 'shell' $role)
      if ($isTray -and -not $isStart) { continue }
      $info = Get-PointPatternInfo $el
      $isDropdown = Test-IsDropdownElement $current $role $info
      if ($isExplorer -and -not $isDropdown) { continue }
      $rid = Get-RuntimeId $el
      $key = if ($rid) { $rid } else {
        ([string]$current.AutomationId) + '|' +
        ([string]$cb.X) + ',' + ([string]$cb.Y) }
      if ($seen.ContainsKey($key)) { continue }
      $seen[$key] = $true
      $distance = Get-BoundsDistance $cb $px $py
      [void]$scored.Add(@{
        el = $el; current = $current; role = $role; info = $info
        is_start = [bool]$isStart; is_dropdown = [bool]$isDropdown
        distance = $distance
        area = ([double]$cb.Width * [double]$cb.Height) })
    } catch {}
  }
  $orderedFound = @($scored | Sort-Object `
    @{ Expression = { $_.distance } }, @{ Expression = { $_.area } })
  $diag.found = $orderedFound.Count
  $candidateDiag = New-Object System.Collections.ArrayList
  $acceptedOne = $false
  foreach ($item in $orderedFound) {
    $accepted = (-not $acceptedOne) -and $item.distance -le 32 -and
      -not ($isTray -and $hasStart)
    $source = if ($isTray) { 'targeted-tray' } else { 'targeted-window' }
    $candDiag = New-TargetedCandidateDiag $item.current $item.role `
      $item.info $item.is_start $item.is_dropdown $source $px $py $accepted
    [void]$candidateDiag.Add($candDiag)
    if ($accepted) {
      $acceptedOne = $true
      [void]$entries.Add(@{
        el = $item.el; current = $item.current; role = $item.role
        info = $item.info; is_start = [bool]$item.is_start
        is_dropdown = [bool]$item.is_dropdown
        priority = $(if ($item.is_start) { 0 } else { 1 })
        depth = 90; diag = $candDiag; source = $source })
    }
  }
  $diag.candidates = @($candidateDiag)
  $diag.accepted = $entries.Count
  $diag.start_accepted = [bool]($entries | Where-Object { $_.is_start })
  $diag.dropdown_accepted = [bool]($entries |
    Where-Object { $_.is_dropdown })
  $diag.elapsed_ms = [int]$targetedWatch.ElapsedMilliseconds
  if ($entries.Count -gt 0) {
    if ($script:targetedCache.Count -gt 16) {
      $script:targetedCache.Clear()
    }
    $script:targetedCache[$cacheKey] = @{
      at = [DateTime]::UtcNow; entries = $entries; diag = $diag }
  }
  return @{ entries = $entries; diag = $diag }
}

function Invoke-PointAction($params) {
  # v59 percorso primario invisibile: elemento sotto il punto
  # (AutomationElement.FromPoint), pattern UIA come un DOM web.
  # Start/dropdown/SplitButton/MenuItem: ExpandCollapse/Toggle prima
  # di Invoke, stato verificato. Mai SendInput/cursore.
  $px = Safe-Int $params.x; $py = Safe-Int $params.y
  $mode = [string]$params.mode
  if (-not $mode) { $mode = 'left' }
  $forcedPattern = ''
  try { $forcedPattern = ([string]$params.pattern).ToLowerInvariant() } catch {}
  $point = New-Object System.Windows.Point($px, $py)
  $hit = $null
  try { $hit = [System.Windows.Automation.AutomationElement]::FromPoint($point) } catch {}
  # v59: hit vuoto/Pane non chiude la risoluzione: sotto, ricerca
  # targeted subtree tray/finestra indipendente da FromPoint.
  $rawCandidates = New-Object System.Collections.ArrayList
  $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
  $el = $hit
  for ($depth = 0; $depth -lt 7 -and $null -ne $el; $depth++) {
    [void]$rawCandidates.Add($el)
    try { $el = $walker.GetParent($el) } catch { $el = $null }
  }
  $entries = New-Object System.Collections.ArrayList
  $candidateDiag = New-Object System.Collections.ArrayList
  $depth = 0
  foreach ($cand in $rawCandidates) {
    $current = $null
    try { $current = $cand.Current } catch { $depth += 1; continue }
    if (-not $current.IsEnabled) { $depth += 1; continue }
    if ($current.IsPassword) {
      Throw-UiError 'password' 'Campo password sotto il punto: azione diretta rifiutata'
    }
    $role = Get-Role $cand
    $info = Get-PointPatternInfo $cand
    $isStartCand = Test-IsStartElement $current 'shell' $role
    $isDropdown = Test-IsDropdownElement $current $role $info
    $cb = $current.BoundingRectangle
    $diag = @{
      name = Cap-Text ([string]$current.Name) 200; role = $role
      automation_id = Cap-Text ([string]$current.AutomationId) 200
      class_name = Cap-Text ([string]$current.ClassName) 200
      process_id = [int]$current.ProcessId
      native_handle = [int64]$current.NativeWindowHandle
      is_start = [bool]$isStartCand; is_dropdown = [bool]$isDropdown
      patterns = @($info.patterns); state = $info.state
      enabled = [bool]$current.IsEnabled; depth = $depth
      source = 'from-point'; accepted = $true
      distance_px = [Math]::Round((Get-BoundsDistance $cb $px $py), 1)
      bounds = @{ x = Safe-Int $cb.X; y = Safe-Int $cb.Y
        width = Safe-Int $cb.Width; height = Safe-Int $cb.Height } }
    [void]$candidateDiag.Add($diag)
    # Priorita': Start, poi antenato dropdown stateful, poi hit.
    # Eccezione SplitButton: figlio Invoke nella parte principale
    # (sinistra) resta azione predefinita, non espansione.
    $priority = 3
    if ($isStartCand) { $priority = 0 }
    elseif ($isDropdown -and (@($info.patterns) -contains 'ExpandCollapse' -or
        @($info.patterns) -contains 'Toggle')) { $priority = 1 }
    elseif ($depth -eq 0) { $priority = 2 }
    if ($depth -eq 0 -and $role -eq 'Button' -and
        @($info.patterns) -contains 'Invoke' -and
        @($info.patterns) -notcontains 'ExpandCollapse') {
      $width = [double]$cb.Width
      if ($width -gt 0 -and (($px - [double]$cb.X) / $width) -lt 0.62) {
        $priority = 1
      }
    }
    [void]$entries.Add(@{ el = $cand; current = $current; role = $role
      info = $info; is_start = [bool]$isStartCand
      is_dropdown = [bool]$isDropdown; priority = $priority
      depth = $depth; diag = $diag; source = 'from-point' })
    $depth += 1
  }
  $hasStart = [bool]($entries | Where-Object { $_.is_start })
  $hasDropdown = [bool]($entries | Where-Object { $_.is_dropdown })
  $targeted = Find-TargetedPointCandidates $params $px $py $hasStart $hasDropdown
  $targetedDiag = $targeted.diag
  foreach ($targetedEntry in @($targeted.entries)) {
    [void]$entries.Add($targetedEntry)
  }
  foreach ($targetedCand in @($targetedDiag.candidates)) {
    [void]$candidateDiag.Add($targetedCand)
  }
  $ordered = @($entries | Sort-Object @{ Expression = { $_.priority } },
    @{ Expression = { $_.depth } })
  $attempts = New-Object System.Collections.ArrayList
  if ($forcedPattern -eq 'probe') {
    $best = if ($ordered.Count -gt 0) { $ordered[0] } else { $null }
    return @{
      acted = $false; verified = $false; method = 'probe'; mode = $mode
      name = $(if ($best) { Cap-Text ([string]$best.current.Name) 500 } else { '' })
      role = $(if ($best) { $best.role } elseif ($hit) { Get-Role $hit } else { '' })
      automation_id = $(if ($best) { Cap-Text ([string]$best.current.AutomationId) 500 } else { '' })
      class_name = $(if ($best) { Cap-Text ([string]$best.current.ClassName) 200 } else { '' })
      native_handle = $(if ($best) { [int64]$best.current.NativeWindowHandle } else { 0 })
      process_id = $(if ($best) { [int]$best.current.ProcessId } else { 0 })
      is_start = [bool]($candidateDiag | Where-Object { $_.is_start -and $_.accepted })
      is_dropdown = [bool]($candidateDiag | Where-Object { $_.is_dropdown -and $_.accepted })
      patterns = $(if ($best) { @($best.info.patterns) } else { @() })
      state = $(if ($best) { $best.info.state } else { @{} })
      effect_verified = $null
      point = @{ x = $px; y = $py }
      attempts = @('point:probe:ok'); candidates = @($candidateDiag)
      targeted_search = $targetedDiag
      resolution = $(if ($best -and $best.source) { $best.source } else { 'from-point' })
      mouse_used = $false; keyboard_used = $false
      input_mode = 'direct-uia-from-point' }
  }
  foreach ($entry in $ordered) {
    $cand = $entry.el; $current = $entry.current; $role = $entry.role
    $isStartCand = $entry.is_start; $isDropdown = $entry.is_dropdown
    $method = ''; $acted = $false; $focusVerified = $false
    $effectVerified = $null; $stateBefore = $entry.info.state
    $stateAfter = $entry.info.state; $patternOrder = @()
    try {
      if ($mode -eq 'scroll') {
        $pattern = $null
        if ($cand.TryGetCurrentPattern(
            [System.Windows.Automation.ScrollPattern]::Pattern,
            [ref]$pattern)) {
          $dy = Safe-Int $params.delta_y; $dx = Safe-Int $params.delta_x
          $v = [System.Windows.Automation.ScrollAmount]::NoAmount
          $h = [System.Windows.Automation.ScrollAmount]::NoAmount
          if ($dy -gt 0) { $v = [System.Windows.Automation.ScrollAmount]::SmallIncrement }
          elseif ($dy -lt 0) { $v = [System.Windows.Automation.ScrollAmount]::SmallDecrement }
          if ($dx -gt 0) { $h = [System.Windows.Automation.ScrollAmount]::SmallIncrement }
          elseif ($dx -lt 0) { $h = [System.Windows.Automation.ScrollAmount]::SmallDecrement }
          if ($pattern.Current.VerticallyScrollable -or
              $pattern.Current.HorizontallyScrollable) {
            $pattern.Scroll($h, $v); $method = 'scroll'; $acted = $true
            $effectVerified = $true
          }
        }
      } elseif ($mode -in @('left','double','middle')) {
        $bounds0 = $current.BoundingRectangle
        $rightPart = $false
        if ([double]$bounds0.Width -gt 0) {
          $rightPart = ((($px - [double]$bounds0.X) /
            [double]$bounds0.Width) -ge 0.68)
        }
        if ($role -in @('Edit','Document') -and $mode -eq 'left' -and
            -not $forcedPattern) {
          try { $cand.SetFocus() } catch {}
          Start-Sleep -Milliseconds 60
          try { $focusVerified = [bool]$cand.Current.HasKeyboardFocus } catch {}
          $method = 'focus'; $acted = $focusVerified
          $effectVerified = $focusVerified
        } elseif ($role -eq 'ComboBox' -and $mode -eq 'left' -and
            -not $forcedPattern -and -not $rightPart -and
            [string]$entry.info.state['expand_collapse'] -ne 'Expanded') {
          try { $cand.SetFocus() } catch {}
          Start-Sleep -Milliseconds 60
          try { $focusVerified = [bool]$cand.Current.HasKeyboardFocus } catch {}
          $method = 'focus'; $acted = $focusVerified
          $effectVerified = $focusVerified
        }
        if (-not $acted) {
          if ($forcedPattern) { $kinds = @($forcedPattern) }
          elseif ($isStartCand) { $kinds = @('toggle') }
          elseif ($isDropdown -or $role -in @('SplitButton','MenuItem','Menu','ComboBox','TreeItem')) {
            $kinds = @('expand','toggle','legacy','invoke','select')
          } elseif ($role -in @('CheckBox','RadioButton')) {
            $kinds = @('toggle','select','invoke','legacy')
          } else {
            $kinds = @('invoke','toggle','select','expand','legacy')
          }
          $patternOrder = @($kinds)
          foreach ($kind in $kinds) {
            $one = Invoke-PointPatternOnce $cand $kind $role $attempts
            [void]$attempts.Add("point:${kind}:$(if ($one.method) { $one.method } else { 'absent' }):effect=$(if ($null -eq $one.effect_verified) { 'unknown' } else { $one.effect_verified })")
            if (-not $one.acted) { continue }
            $method = $one.method; $acted = $true
            $effectVerified = $one.effect_verified
            $stateBefore = $one.state_before; $stateAfter = $one.state_after
            # Stato osservabile invariato: prossima strategia.
            # Effetto vero o non osservabile: stop, niente doppio.
            if ($effectVerified -ne $false) { break }
            if ($forcedPattern -or $isStartCand) { break }
            $method = ''; $acted = $false
          }
          if (-not $acted -and $method) { $acted = $true }
        }
      }
    } catch {
      [void]$attempts.Add("point:${mode}:error:$($_.Exception.Message)")
      continue
    }
    if ($acted) {
      $bounds = $current.BoundingRectangle
      return @{
        acted = $true
        verified = [bool]($effectVerified -eq $true -or $focusVerified)
        effect_verified = $effectVerified
        method = $method; mode = $mode
        name = Cap-Text ([string]$current.Name) 500; role = $role
        automation_id = Cap-Text ([string]$current.AutomationId) 500
        id = Get-RuntimeId $cand; element_id = Get-RuntimeId $cand
        native_handle = [int64]$current.NativeWindowHandle
        process_id = [int]$current.ProcessId
        bounds = @{ x = Safe-Int $bounds.X; y = Safe-Int $bounds.Y
          width = Safe-Int $bounds.Width; height = Safe-Int $bounds.Height }
        focus_verified = [bool]$focusVerified
        class_name = Cap-Text ([string]$current.ClassName) 200
        is_start = [bool]$isStartCand; is_dropdown = [bool]$isDropdown
        patterns = @($entry.info.patterns)
        pattern_order = @($patternOrder)
        state_before = $stateBefore; state_after = $stateAfter
        point = @{ x = $px; y = $py }
        attempts = @($attempts); candidates = @($candidateDiag)
        targeted_search = $targetedDiag
        resolution = $(if ($entry.source) { $entry.source } else { 'from-point' })
        mouse_used = $false; keyboard_used = $false
        input_mode = 'direct-uia-from-point'
      }
    }
  }
  $hitCurrent = $null
  try { $hitCurrent = $hit.Current } catch {}
  $best = if ($ordered.Count -gt 0) { $ordered[0] } else { $null }
  return @{
    acted = $false; verified = $false; method = 'no-pattern'; mode = $mode
    name = $(if ($best) { Cap-Text ([string]$best.current.Name) 500 } elseif ($hitCurrent) { Cap-Text ([string]$hitCurrent.Name) 500 } else { '' })
    role = $(if ($best) { $best.role } elseif ($hit) { Get-Role $hit } else { '' })
    automation_id = $(if ($best) { Cap-Text ([string]$best.current.AutomationId) 500 } else { '' })
    class_name = $(if ($best) { Cap-Text ([string]$best.current.ClassName) 200 } else { '' })
    process_id = $(if ($best) { [int]$best.current.ProcessId } else { 0 })
    native_handle = $(if ($best) { [int64]$best.current.NativeWindowHandle } else { 0 })
    is_start = [bool]($candidateDiag | Where-Object { $_.is_start -and $_.accepted })
    is_dropdown = [bool]($candidateDiag | Where-Object { $_.is_dropdown -and $_.accepted })
    patterns = $(if ($best) { @($best.info.patterns) } else { @() })
    state = $(if ($best) { $best.info.state } else { @{} })
    effect_verified = $false
    bounds = $(if ($best) { $hb = $best.current.BoundingRectangle
      @{ x = Safe-Int $hb.X; y = Safe-Int $hb.Y
         width = Safe-Int $hb.Width; height = Safe-Int $hb.Height } } else { $null })
    point = @{ x = $px; y = $py }
    attempts = @($attempts); candidates = @($candidateDiag)
    targeted_search = $targetedDiag
    resolution = $(if ($best -and $best.source) { $best.source } else { 'from-point' })
    mouse_used = $false; keyboard_used = $false
    input_mode = 'direct-uia-from-point'
  }
}

function Invoke-Request($request) {
  $op = [string]$request.op
  switch ($op) {
    'ping' { return @{ pong = $true; pid = $PID
      dpi_awareness = $script:dpiAwareness } }
    'tree' { return Get-UiTree $request.params }
    'window_fields' { return Get-WindowFields $request.params }
    'point_action' { return Invoke-PointAction $request.params }
    'invoke' { return Invoke-UiElement $request.params }
    'hover' {
      if ($null -eq $request.params) { $request.params = @{} }
      $request.params | Add-Member -NotePropertyName mode `
        -NotePropertyValue 'hover' -Force
      return Invoke-UiElement $request.params
    }
    'set_value' {
      if ($null -eq $request.params) { $request.params = @{} }
      $request.params | Add-Member -NotePropertyName mode `
        -NotePropertyValue 'set_value' -Force
      return Invoke-UiElement $request.params
    }
    'focus' {
      if ($null -eq $request.params) { $request.params = @{} }
      $request.params | Add-Member -NotePropertyName mode `
        -NotePropertyValue 'focus' -Force
      return Invoke-UiElement $request.params
    }
    'resolve' {
      if ($null -eq $request.params) { $request.params = @{} }
      $request.params | Add-Member -NotePropertyName mode `
        -NotePropertyValue 'resolve' -Force
      return Invoke-UiElement $request.params
    }
    'shutdown' { return @{ shutdown = $true } }
    default { Throw-UiError 'invalid_request' "Operazione UIA sconosciuta: $op" }
  }
}

$oneShot = ($env:MUSE_CONTROL_UIA_ONESHOT -eq '1')
if (-not $oneShot) {
  Send-Response 0 $true @{ pid = $PID; protocol = 1 } $null
}
while ($true) {
  $line = [Console]::In.ReadLine()
  if ($null -eq $line) { break }
  $line = $line.Trim()
  if (-not $line) {
    if ($oneShot) { break } else { continue }
  }
  $requestId = -1
  $script:lastCandidates = @()
  try {
    $request = $line | ConvertFrom-Json
    $requestId = [int]$request.id
    $result = Invoke-Request $request
    Send-Response $requestId $true $result $null
    if ([string]$request.op -eq 'shutdown') { break }
  } catch {
    $message = [string]$_.Exception.Message
    $kind = 'error'
    $separator = $message.IndexOf('|')
    $knownKinds = @('error','not_found','ambiguous','not_enabled',
      'no_pattern','invalid_request','transport','timeout','unavailable',
      'stale_reference','physical_not_armed','password','read_only',
      'verify_failed','empty_scan')
    if ($separator -gt 0 -and $separator -lt 32) {
      $candidateKind = $message.Substring(0, $separator)
      if ($candidateKind -in $knownKinds) {
        $kind = $candidateKind
        $message = $message.Substring($separator + 1)
      }
    }
    Send-Response $requestId $false $null @{
      kind = $kind; message = $message
      candidates = @($script:lastCandidates)
    }
  }
  if ($oneShot) { break }
}
