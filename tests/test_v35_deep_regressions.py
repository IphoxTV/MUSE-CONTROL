#!/usr/bin/env python3
"""Audit profondo v35: mock Windows/Uia/Start/taskbar/WASAPI/DXGI."""
import pathlib, sys, tempfile, time, types
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import agent as agent_mod

PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
AGENT = "\n".join(p.read_text(encoding="utf-8") for p in [*sorted((ROOT / "src").glob("muse_agent_*.py")), ROOT / "src" / "agent.py"])
UIA = (ROOT / "src" / "muse_uia.py").read_text(encoding="utf-8") + (ROOT / "src" / "muse_uia_worker.ps1").read_text(encoding="utf-8-sig")


def make_agent(tmp, **kw):
    cfg = agent_mod.Config(roots=[ROOT], enable_input=True,
                           enable_write=True, enable_scripts=True,
                           enable_clipboard=True, **kw)
    cfg.runtime_dir = pathlib.Path(tmp)
    return agent_mod.LocalAgent(cfg)


def test_first_click_shell_raises_then_clicks_bounds():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp)
        calls = []
        local.raise_taskbar = lambda monitor=None, allow_physical=False: calls.append(
            ("raise", monitor, allow_physical)) or {"taskbar": "raised", "verified": True, "mouse_used": False, "mouse_restored": False, "input_mode": "win32-api"}
        local.click = lambda x, y, button="left", monitor=None: calls.append(
            ("click", x, y, button, monitor)) or {"mouse_used": True, "mouse_restored": True, "user_cursor_before": [1, 2], "user_cursor_after": [1, 2]}
        local._absolute_point = lambda x, y, monitor=None: (1920 + x, -156 + y)
        local._view_bounds = lambda monitor=None: {
            "left": 1920, "top": -156, "width": 1920, "height": 1080}
        local.perform({"action": "set_physical_input", "armed": True,
                       "ttl_seconds": 60, "client_id": "test"})
        result = local.perform({
            "action": "semantic_click", "physical_armed": True,
            "client_id": "test", "name": "Start", "role": "Button",
            "source": "shell", "x": 40, "y": 1040, "monitor": "1"})
        assert calls[0][0] == "raise" and calls[1][0] == "click", calls
        assert calls[1][1:3] == (40, 1040)
        assert result["result"]["semantic_click"]["absolute_x"] == 1960


def test_hover_shell_no_uia_expand_focus():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp)
        calls = []
        local.raise_taskbar = lambda monitor=None, allow_physical=False: calls.append("raise") or {}
        local._mouse_move_absolute = lambda x, y: calls.append(("move", x, y))
        local._find_semantic_element = lambda *a, **k: {
            "name": "Start", "role": "Button", "x": 1920, "y": 900,
            "width": 60, "height": 48, "automation_id": "StartButton"}
        class ExplodingUia:
            def semantic_hover(self, *a, **k):
                raise AssertionError("UIA hover shell non deve partire")
        local.uia_client = ExplodingUia()
        result = local.semantic_hover(
            "Start", "Button", "StartButton", dwell_ms=0,
            x=30, y=924, monitor="1", source="shell",
            allow_physical=True)
        assert result["hovered"] is True
        assert calls[0] == "raise" and calls[1][0] == "move"


def test_alt_tab_scancode_phases_mock_windows():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp)
        sent = []
        local._send_input_windows = lambda events, action="", point=None: \
            sent.append((action, list(events))) or {"inserted": len(events)}
        fake_user32 = types.SimpleNamespace(
            MapVirtualKeyW=lambda vk, mode: {0xA4: 0x38, 0x09: 0x0F}[vk])
        old_windll = getattr(agent_mod.ctypes, "windll", None)
        agent_mod.ctypes.windll = types.SimpleNamespace(user32=fake_user32)
        try:
            local._press_key_windows("alt+tab")
        finally:
            if old_windll is None:
                del agent_mod.ctypes.windll
            else:
                agent_mod.ctypes.windll = old_windll
        flat = [event for _, events in sent for event in events]
        assert flat[0] == ("key", 0, 0x38, 0x0008), flat
        assert ("key", 0, 0x0F, 0x0008) in flat
        assert flat[-1] == ("key", 0, 0x38, 0x0008 | 0x0002)
        assert len(sent) == 4  # v39 Tab down/up fasi separate con dwell


def test_click_dwell_only_bottom_edge_mock():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp)
        sleeps = []
        old_sleep = agent_mod.time.sleep
        agent_mod.time.sleep = lambda s: sleeps.append(s)
        local._send_input_windows = lambda events, action="", point=None: {}
        try:
            local._click_windows(100, 100, "left", False, dwell=0.03)
            local._click_windows(100, 1050, "left", False, dwell=0.22)
        finally:
            agent_mod.time.sleep = old_sleep
        assert sleeps == [0.03, 0.035, 0.22, 0.035]  # v67 down/up dwell


def test_scan_complete_coherence_fixtures():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp)
        local.desktop_files = lambda: []
        local.list_windows = lambda: []
        base = {"supported": True, "elements": [], "windows": [],
                "truncated": False, "hard_truncation_reasons": []}
        fresh = local._present_ui_tree(dict(base), stale=False)
        # _present non inventa complete su scan senza dichiarazione:
        assert fresh["windows_authority"] == "win32-fresh"
        stale = local._present_ui_tree(
            {**base, "complete": True, "scan_complete": True,
             "cache_age_ms": 31000}, stale=True)
        assert stale["complete"] is False
        assert stale["scan_complete"] is False
        assert "31000" in stale["incomplete_reason"] or \
            "stale" in stale["incomplete_reason"]


def test_porta_qui_closed_window_not_carried():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp)
        local.list_windows = lambda: [{
            "title": "Esplora file", "native_handle": 111,
            "x": 0, "y": 0, "width": 800, "height": 600,
            "external": True, "movable": True}]
        merged = local._merge_windows([
            {"title": "Impostazioni", "native_handle": 222,
             "x": 100, "y": 100, "width": 800, "height": 600},
            {"title": "Esplora file", "native_handle": 111,
             "x": 0, "y": 0, "width": 800, "height": 600}])
        handles = [w["native_handle"] for w in merged]
        assert handles == [111], merged


def test_fetch_timeouts_and_merge_complete_flags():
    assert "fetchWithTimeout" in PAGE
    assert "if (appPath || appUri)" in PAGE
    assert "!ui.windows_truncated" in PAGE
    assert "!state.windows_truncated" in PAGE
    assert '"exception": type(exc).__name__' in AGENT


def test_wasapi_dxgi_fixture_honesty():
    from muse_media import AudioMeter
    meter = AudioMeter(min_interval_seconds=0.5, timeout=2)
    meter._cached = {"available": True, "peak": 0.184,
                     "measured_at": time.time()}
    meter._cached_started_at = time.monotonic()
    meter._last_good = meter._cached
    meter._last_good_started_at = meter._cached_started_at
    fresh = meter.read()
    assert fresh.get("peak") == 0.184 or fresh.get("available") is False
    # DXGI: freshness/access-lost dichiarati nel modulo cattura
    capture = (ROOT / "src" / "muse_capture.py").read_text(encoding="utf-8")
    assert "ACCESS_LOST" in capture or "access_lost" in capture.lower()
    assert "LastPresentTime" in capture or "last_present" in capture.lower()


def test_uia_start_custom_static_contracts():
    assert "shellHoverOnly" in UIA
    assert "Get-ChildLabel $item" in UIA
    assert "if (-not $verified -and $actedMethods.Count -eq 0)" in UIA  # v37: mai fallback dopo pattern
    assert "visited -lt 48" in UIA


def test_scan_complete_age_not_stale_oscillation():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp)
        local.desktop_files = lambda: []
        local.list_windows = lambda: []
        base = {"supported": True, "elements": [], "windows": [],
                "truncated": False, "complete": True,
                "scan_complete": True, "stale": True}
        for age, expected in ((1000, False), (3000, False), (31000, False)):  # v38 stale mai complete
            out = local._present_ui_tree(
                {**base, "cache_age_ms": age}, stale=True)
            assert out["complete"] is expected, (age, out)
            if not expected:
                assert out["incomplete_reason"]
    assert "semanticIncompleteReason" in PAGE
    assert "expireSemanticIfOld" in PAGE
    assert "fetchJsonWithTimeout" in PAGE
    assert "carried_over" in PAGE and "element_age_ms" in PAGE


def test_project_dir_file_parent_and_read_folder():
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        cfg = agent_mod.Config(roots=[root], enable_scripts=True)
        cfg.runtime_dir = root / "runtime"
        local = agent_mod.LocalAgent(cfg)
        (root / "README.md").write_text("# x\n", encoding="utf-8")
        path, meta = local._project_dir(str(root / "README.md"))
        assert path == root and meta["resolved_from"] == "file_parent"
        result = local.run_project_command(
            "python_tests", str(root / "README.md"))
        assert result["path"] == str(root)
        try:
            local.read_text(str(root))
            raise AssertionError("cartella letta come file")
        except agent_mod.AgentError as exc:
            assert "cartella" in str(exc) and "README.md" in str(exc)


def test_npm_ancestor_and_search_apps_alias():
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        (root / "package.json").write_text(
            '{"scripts":{"test":"echo ok"}}', encoding="utf-8")
        sub = root / "a" / "b"; sub.mkdir(parents=True)
        diag = agent_mod.LocalAgent._project_tool_diagnosis(
            "npm_test", sub, 0, "", "")
        assert diag is None, diag
    apps = [{"name": "Impostazioni", "path": "",
             "uri": "ms-settings:", "aliases": ["Settings"]}]
    found = agent_mod.LocalAgent.search_apps(apps, "Settings")
    assert found and found[0]["match_kind"] == "alias_exact"
    assert "Get-StartApps" in AGENT and "AppsFolder" in AGENT


def test_editor_snapshot_and_script_precedence_static():
    assert "snapshotAtClick" in PAGE
    assert "changed during read" in PAGE
    assert "canonicalPath" in PAGE
    assert "Running script from path" in PAGE
    assert "Running script from editor file" in PAGE

if __name__ == "__main__":
    _tests = [(name, obj) for name, obj in sorted(globals().items())
              if name.startswith("test_") and callable(obj)]
    for _name, _obj in _tests:
        _obj(); print("ok", _name)
    print(f"{len(_tests)} passed")
