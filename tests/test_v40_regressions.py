#!/usr/bin/env python3
"""Regressioni v40: batteria v39 (mouse utente, UIA 0/0, Porta qui,
campo API, context menu workspace, output/editor/sync/Git/Test)."""
from __future__ import annotations

import pathlib
import sys
import tempfile
from pathlib import Path
import time
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import agent  # noqa: E402
import muse_uia as uia  # noqa: E402
from muse_agent_common import (  # noqa: E402
    canonical_window_key, normalize_process_name, parse_window_key)

PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
AGENT = "\n".join(
    p.read_text(encoding="utf-8")
    for p in [*sorted((ROOT / "src").glob("muse_agent_*.py")), ROOT / "src" / "agent.py"])
UIA = (ROOT / "src" / "muse_uia.py").read_text(encoding="utf-8") + (ROOT / "src" / "muse_uia_worker.ps1").read_text(encoding="utf-8-sig")
README = (ROOT / "README.md").read_text(encoding="utf-8")


def make_agent(tmp, **kw):
    cfg = agent.Config(
        roots=[pathlib.Path(tmp)],
        runtime_dir=pathlib.Path(tmp) / "runtime",
        token="x" * 40, enable_input=True, enable_write=True,
        enable_scripts=True, enable_clipboard=True, **kw)
    return agent.LocalAgent(cfg)


def expect_physical_not_armed(fn):
    try:
        fn()
    except agent.AgentError as exc:
        assert exc.status == 403, exc
        assert (exc.details or {}).get("kind") == "physical_not_armed", exc.details
        assert (exc.details or {}).get("mouse_used") is False
        return exc
    raise AssertionError("doveva rifiutare physical_not_armed")


def test_version_and_indicator():
    assert agent.APP_VERSION == "v76"
    assert "PAGE_VERSION = 'v76'" in PAGE
    assert "CONTRACT_VERSION = 'v76.1'" in PAGE
    assert "Physical input: DISARMED" in PAGE
    assert "mouse utente protetto" in PAGE
    assert "wsPhysicalToggle" in PAGE
    assert "set_physical_input" in PAGE
    assert "v76" in README


def test_physical_default_disarmed_and_gate():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp)
        state = local.physical_input_state()
        assert state["physical_armed"] is False
        assert state["input_armed"] is False
        assert state["physical_default"] == "semantic-api"
        assert "DISARMED" in state["indicator"]
        for payload in (
                {"action": "click", "x": 1, "y": 2},
                {"action": "type", "text": "x", "type_source": "keyboard", "target_identity": {"native_handle": 4242, "process_name": "notepad.exe", "title": "appunti.txt", "window_key": "hwnd:4242"}},
                {"action": "key", "key": "enter", "target_identity": {"native_handle": 4242, "process_name": "notepad.exe", "title": "appunti.txt", "window_key": "hwnd:4242"}},
                {"action": "mouse_move", "x": 1, "y": 2},
                {"action": "scroll", "delta_y": 120, "x": 1, "y": 2},
                {"action": "context_menu", "x": 1, "y": 2},
                {"action": "semantic_click", "x": 1, "y": 2},
                {"action": "sequence", "steps": [
                    {"action": "heartbeat"},
                    {"action": "click", "x": 1, "y": 2}]},
        ):
            expect_physical_not_armed(lambda p=payload: local.perform(p))
        # release_all resta sempre consentito (sicurezza).
        assert local.perform({"action": "release_all"})["ok"]


def test_physical_arm_ttl_client_and_disarm():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp)
        out = local.perform({
            "action": "set_physical_input", "armed": True,
            "ttl_seconds": 60, "client_id": "client-a"})["result"]
        assert out["physical_armed"] is True and out["verified"] is True
        assert out["mouse_used"] is False and out["keyboard_used"] is False
        assert local._physical_allowed(
            {"physical_armed": True, "client_id": "client-a"})
        # v76: same authenticated session, another tab/client id
        # shares ARMED state (refresh/multi-tab recovery).
        assert local._physical_allowed(
            {"physical_armed": True, "client_id": "client-b"})
        assert not local._physical_allowed({"client_id": "client-a"})
        # v67: nessuna scadenza anche per task lunghe.
        local._physical_expires_at = time.monotonic() - 1
        assert local.physical_input_state()["physical_armed"] is True
        out = local.perform({"action": "set_physical_input",
                             "armed": False})["result"]
        assert out["physical_armed"] is False


def test_page_pointer_hover_no_physical_move():
    hover = PAGE.split("function noteSemanticHover", 1)[1].split(
        "function noteSemanticHoverLeave", 1)[0]
    assert "pendingMove" not in hover and "flushMove" not in hover
    assert "moveMuseCursor(center, label)" in hover
    pointer = PAGE.split("stage.addEventListener('pointermove'", 1)[1].split(
        "function endPointer", 1)[0]
    assert "physicalArmed && dragging" in pointer
    assert "shellCoordinateFirst" not in PAGE
    assert "if (!physicalArmed" in PAGE
    assert "suppressSemanticClickOnce" in PAGE
    assert "Alt+clic overlay: seleziona soltanto" in PAGE


def test_cursor_restore_context_manager():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp)
        pos = [(10, 20)]
        local._get_user_cursor = lambda: pos[-1]
        local._set_user_cursor = lambda point: pos.append(point) or True
        with local._preserve_user_cursor("click") as info:
            pos.append((300, 400))
        assert pos[-1] == (10, 20)
        assert info["mouse_used"] is True
        assert info["mouse_restored"] is True
        assert info["user_cursor_before"] == [10, 20]
        assert info["user_cursor_after"] == [10, 20]
        try:
            with local._preserve_user_cursor("click") as info2:
                pos.append((500, 600))
                raise RuntimeError("boom")
        except RuntimeError:
            pass
        assert pos[-1] == (10, 20)
        assert info2["mouse_restored"] is True


def test_semantic_invoke_disarmed_no_coordinate_fallback():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp)
        seen = {}

        def invoke(name, role, automation_id, **kwargs):
            seen.update(kwargs)
            return {"invoked": True, "acted": True, "method": "invoke",
                    "verified": True, "mouse_used": False,
                    "input_mode": "semantic-uia"}

        local.uia_client = SimpleNamespace(semantic_invoke=invoke)
        result = local.perform({
            "action": "semantic_click", "name": "Start", "role": "Button",
            "source": "shell", "x": 40, "y": 1040,
            "monitor": "1"})["result"]
        assert seen["allow_physical_input"] is False
        assert result["mouse_used"] is False
        assert result["semantic_click"]["coordinate_click_skipped"] is True
    assert "allow_physical_input" in UIA
    assert "physical_not_armed" in UIA
    assert "RestoreCursor" in UIA and "CaptureCursor" in UIA


def test_raise_taskbar_disarmed_no_hover_source():
    assert "allow_physical: bool = False" in AGENT
    assert "physical_hover_skipped" in AGENT
    assert "_preserve_user_cursor(\"taskbar-hover\")" in AGENT
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp)
        result = local.raise_taskbar("1", allow_physical=False)
        # Fuori Windows dichiara onestamente; su Windows niente hover.
        assert result["mouse_used"] is False
        assert result["physical_hover_skipped"] is True


def test_uia_empty_scan_attempts_and_log():
    client = uia.UIAClient(is_windows=True)
    calls = []

    def empty_tree():
        return {"supported": True, "elements": [], "windows": [],
                "raw_count": 0, "visited": 0, "debug": {"top": 0}}

    client._worker_request = lambda op, params, timeout: (
        calls.append("worker") or empty_tree())
    client._one_shot = lambda op, params, timeout: (
        calls.append("one-shot") or empty_tree())
    try:
        client._fetch_tree(5.0)
        raise AssertionError("empty scan doveva fallire")
    except uia.UIAError as exc:
        assert exc.kind == "empty_scan"
        attempts = exc.details.get("attempts") or []
        assert [a["source"] for a in attempts] == ["worker", "one-shot"]
        assert all(a["error_kind"] == "empty_scan" for a in attempts)
        assert "error_full" in exc.details
        assert exc.details.get("worker_error")
    assert calls == ["worker", "one-shot"]
    # Log completo: head+tail, mai solo testa muse-contro.
    long_error = ("In C:\\Users\\x\\AppData\\Local\\Temp\\muse-control\\"
                  "uia-worker-abc.ps1:1 " + "x" * 15000 +
                  " ECCEZIONE_FINALE FullyQualifiedErrorId=Boom")
    cleaned = uia._clean_powershell_error(long_error)
    assert "ECCEZIONE_FINALE" in cleaned
    assert "omessi" in cleaned
    assert "_ui_tree_windows" not in AGENT


def test_uia_one_shot_fallback_worker_retry():
    client = uia.UIAClient(is_windows=True)
    client._disabled_until = time.monotonic() + 60
    client._consecutive_failures = 3
    good = {"supported": True, "elements": [{
        "name": "Start", "role": "Button", "x": 0, "y": 0,
        "width": 60, "height": 40, "source": "shell",
        "patterns": ["Invoke"]}], "windows": [], "raw_count": 1}
    client._one_shot = lambda op, params, timeout: {
        "supported": True, "elements": [], "windows": []}
    client._worker_request = lambda op, params, timeout: good
    result, source = client._fetch_tree(5.0)
    assert source == "worker"
    assert result["elements"]
    assert [a["source"] for a in result["attempts"]] == [
        "one-shot", "worker-retry"]


def test_process_and_window_key_normalization():
    for value in ("Code.exe", "code", "CODE.EXE",
                  r"C:\Program Files\Code\Code.exe", '"Code.exe"'):
        assert normalize_process_name(value) == "code", value
    assert normalize_process_name("code.exe.exe") == "code.exe"
    assert parse_window_key("hwnd:4242") == 4242
    assert parse_window_key("4242") == 4242
    assert canonical_window_key(4242) == "hwnd:4242"
    assert "normalize_process_name" in AGENT
    assert "expected_window_key" in PAGE


def test_semantic_select_field_api_and_ambiguous():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp)
        class FakeUia:
            def resolve(self, **kw):
                return {"resolved": True, "verified": True,
                        "set_value_capable": True}
        local.uia_client = FakeUia()
        local.ui_tree = lambda force=False: {
            "elements": [
                {"name": "Cerca", "role": "Edit", "id": "rid-1",
                 "automation_id": "search", "native_handle": 11,
                 "source": "foreground", "x": 10, "y": 10,
                 "width": 200, "height": 30, "patterns": ["Value"]},
                {"name": "Cerca", "role": "Edit", "id": "rid-2",
                 "automation_id": "search2", "native_handle": 12,
                 "source": "foreground", "x": 10, "y": 60,
                 "width": 200, "height": 30, "patterns": ["Value"]},
                {"name": "Password", "role": "Edit", "id": "rid-p",
                 "password": True, "patterns": ["Value"]},
            ], "shown": 3, "total": 3, "source": "worker"}
        try:
            local.semantic_select_field({"name": "Cerca", "role": "Edit"})
            raise AssertionError("ambiguo doveva rifiutare")
        except agent.AgentError as exc:
            assert exc.status == 409
            assert len((exc.details or {}).get("candidates") or []) == 2
            assert (exc.details or {}).get("mouse_used") is False
        selected = local.semantic_select_field(
            {"name": "Cerca", "role": "Edit", "automation_id": "search"})
        assert selected["selected"] is True
        assert selected["mouse_used"] is False
        assert selected["keyboard_used"] is False
        assert selected["identity"]["element_id"] == "rid-1"
    assert "wsSemanticField" in PAGE
    assert "Select UIA field (no click)" in PAGE
    assert "semantic_select_field" in PAGE


def test_background_explicit_and_context_workspace_page():
    assert "wsWindow" in PAGE
    assert "Minimize selected window" in PAGE
    assert "Restore selected window" in PAGE
    assert "Context menu" in PAGE
    assert "semantic_context_menu" in PAGE
    assert "window_action:windowAction" in PAGE
    assert "expected_window_key:fmtText(win.window_key" in PAGE
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp)
        try:
            local.perform({"action": "background_window",
                           "window_action": "minimize"})
            raise AssertionError("background senza finestra doveva rifiutare")
        except agent.AgentError as exc:
            assert (exc.details or {}).get("kind") == "contract_violation"
        expect_physical_not_armed(lambda: local.perform(
            {"action": "semantic_context_menu", "x": 1, "y": 2}))


def test_output_editor_sync_git_test_page():
    assert "WS_OUTPUT_KEY" in PAGE
    assert "restoreWsOutput" in PAGE
    assert "setWsHint" in PAGE
    assert "FAIL" in PAGE and "exit" in PAGE
    assert "min-height:140px" in PAGE
    assert "one path per line" in PAGE
    assert "max 20 files" in PAGE
    assert "syncClipboardFields" not in PAGE
    assert "syncSemanticFieldSelect" in PAGE
    assert "syncWindowSelect" in PAGE
    assert "syncMonitorSelect" in PAGE
    assert "330000" in PAGE and "210000" in PAGE
    assert "▰" not in PAGE and "▱" not in PAGE


def test_git_honest_and_test_counts():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp)
        result = local.git_status(tmp)
        assert result["success"] is False
        assert result["project_configured"] is False
        assert "exit_code" in result
        assert str(result.get("summary", "")).startswith("FAIL")
        counts = local._test_counts(
            "python_tests: 10 passed, 2 failed, 12 ran\nFAIL test_x", "")
        assert counts["tests_passed"] == 10
        assert counts["tests_failed"] == 2
        assert counts["tests_ran"] == 12
        assert counts["failure_labels"] == ["test_x"]


def test_similar_audit_git_runner_job_release():
    import subprocess
    # Git repo vero: schema completo, niente contract violation.
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "init", "-q"], cwd=tmp, check=True)
        local = make_agent(tmp)
        result = local.perform({"action": "git_status", "path": tmp})["result"]
        assert result["is_repository"] is True
        assert result["error_code"] is None
        assert result["diagnosis"] is None
        assert result["success"] is True and result["exit_code"] == 0
    # Runner: async eseguito, skip separato, importati non duplicati.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp); (root / "tests").mkdir()
        (root / "tests" / "test_sample.py").write_text(
            "import unittest\n"
            "async def test_async_ok():\n    assert True\n"
            "def test_skip():\n    raise unittest.SkipTest('no')\n",
            encoding="utf-8")
        local = make_agent(tmp)
        result = local.run_project_command("python_tests", tmp)
        assert result["success"] is True, result
        assert result["tests_passed"] == 1
        assert "1 skipped" in (result.get("stdout") or "")
    # Job drain + persistenza pagina + clipboard stdin + release deterministica.
    assert "output_drained" in (ROOT / "src" / "muse_workspace.py").read_text(encoding="utf-8")
    assert "stdout_text:String(rec.stdout_text" in PAGE
    assert "returncode:rec.returncode" in PAGE
    assert "MUSE_CONTROL_CLIPBOARD_B64" not in AGENT
    release = (ROOT / "release" / "make_release.py").read_text(encoding="utf-8")
    assert "ZipInfo" in release and "date_time=(2020, 1, 1" in release
    assert "Version gate" in release and "os.replace" in release


def main() -> int:
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    for test in tests:
        test()
        print("ok", test.__name__)
    print(f"v40 regressions: {len(tests)} ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
