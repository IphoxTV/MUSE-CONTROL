"""Fixture mock v36: fronte Windows UIA/Start/taskbar/input/WASAPI/DXGI.

Nessuna chiamata Windows reale: lock, worker, subprocess, COM vtable
in memoria e Win32 sono mockati. Ogni test fissa un bug reale trovato
in audit (primo clic, Custom pinnate, dedup, scan timeout, AltTab,
Porta qui, COM union/vtable, DPI/coordinate), non un contratto
testuale già coperto dalle regressioni v29-v35.
"""
import ctypes
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import agent as agent_mod  # noqa: E402
import muse_capture as cap  # noqa: E402
import muse_media as media  # noqa: E402
import muse_uia as uia  # noqa: E402

LocalAgent = agent_mod.LocalAgent


def make_agent(**config_kwargs):
    config_kwargs.setdefault("roots", [])
    config_kwargs.setdefault("enable_input", True)
    return LocalAgent(agent_mod.Config(**config_kwargs))


# ---------------------------------------------------------------- dedup

def test_dedup_conflicting_aid_keeps_pinned_custom_and_taskbar_button():
    elements = [
        {"name": "Word", "role": "Custom", "source": "shell",
         "automation_id": "pin-word", "x": 100, "y": 1000,
         "width": 56, "height": 56, "patterns": []},
        {"name": "Word", "role": "Button", "source": "taskbar",
         "automation_id": "taskbar-word", "x": 100, "y": 1000,
         "width": 56, "height": 56, "patterns": ["Invoke"]},
    ]
    deduped, removed = LocalAgent._dedup_semantic_elements(elements)
    assert removed == 0 and len(deduped) == 2
    assert [e["automation_id"] for e in deduped] == [
        "pin-word", "taskbar-word"]


def test_dedup_conflicting_native_handles_not_merged():
    elements = [
        {"name": "App", "role": "Button", "native_handle": 111,
         "x": 0, "y": 0, "width": 40, "height": 40},
        {"name": "App", "role": "Button", "native_handle": 222,
         "x": 0, "y": 0, "width": 40, "height": 40},
    ]
    deduped, removed = LocalAgent._dedup_semantic_elements(elements)
    assert removed == 0 and len(deduped) == 2


def test_dedup_preserves_scan_order_and_unions_patterns_sources():
    elements = [
        {"name": "Zeta", "role": "Custom", "source": "shell",
         "x": 0, "y": 0, "width": 50, "height": 50, "patterns": []},
        {"name": "Alfa", "role": "Button", "source": "shell",
         "x": 100, "y": 0, "width": 50, "height": 50,
         "patterns": ["Invoke"]},
        {"name": "Zeta", "role": "Custom", "source": "menu",
         "x": 2, "y": 1, "width": 50, "height": 50,
         "patterns": ["LegacyIAccessible"]},
    ]
    deduped, removed = LocalAgent._dedup_semantic_elements(elements)
    assert removed == 1
    # Ordine menu/pinnate, non riordino per ruolo.
    assert [e["name"] for e in deduped] == ["Zeta", "Alfa"]
    assert deduped[0]["patterns"] == ["LegacyIAccessible"]
    assert set(deduped[0]["sources"]) == {"shell", "menu"}
    assert deduped[0]["duplicate_count"] == 1


def test_dedup_upgrades_disabled_offscreen_copy_in_place():
    elements = [
        {"name": "18:10", "role": "Text", "source": "shell",
         "x": 1800, "y": 1040, "width": 80, "height": 40,
         "enabled": False, "offscreen": True, "patterns": []},
        {"name": "18:10", "role": "Button", "source": "taskbar",
         "automation_id": "clock", "x": 1800, "y": 1040,
         "width": 80, "height": 40, "enabled": True,
         "offscreen": False, "patterns": ["Invoke"],
         "duplicate_count": 2},
    ]
    deduped, removed = LocalAgent._dedup_semantic_elements(elements)
    assert removed == 1 and len(deduped) == 1
    kept = deduped[0]
    assert kept["role"] == "Button" and kept["enabled"] is True
    assert kept["offscreen"] is False
    assert kept["automation_id"] == "clock"
    # Aritmetica v31: 0 + 1 + duplicate_count della copia (2).
    assert kept["duplicate_count"] == 3


def test_dedup_malformed_bounds_do_not_crash():
    elements = [
        {"name": "Rotto", "role": "Button", "x": "bad", "y": None,
         "width": "40", "height": 40.9},
        {"name": "Rotto", "role": "Button", "x": 0, "y": 0,
         "width": 40, "height": 40},
        {"name": "NaN", "role": "Button", "x": float("nan"),
         "y": float("inf"), "width": 10, "height": 10},
    ]
    deduped, _removed = LocalAgent._dedup_semantic_elements(elements)
    assert deduped  # nessuna eccezione, elementi conservati


# ------------------------------------------------------------- Start

def test_start_candidate_rejects_restart_and_foreground_namesake():
    is_start = LocalAgent._is_start_candidate
    assert is_start("Riavvia", "RestartButton") is False
    assert is_start("Start", "", "foreground") is False
    assert is_start("Start", "StartGameButton", "foreground") is False
    assert is_start("Start", "", "shell") is True
    assert is_start("Avvio", "", "taskbar") is True
    assert is_start("Start", "StartButton", "foreground") is True
    assert is_start("", "Shell.StartButton") is True


# ---------------------------------------------------------- primo clic

def test_semantic_click_declares_taskbar_raise_failure():
    agent = make_agent()
    agent.set_physical_input(True, ttl_seconds=60, client_id="test")
    agent.raise_taskbar = mock.Mock(
        side_effect=RuntimeError("shell irraggiungibile"))
    agent.click = mock.Mock(return_value={"mouse_used": True,
        "mouse_restored": True, "user_cursor_before": [1, 2],
        "user_cursor_after": [1, 2]})
    agent._absolute_point = mock.Mock(return_value=(10, 20))
    agent._view_bounds = mock.Mock(return_value={})
    agent._region_for_monitor = mock.Mock(return_value=None)
    agent._capture_region_payload = mock.Mock(return_value={})
    result = agent._perform_once({
        "action": "semantic_click", "physical_armed": True,
        "client_id": "test", "x": 5, "y": 6,
        "name": "Word", "role": "Button", "source": "taskbar",
        "monitor": agent.config.monitor,
    })
    declared = result["result"]["semantic_click"]["taskbar_raise"]
    assert declared["taskbar"] == "raise_failed"
    assert declared["verified"] is False
    assert "shell irraggiungibile" in declared["error"]
    agent.click.assert_called_once()


def test_worker_coordinate_click_dwells_before_down():
    script = uia._WORKER_SCRIPT
    assert "ClickAt(int x, int y, int dwellMs)" in script
    # Move, dwell, poi down/up: il primo clic non viene consumato
    # dall'auto-hide che si alza.
    move = script.index("move[0].mi.dwFlags = 0x0001 | ABS")
    dwell = script.index("Thread.Sleep(Math.Min(500, dwellMs))")
    down = script.index("inputs[0].mi.dwFlags = 0x0002 | ABS")
    assert move < dwell < down
    # Fallback shell/Start: dwell lungo dichiarato al call site.
    assert "Invoke-CoordinateClick $target $current $params 220" in script


def test_raise_taskbar_never_overwrites_appbar_state():
    import inspect
    body = inspect.getsource(LocalAgent.raise_taskbar)
    # ABM_SETSTATE con ABS_ALWAYSONTOP spegneva l'auto-hide utente.
    assert "SHAppBarMessage(10" not in body
    assert "APPBARDATA" not in body


# ------------------------------------------------------ Custom pinnate

def test_shell_custom_pinned_zero_bounds_renders_in_list():
    item = {"name": "Word", "role": "Custom", "source": "shell",
            "automation_id": "", "x": 0, "y": 0, "width": 0,
            "height": 0, "offscreen": True, "patterns": []}
    assert uia._is_actionable(item) is True
    assessment = uia._render_assessment(item)
    assert assessment["render_mode"] == "list"
    assert "custom_without_aid_identity_weak" in \
        assessment["render_warnings"]


def test_worker_child_enumeration_is_bounded():
    script = uia._WORKER_SCRIPT
    # Un nodo con migliaia di fratelli non deve costare un walk
    # cross-process illimitato dentro un peek di label pinnata.
    assert "$kids.Count -lt 64" in script
    assert "$children.Count -lt 256" in script
    # Superfici shell classificate ma prima mai camminate.
    for surface in ("WidgetBoard", "SearchMenuExperienceHost"):
        assert script.count(surface) >= 3


# -------------------------------------------------------- scan timeout

def test_uia_invoke_lock_timeout_is_bounded_and_not_ambiguous():
    client = uia.UIAClient(is_windows=True)
    client._op_lock.acquire()
    started = time.monotonic()
    try:
        try:
            client.invoke("Word", "Custom", timeout=0.3)
            raise AssertionError("invoke doveva andare in timeout")
        except uia.UIATimeoutError as exc:
            assert exc.ambiguous_action is False
    finally:
        client._op_lock.release()
    assert time.monotonic() - started < 5.0


def test_uia_tree_lock_timeout_respects_total_deadline():
    client = uia.UIAClient(is_windows=True)
    client._op_lock.acquire()
    started = time.monotonic()
    try:
        result = client.tree(force_refresh=True, timeout=0.4)
    finally:
        client._op_lock.release()
    assert time.monotonic() - started < 5.0
    assert result["scan_complete"] is False
    assert result["error_kind"] == "timeout"


def test_uia_tree_invalidated_during_scan_not_cached_fresh():
    client = uia.UIAClient(is_windows=True)
    fresh = {"supported": True, "platform": "Windows", "elements": [],
             "focused": None, "windows": [], "diagnostics": {},
             "raw_count": 0, "element_count": 0,
             "duplicates_removed": 0, "truncated": False,
             "is_partial": False, "scan_complete": True}

    def fetch(_timeout, _budget_ms=None):
        # Un invoke invalida la cache mentre lo scan è in volo.
        client.invalidate_cache()
        return dict(fresh), "worker"

    client._fetch_tree = fetch
    result = client.tree(force_refresh=True, timeout=5.0)
    assert result["invalidated_during_scan"] is True
    assert result["scan_complete"] is False
    assert result["stale"] is True
    cached = client._cached_tree()
    assert cached is None or cached[0].get("stale") is True


def test_capture_expired_deadline_does_not_send_to_worker():
    service = cap.CaptureService(timeout_s=0.3)
    service._ask_worker = mock.Mock(
        side_effect=AssertionError("worker non deve essere chiamato"))
    service._lock.acquire()
    outcome = {}

    def run():
        try:
            service.capture_request(cap.CaptureRequest())
            outcome["result"] = "ok"
        except Exception as exc:  # noqa: BLE001 - dichiarato sotto
            outcome["error"] = exc

    thread = threading.Thread(target=run)
    thread.start()
    time.sleep(0.5)  # deadline scaduta in coda sul lock
    service._lock.release()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert isinstance(outcome.get("error"), cap.CaptureTimeout)
    service._ask_worker.assert_not_called()


def test_audio_peak_and_metadata_share_one_deadline():
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command[-1], kwargs["timeout"]))
        if command[-1] == "peak":
            time.sleep(0.25)
            return SimpleNamespace(
                stdout='{"peak": 0.5}\n', stderr="stage=get_peak\n",
                returncode=0)
        return SimpleNamespace(
            stdout='{"device_name": "Speakers", "channels": 2,'
                   ' "metadata_ok": true, "metadata_errors": []}\n',
            stderr="", returncode=0)

    with mock.patch.object(media.platform, "system",
                           return_value="Windows"), \
            mock.patch.object(media, "_temp_script_file",
                              return_value=Path("audio.py")), \
            mock.patch.object(media.subprocess, "run", fake_run):
        result = media.audio_level(timeout=2.0)
    assert result["peak"] == 0.5
    # Budget totale 2 s: il metadata riceve solo il residuo.
    assert calls[0][1] <= 2.0
    assert calls[1][1] < calls[0][1]
    assert calls[1][1] <= 1.85


# ---------------------------------------------------------------- AltTab

def _press_key_agent():
    agent = make_agent()
    sends = []
    agent._send_input_windows = lambda events, action=None, **kw: \
        sends.append((action, list(events)))
    user32 = SimpleNamespace(
        MapVirtualKeyW=lambda vk, mode: {0xA4: 0x38, 0xA5: 0x38,
                                         0xA0: 0x2A, 0x09: 0x0F}[vk])
    return agent, sends, user32


def test_alt_shift_tab_uses_scancodes_in_separate_phases():
    agent, sends, user32 = _press_key_agent()
    with mock.patch.object(agent_mod.ctypes, "windll",
                           SimpleNamespace(user32=user32), create=True), \
            mock.patch.object(agent_mod.time, "sleep", lambda *_: None):
        agent._press_key_windows("alt+shift+tab")
    assert len(sends) == 4  # v39 Tab down/up separati
    down_events = sends[0][1]
    # Alt e Shift in scan code, non VK.
    assert all(event[1] == 0 and event[3] & 0x0008
               for event in down_events)
    tab_events = sends[1][1]
    assert tab_events[0][2] == 0x0F and tab_events[0][3] & 0x0008
    up_events = sends[3][1]
    assert all(event[3] & 0x0002 for event in up_events)


def test_modifier_aliases_and_release_on_main_key_failure():
    agent, sends, user32 = _press_key_agent()
    original = agent._send_input_windows

    def failing(events, action=None, **kw):
        original(events, action=action, **kw)
        if action == "key-lalt+tab-down":
            raise RuntimeError("SendInput parziale")

    agent._send_input_windows = failing
    with mock.patch.object(agent_mod.ctypes, "windll",
                           SimpleNamespace(user32=user32), create=True), \
            mock.patch.object(agent_mod.time, "sleep", lambda *_: None):
        try:
            agent._press_key_windows("lalt+tab")
            raise AssertionError("doveva propagare l'errore")
        except RuntimeError:
            pass
    # Alt rilasciato nonostante il fallimento del tasto principale.
    assert sends[-1][0] == "key-lalt+tab-modifiers-up"
    assert sends[-1][1][0][3] & 0x0002


def test_stream_alt_tab_scancodes_and_release_consistent():
    agent = make_agent()
    sends = []
    agent._send_input_windows = lambda events, action=None, **kw: \
        sends.append((action, list(events)))
    user32 = SimpleNamespace(
        MapVirtualKeyW=lambda vk, mode: {0xA4: 0x38, 0x09: 0x0F}[vk])
    with mock.patch.object(agent_mod.platform, "system",
                           return_value="Windows"), \
            mock.patch.object(agent_mod.ctypes, "windll",
                              SimpleNamespace(user32=user32),
                              create=True):
        agent.key_button("alt", "AltLeft", True, _internal=True)
        agent.key_button("tab", "Tab", True, _internal=True)
        agent.key_button("tab", "Tab", False, _internal=True)
        released = agent.release_all_input()
    alt_down = sends[0][1][0]
    tab_down = sends[1][1][0]
    assert alt_down[1] == 0 and alt_down[2] == 0x38
    assert alt_down[3] & 0x0008
    assert tab_down[1] == 0 and tab_down[2] == 0x0F
    assert released["complete"] is True
    alt_up = sends[-1][1][0]
    assert alt_up[2] == 0x38 and alt_up[3] & 0x0008
    assert alt_up[3] & 0x0002


def test_win_input_union_members_and_wheel_masking():
    mouse = agent_mod._win_mouse_input(10, 20, -120, 0x0800)
    assert mouse.type == 0
    assert mouse.union.mi.dx == 10 and mouse.union.mi.dy == 20
    assert mouse.union.mi.mouseData == (-120) & 0xFFFFFFFF
    key = agent_mod._win_key_input(0, 0x38, 0x0008)
    assert key.type == 1
    assert key.union.ki.wVk == 0 and key.union.ki.wScan == 0x38
    assert key.union.ki.dwFlags & 0x0008
    extended = agent_mod._win_key_input(0x2E, 0, 0)
    assert extended.union.ki.dwFlags & 0x0001  # Delete extended


# ------------------------------------------------------------- Porta qui

def test_merge_windows_keeps_two_handleless_local_windows():
    agent = make_agent()
    agent.list_windows = lambda: [
        {"title": "Uno", "class_name": "App", "native_handle": 0,
         "x": 0, "y": 0, "width": 800, "height": 600},
        {"title": "Due", "class_name": "App", "native_handle": 0,
         "x": 900, "y": 0, "width": 800, "height": 600},
    ]
    merged = agent._merge_windows([])
    assert [w["title"] for w in merged] == ["Due", "Uno"] or \
        sorted(w["title"] for w in merged) == ["Due", "Uno"]


def test_annotate_duplicate_upgrade_recomputes_porta_qui():
    windows = [
        {"title": "", "class_name": "Windows.UI.Core.CoreWindow",
         "native_handle": 4242, "x": 0, "y": 0, "width": 0,
         "height": 0},
        {"title": "Start", "class_name": "Windows.UI.Core.CoreWindow",
         "process_name": "StartMenuExperienceHost.exe",
         "native_handle": 4242, "x": 0, "y": 400, "width": 600,
         "height": 600},
    ]
    annotated = uia.annotate_windows(windows)
    assert len(annotated) == 1
    win = annotated[0]
    assert win["title"] == "Start"
    assert win["is_shell"] is True
    assert win["movable"] is False
    assert win["porta_qui_candidate"] is False
    assert win["bounds_valid"] is True


def test_move_window_refuses_shell_surface():
    agent = make_agent()
    agent.normalize_monitor = lambda monitor=None: "1"
    agent.monitor_bounds = lambda selected: {
        "left": 0, "top": 0, "width": 1920, "height": 1080}
    agent._process_name_for_pid = staticmethod(
        lambda pid: "StartMenuExperienceHost.exe")

    def get_class(hwnd, buffer, size):
        buffer.value = "Windows.UI.Core.CoreWindow"
        return len(buffer.value)

    def get_text(hwnd, buffer, size):
        buffer.value = "Start"
        return len(buffer.value)

    user32 = SimpleNamespace(
        IsWindow=lambda hwnd: True,
        GetAncestor=lambda hwnd, flag: hwnd,
        GetClassNameW=get_class,
        GetWindowTextW=get_text,
        GetWindowThreadProcessId=lambda hwnd, ref: 1,
        SetWindowPos=mock.Mock(return_value=True),
    )
    with mock.patch.object(agent_mod.platform, "system",
                           return_value="Windows"), \
            mock.patch.object(agent_mod.ctypes, "windll",
                              SimpleNamespace(user32=user32),
                              create=True):
        try:
            agent.move_window_to_monitor(4242, "1")
            raise AssertionError("move shell doveva essere rifiutato")
        except agent_mod.AgentError as exc:
            assert exc.status == 409
    user32.SetWindowPos.assert_not_called()


def test_shell_or_control_classification():
    classify = LocalAgent._is_shell_or_control_window
    assert classify("Shell_TrayWnd", "explorer.exe") is True
    assert classify("Windows.UI.Core.CoreWindow",
                    "StartMenuExperienceHost.exe") is True
    assert classify("Chrome_WidgetWin_1", "brave.exe") is False  # v43 Brave ordinario
    assert classify("Chrome_WidgetWin_1", "code.exe",
                    "MUSE//CONTROL") is True
    assert classify("Chrome_WidgetWin_1", "code.exe", "Progetto") is False


# ------------------------------------------------------------ COM/DXGI

class _FakeCom:
    """Oggetto COM finto: vtable in memoria, slot -> callback Python."""

    def __init__(self, slots=32):
        self.calls = []
        self._callbacks = []
        self.vtable = (ctypes.c_void_p * slots)()
        self._obj = ctypes.c_void_p(ctypes.addressof(self.vtable))
        self.ptr = ctypes.addressof(self._obj)
        self.set_slot(2, ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p),
                      lambda this: self.calls.append(("release", this)) or 0)

    def set_slot(self, index, proto, impl):
        callback = proto(impl)
        self._callbacks.append(callback)
        self.vtable[index] = ctypes.cast(callback, ctypes.c_void_p).value
        return callback


def _winfunctype_shim():
    return mock.patch.object(
        ctypes, "WINFUNCTYPE",
        lambda restype, *args, **kw: ctypes.CFUNCTYPE(restype, *args),
        create=True)


def test_com_vtable_call_release_and_query_interface_failure():
    fake = _FakeCom()
    other = _FakeCom()

    def query(this, iid, out):
        fake.calls.append(("qi", this))
        # Out valorizzato nonostante l'errore: va rilasciato.
        ctypes.cast(out, ctypes.POINTER(ctypes.c_void_p)).contents.value = \
            other.ptr
        return -2147467262  # E_NOINTERFACE

    fake.set_slot(
        0, ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p,
                            ctypes.c_void_p, ctypes.c_void_p), query)
    fake.set_slot(
        8, ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p,
                            ctypes.c_uint32),
        lambda this, value: fake.calls.append(("slot8", value)) or 0)
    with _winfunctype_shim():
        assert cap._com_call(fake.ptr, 8, [ctypes.c_uint32], 42) == 0
        try:
            cap._com_query_interface(fake.ptr, cap.IID_IDXGI_OUTPUT1)
            raise AssertionError("QI doveva fallire")
        except cap.CaptureError:
            pass
        cap._com_release(fake.ptr)
        cap._com_release(None)
    assert ("slot8", 42) in fake.calls
    # Release dell'out su QI fallita + release esplicita.
    assert any(name == "release" for name, _ in other.calls)
    assert any(name == "release" for name, _ in fake.calls)


def test_guid_parse_rejects_short_tail():
    guid = cap._GUID.parse(cap.IID_IDXGI_FACTORY1)
    assert ctypes.sizeof(guid) == 16
    for bad in ("770aae78-f26f-4dba-a829-253c83d1",
                "770aae78-f26f-4dba-a829",
                "zz0aae78-f26f-4dba-a829-253c83d1b387"):
        try:
            cap._GUID.parse(bad)
            raise AssertionError(f"GUID accettato: {bad}")
        except ValueError:
            pass


def test_dxgi_vtable_indices_and_struct_layout():
    assert cap.VTABLE["duplication_get_frame_dirty_rects"] == 9
    assert cap.VTABLE["duplication_acquire_next_frame"] == 8
    assert cap.VTABLE["duplication_release_frame"] == 14
    assert cap.VTABLE["context_copy_resource"] == 47
    assert ctypes.sizeof(cap._DXGI_OUTPUT_DESC) == 96
    assert ctypes.sizeof(cap._DXGI_OUTDUPL_FRAME_INFO) == 48
    assert cap._DXGI_OUTDUPL_FRAME_INFO.pointer_position.offset == 28
    assert cap._DXGI_OUTDUPL_FRAME_INFO.total_metadata_buffer_size.offset == 40
    assert ctypes.sizeof(cap._D3D11_TEXTURE2D_DESC) == 44


def _dxgi_session(acquire_impl, cache=b"cached-frame"):
    session = object.__new__(cap._DxgiSession)
    session.monitor = SimpleNamespace(
        device_name="\\\\.\\DISPLAY1", number=1, left=0, top=0,
        width=1920, height=1080)
    session._device = 1
    session._context = 1
    session._cache = cache
    session._cache_at = time.monotonic() - 1.0
    session._cache_verified_at = session._cache_at
    session._last_protected = False
    session._content_version = 3
    session.output_match = "device_name"
    fake = _FakeCom()
    fake.set_slot(
        cap.VTABLE["duplication_acquire_next_frame"],
        ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p,
                         ctypes.c_uint32, ctypes.c_void_p,
                         ctypes.c_void_p),
        acquire_impl)
    fake.set_slot(
        cap.VTABLE["duplication_release_frame"],
        ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p),
        lambda this: fake.calls.append(("release_frame", this)) or 0)
    session._duplication = fake.ptr
    return session, fake


def test_dxgi_timeout_serves_declared_cache():
    def acquire(this, wait_ms, info, resource):
        return cap.DXGI_ERROR_WAIT_TIMEOUT - (1 << 32)

    session, _fake = _dxgi_session(acquire)
    with _winfunctype_shim():
        data, meta = session.acquire(50)
    assert data == b"cached-frame"
    assert meta["frame_cached"] is True
    assert meta["frame_age_ms"] >= 900


def test_dxgi_access_lost_raises_typed():
    def acquire(this, wait_ms, info, resource):
        return cap.DXGI_ERROR_ACCESS_LOST - (1 << 32)

    session, _fake = _dxgi_session(acquire)
    with _winfunctype_shim():
        try:
            session.acquire(50)
            raise AssertionError("access lost doveva sollevare")
        except cap._DxgiAccessLost:
            pass


def test_dxgi_pointer_only_frame_is_not_fresh():
    resource_obj = _FakeCom()

    def acquire(this, wait_ms, info, resource):
        frame = ctypes.cast(
            info, ctypes.POINTER(cap._DXGI_OUTDUPL_FRAME_INFO)).contents
        frame.accumulated_frames = 0
        frame.last_present_time = 0
        ctypes.cast(resource, ctypes.POINTER(ctypes.c_void_p)) \
            .contents.value = resource_obj.ptr
        return 0

    session, fake = _dxgi_session(acquire)
    with _winfunctype_shim():
        data, meta = session.acquire(50)
    assert data == b"cached-frame"
    assert meta["frame_cached"] is True
    assert session._content_version == 3  # nessun frame fresco
    assert any(name == "release_frame" for name, _ in fake.calls)
    assert any(name == "release" for name, _ in resource_obj.calls)


# --------------------------------------------------------------- WASAPI

def test_wasapi_script_vtable_indices_and_failure_releases():
    script = media._AUDIO_CTYPES_SCRIPT
    # Indici COM WASAPI: enumerator 4, device activate 3 / store 4 /
    # id 5 / state 6, meter peak 3 / channels-peak 4 / count 6,
    # volume scalar 9 / mute 15, property store get-value 5.
    for fragment in ("call(enumerator, 4,", "call(device, 3,",
                     "call(device, 4,", "call(device, 5,",
                     "call(device, 6,", "call(meter, 3,",
                     "call(meter, 4,", "call(meter, 6,",
                     "call(volume, 9,", "call(volume, 15,",
                     "call(store, 5,"):
        assert fragment in script, fragment
    # Release/free anche sugli out-param valorizzati in failure.
    assert "release(enumerator)\n        raise OSError" in script
    assert "release(device)\n            raise OSError" in script
    assert "release(iface)\n        raise OSError" in script


def test_wasapi_peak_fixture_with_fake_com():
    enumerator = _FakeCom()
    device = _FakeCom()
    meter = _FakeCom()

    def get_default(this, flow, role, out):
        ctypes.cast(out, ctypes.POINTER(ctypes.c_void_p)).contents.value = \
            device.ptr
        return 0

    def activate(this, iid, ctx, params, out):
        ctypes.cast(out, ctypes.POINTER(ctypes.c_void_p)).contents.value = \
            meter.ptr
        return 0

    def get_peak(this, out):
        ctypes.cast(out, ctypes.POINTER(ctypes.c_float)).contents.value = \
            0.42
        return 0

    enumerator.set_slot(
        4, ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p,
                            ctypes.c_int32, ctypes.c_int32,
                            ctypes.c_void_p), get_default)
    device.set_slot(
        3, ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p,
                            ctypes.c_void_p, ctypes.c_uint32,
                            ctypes.c_void_p, ctypes.c_void_p), activate)
    meter.set_slot(
        3, ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p,
                            ctypes.c_void_p), get_peak)

    class FakeOle32:
        CoInitializeEx = staticmethod(lambda *a: 0)
        CoUninitialize = staticmethod(lambda: None)
        CoTaskMemFree = staticmethod(lambda ptr: None)
        PropVariantClear = staticmethod(lambda ptr: 0)

        @staticmethod
        def CoCreateInstance(clsid, outer, ctx, iid, out):
            ctypes.cast(out, ctypes.POINTER(ctypes.c_void_p)) \
                .contents.value = enumerator.ptr
            return 0

    emitted = []
    namespace = {"__name__": "audio_fixture"}
    fake_windll = SimpleNamespace(ole32=FakeOle32)
    with mock.patch.object(ctypes, "windll", fake_windll, create=True), \
            _winfunctype_shim():
        exec(compile(media._AUDIO_CTYPES_SCRIPT, "audio.py", "exec"),
             namespace)
        namespace["emit"] = emitted.append
        assert namespace["run_peak"]() == 0
    assert emitted and abs(emitted[0]["peak"] - 0.42) < 1e-6
    for fake in (enumerator, device, meter):
        assert any(name == "release" for name, _ in fake.calls)


# -------------------------------------------------------- DPI/coordinate

def test_virtual_desk_normalization_negative_origin_and_edges():
    normalize = LocalAgent._normalize_virtual_desk
    # Monitor secondario a sinistra: origine virtuale negativa.
    assert normalize(-1920, 0, -1920, 0, 3840, 1080) == (0, 0)
    assert normalize(1919, 1079, -1920, 0, 3840, 1080) == (65535, 65535)
    cx, cy = normalize(0, 540, -1920, 0, 3840, 1080)
    assert 32000 < cx < 33500 and 32000 < cy < 33500
    # Fuori range: clamp, mai overflow SendInput.
    assert normalize(-9999, 9999, -1920, 0, 3840, 1080) == (0, 65535)
    # Virtual screen degenere 1px: niente divisione per zero.
    assert normalize(5, 5, 5, 5, 1, 1) == (0, 0)


def test_dpi_awareness_false_return_not_declared_system():
    agent = make_agent()
    user32 = SimpleNamespace(
        SetProcessDpiAwarenessContext=lambda value: False,
        SetProcessDPIAware=lambda: False)
    agent._dpi_awareness = "unset"
    with mock.patch.object(agent_mod.platform, "system",
                           return_value="Windows"), \
            mock.patch.object(agent_mod.ctypes, "windll",
                              SimpleNamespace(user32=user32),
                              create=True):
        agent._ensure_dpi_awareness()
    assert agent._dpi_awareness == "rejected"


def test_frame_workers_try_per_monitor_v2_first():
    import inspect
    source = inspect.getsource(agent_mod)
    assert source.count("SetProcessDpiAwarenessContext([IntPtr](-4))") >= 2
    assert "dpi_awareness=$dpiAwareness" in source


def test_absolute_point_crop_origin_vs_monitor_bounds():
    agent = make_agent()
    agent.monitor_bounds = lambda selected: {
        "left": -1920, "top": 0, "width": 1920, "height": 1080}
    agent._region_for_monitor = lambda selected: SimpleNamespace(
        x=-1000, y=200, width=800, height=600)
    # Vista crop: origine = regione; Porta qui/taskbar: monitor intero.
    assert agent._absolute_point(10, 20, "1") == (-990, 220)
    assert agent.monitor_bounds("1")["left"] == -1920

if __name__ == "__main__":
    _tests = [(name, obj) for name, obj in sorted(globals().items())
              if name.startswith("test_") and callable(obj)]
    for _name, _obj in _tests:
        _obj(); print("ok", _name)
    print(f"{len(_tests)} passed")
