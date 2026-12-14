#!/usr/bin/env python3
"""Regressioni v33 lato server: Start stale_reference con retry sicuro,
hover/expand sottomenu, cache DXGI statica senza GDI permanente,
metadata WASAPI, pytest fallback, conteggi/complete, clipboard/editor.
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import agent as agent_module  # noqa: E402
import muse_capture as cap  # noqa: E402
import muse_media as media  # noqa: E402


def make_agent(tmp: str) -> agent_module.LocalAgent:
    config = agent_module.Config(
        roots=[Path(tmp)], enable_input=True, enable_write=True,
        enable_scripts=True, enable_clipboard=True,
        runtime_dir=Path(tmp) / "runtime", token="t" * 40)
    return agent_module.LocalAgent(config)


class FakeUIAError(Exception):
    def __init__(self, message, kind="error", ambiguous_action=False):
        super().__init__(message)
        self.kind = kind
        self.ambiguous_action = ambiguous_action
        self.candidates = []


class SemanticInvokeRetryTests(unittest.TestCase):
    def test_stale_reference_retry_drops_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(tmp)
            calls = []

            def invoke(name, role, automation_id, element_id="",
                       native_handle=0, **kwargs):
                assert kwargs.get("allow_physical_input") is False
                calls.append((name, role, automation_id, element_id,
                              native_handle))
                if len(calls) == 1:
                    raise FakeUIAError("stale_reference: elemento morto",
                                       kind="stale_reference")
                return {"invoked": True, "method": "invoke"}

            agent.uia_client = SimpleNamespace(semantic_invoke=invoke)
            result = agent.semantic_invoke(
                "Start", "Button", "", element_id="rid-vecchio",
                native_handle=123)
            self.assertTrue(result["retried"])
            self.assertEqual(result["retry_reason"], "stale_reference")
            self.assertEqual(calls[0][3:], ("rid-vecchio", 123))
            # Retry senza identita' obsoleta: niente doppio toggle.
            self.assertEqual(calls[1][3:], ("", 0))

    def test_ambiguous_action_never_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(tmp)
            calls = []

            def invoke(*args, **kwargs):
                calls.append(1)
                raise FakeUIAError("stale_reference", kind="stale_reference",
                                   ambiguous_action=True)

            agent.uia_client = SimpleNamespace(semantic_invoke=invoke)
            with self.assertRaises(agent_module.AgentError) as ctx:
                agent.semantic_invoke("Start", "Button")
            self.assertEqual(len(calls), 1)
            self.assertEqual(ctx.exception.details["kind"],
                             "stale_reference")
            self.assertTrue(ctx.exception.details["ambiguous_action"])

    def test_start_toggled_despite_stale_no_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(tmp)
            calls = []
            states = iter([False, True])

            def invoke(*args, **kwargs):
                calls.append(1)
                raise FakeUIAError("stale", kind="stale_reference")

            agent.uia_client = SimpleNamespace(semantic_invoke=invoke)
            agent._start_open_now = lambda: next(states)
            result = agent.semantic_invoke("Start", "Button")
            self.assertEqual(len(calls), 1)
            self.assertFalse(result["retried"])
            self.assertTrue(result["verified"])
            self.assertTrue(result["start_open_after"])

    def test_not_found_with_snapshot_identity_retries(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(tmp)
            calls = []

            def invoke(name, role, automation_id, element_id="",
                       native_handle=0, **kwargs):
                assert kwargs.get("allow_physical_input") is False
                calls.append(element_id)
                if len(calls) == 1:
                    raise FakeUIAError("non trovato", kind="not_found")
                return {"invoked": True, "method": "invoke"}

            agent.uia_client = SimpleNamespace(semantic_invoke=invoke)
            result = agent.semantic_invoke(
                "Apri", "MenuItem", element_id="rid-1")
            self.assertTrue(result["retried"])
            self.assertEqual(calls, ["rid-1", ""])


class SemanticHoverExpandTests(unittest.TestCase):
    def _seed(self, agent):
        agent._ui_tree_cache = {"elements": [{
            "name": "Invia a", "display_name": "Invia a",
            "role": "MenuItem", "id": "rid-invia",
            "automation_id": "", "x": 100, "y": 200,
            "width": 160, "height": 24,
            "expand_collapse": "Collapsed",
            "patterns": ["ExpandCollapse"]}]}
        agent._ui_tree_cached_at = time.monotonic()

    def test_hover_moves_to_centre_and_invalidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(tmp)
            self._seed(agent)
            moves = []
            agent._mouse_move_absolute = lambda x, y: moves.append((x, y))
            result = agent.semantic_hover(
                "Invia a", "MenuItem", dwell_ms=0, allow_physical=True)
            self.assertEqual(moves, [(180, 212)])
            self.assertTrue(result["hovered"])
            self.assertEqual(result["next"], "ui_tree")
            self.assertIsNone(agent._ui_tree_cache)

    def test_expand_menuitem_hover_verified_by_rescan(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(tmp)
            self._seed(agent)
            moves = []
            agent._mouse_move_absolute = lambda x, y: moves.append((x, y))
            agent.ui_tree = lambda force=False: {"elements": [
                {"name": "Invia a", "role": "MenuItem", "id": "rid-invia",
                 "x": 100, "y": 200, "width": 160, "height": 24,
                 "expand_collapse": "Expanded"},
                {"name": "Desktop", "role": "MenuItem", "id": "rid-desk",
                 "x": 260, "y": 200, "width": 160, "height": 24}]}
            result = agent.semantic_expand(
                "Invia a", "MenuItem", dwell_ms=0, allow_physical=True)
            self.assertEqual(result["method"], "hover-expand")
            self.assertTrue(result["expanded"])
            self.assertTrue(result["verified"])
            self.assertEqual(result["new_items"], 1)

    def test_expand_already_expanded_no_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(tmp)
            self._seed(agent)
            agent._ui_tree_cache["elements"][0]["expand_collapse"] = \
                "Expanded"
            moves = []
            agent._mouse_move_absolute = lambda x, y: moves.append((x, y))
            result = agent.semantic_expand(
                "Invia a", "MenuItem", dwell_ms=0)
            self.assertEqual(result["method"], "already-expanded")
            self.assertFalse(result["acted"])
            self.assertEqual(moves, [])

    def test_hover_unknown_is_stale_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(tmp)
            agent._ui_tree_cache = {"elements": []}
            agent.ui_tree = lambda force=False: {"elements": []}
            with self.assertRaises(agent_module.AgentError) as ctx:
                agent.semantic_hover("Niente", "MenuItem", dwell_ms=0)
            self.assertEqual(ctx.exception.details["kind"],
                             "stale_reference")


    def test_supported_actions_declared(self):
        self.assertIn("semantic_hover", agent_module.SUPPORTED_ACTIONS)
        self.assertIn("semantic_expand", agent_module.SUPPORTED_ACTIONS)
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(tmp)
            self.assertIn("semantic_hover",
                          agent.status()["supported_actions"])
            result = agent.perform({"action": "capabilities"})["result"]
            self.assertIn("semantic_hover", result["supported_actions"])

    def test_hover_page_payload_shape(self):
        # Payload esatto della pagina: identita' + centro vista +
        # expand_submenu. L'identita' snapshot vince sulle coordinate.
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(tmp)
            self._seed(agent)
            moves = []
            agent._mouse_move_absolute = lambda x, y: moves.append((x, y))
            agent.perform({"action": "set_physical_input", "armed": True,
                           "ttl_seconds": 60, "client_id": "test"})
            result = agent.perform({
                "action": "semantic_hover", "physical_armed": True,
                "client_id": "test", "name": "Invia a",
                "role": "MenuItem", "automation_id": "",
                "element_id": "rid-invia", "native_handle": 0,
                "x": 10, "y": 20, "monitor": "1", "dwell_ms": 0,
                "expand_submenu": True})["result"]
            self.assertEqual(moves, [(180, 212)])
            self.assertTrue(result["expand_submenu"])

    def test_actions_registered_and_gated(self):
        self.assertIn("semantic_hover", agent_module.MUTATING_ACTIONS)
        self.assertIn("semantic_expand", agent_module.MUTATING_ACTIONS)
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(tmp)
            self.assertEqual(
                agent._gate_requirements("semantic_hover", {}), {"input"})
            self.assertEqual(
                agent._gate_requirements("semantic_expand", {}), {"input"})


class CaptureStaticTests(unittest.TestCase):
    def test_cached_meta_static_revalidated_true_age(self):
        session = object.__new__(cap._DxgiSession)
        session._cache = b"frame"
        session._cache_at = time.monotonic() - 3.1
        session._cache_verified_at = 0.0
        session._last_protected = False
        session._content_version = 7
        session.output_match = "device_name"
        session.monitor = cap.MonitorInfo(1, "DISPLAY1", True, 0, 0,
                                          1920, 1080)
        meta = session._cached_meta(0)
        self.assertTrue(meta["frame_cached"])
        self.assertTrue(meta["content_static"])
        self.assertTrue(meta["cache_revalidated"])
        self.assertGreaterEqual(meta["frame_age_ms"], 3100)
        # v49: ogni serve cached riverifica (statico provato).
        meta2 = session._cached_meta(0)
        self.assertTrue(meta2["content_static"])
        self.assertTrue(meta2["cache_revalidated"])

    def test_timeout_does_not_drop_session(self):
        state = cap.WorkerState()
        monitor = cap.MonitorInfo(1, r"\\.\DISPLAY1", True, 0, 0,
                                  1920, 1080)
        session = SimpleNamespace(
            monitor=monitor,
            acquire=mock.Mock(side_effect=cap.CaptureTimeout("vuota")),
            session_key=lambda: ("\\\\.\\display1", 0, 0, 1920, 1080, 87),
            close=mock.Mock())
        key = session.session_key()
        state._sessions[key] = session
        request = cap.CaptureRequest(monitor="1")
        with self.assertRaises(cap.CaptureTimeout):
            state._acquire_monitor(monitor, request)
        self.assertIn(key, state._sessions)
        session.close.assert_not_called()

    def test_metrics_stream_static_distinct(self):
        metrics = cap.FrameMetrics(window_seconds=5)
        snap = metrics.record(1, 100, cap.ENGINE_DXGI, False, now=1000.0,
                              frame_cached=True, content_age_ms=57000)
        self.assertFalse(snap["stream_fresh"])
        self.assertTrue(snap["stream_static"])


class WasapiMetadataTests(unittest.TestCase):
    def test_metadata_script_store_is_void_p(self):
        script = media._AUDIO_CTYPES_SCRIPT
        compile(script, "audio_helper", "exec")
        self.assertIn("store = ctypes.c_void_p()", script)
        self.assertNotIn("volume = store = None", script)
        self.assertIn('"metadata_errors": errors', script)
        # Ogni sezione metadata indipendente.
        for marker in ('errors.append("device_name:',
                       'errors.append("channels:',
                       'errors.append("volume:'):
            self.assertIn(marker, script)

    def _audio_with_payloads(self, peak_payload, meta_payload):
        def fake_run(argv, **kwargs):
            mode = argv[-1]
            payload = peak_payload if mode == "peak" else meta_payload
            return SimpleNamespace(
                stdout=json.dumps(payload) + "\n",
                stderr="stage=release\n", returncode=0)

        with mock.patch.object(media.platform, "system",
                               return_value="Windows"), \
                mock.patch.object(media, "_temp_script_file",
                                  return_value=Path("/tmp/audio.py")), \
                mock.patch.object(media.subprocess, "run", fake_run):
            media._audio_breaker_until = 0.0
            return media.audio_level()

    def test_device_channels_typed_and_coherent(self):
        result = self._audio_with_payloads(
            {"peak": 0.0, "sample_count": 5, "sample_interval_ms": 10,
             "sample_window_ms": 40},
            {"device_name": "Altoparlanti (Realtek)", "device_id": "id-1",
             "channels": 2, "channel_peaks": [0.0, 0.0],
             "volume_scalar": 0.5, "muted": False, "device_state": 1,
             "metadata_ok": True, "metadata_errors": []})
        self.assertTrue(result["available"])
        self.assertEqual(result["level_percent"], 0.0)
        self.assertEqual(result["device_name"], "Altoparlanti (Realtek)")
        self.assertEqual(result["device"]["name"],
                         "Altoparlanti (Realtek)")
        self.assertEqual(result["channels"], 2)
        self.assertEqual(result["channel_peaks"], [0.0, 0.0])
        self.assertIsNone(result["metadata_error"])
        self.assertTrue(result["metadata_ok"])

    def test_object_device_name_becomes_none_not_object_object(self):
        result = self._audio_with_payloads(
            {"peak": 0.0},
            {"device_name": {"name": "x"}, "device_id": ["id"],
             "channels": 2, "channel_peaks": [0.1],
             "metadata_ok": False,
             "metadata_errors": ["property_store: boom"]})
        self.assertIsNone(result["device_name"])
        self.assertIsNone(result["device_id"])
        # peaks incoerenti coi canali: scartati, canali conservati.
        self.assertEqual(result["channels"], 2)
        self.assertIsNone(result["channel_peaks"])
        self.assertEqual(result["metadata_error"]["error_code"],
                         "audio_metadata_partial")
        self.assertIsInstance(result["metadata_error_text"], str)
        self.assertIn("property_store", result["metadata_error_text"])


class PytestFallbackTests(unittest.TestCase):
    def test_preflight_pytest_missing_falls_back(self):
        with mock.patch("importlib.util.find_spec", return_value=None):
            preflight = agent_module.LocalAgent._tool_preflight("pytest")
        self.assertFalse(preflight["available"])
        self.assertEqual(preflight["executed_command"], "python_tests")
        self.assertEqual(preflight["fallback_from"], "pytest")
        self.assertIn("pip install pytest", preflight["install_hint"])

    def test_run_project_command_pytest_fallback_runs_unittest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "test_ok.py").write_text(
                "import unittest\n"
                "class T(unittest.TestCase):\n"
                "    def test_ok(self): self.assertTrue(True)\n",
                encoding="utf-8")
            agent = make_agent(tmp)
            with mock.patch("importlib.util.find_spec",
                            return_value=None):
                result = agent.run_project_command("pytest", tmp)
            self.assertEqual(result["executed_command"], "python_tests")
            self.assertEqual(result["fallback_from"], "pytest")
            self.assertFalse(result["tool_available"])
            self.assertEqual(result["returncode"], 0)
            self.assertIn("fallback", result["summary"])
            self.assertIn("pytest", result["diagnosis"])

    def test_start_job_pytest_fallback_label(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "test_ok.py").write_text(
                "import unittest\n"
                "class T(unittest.TestCase):\n"
                "    def test_ok(self): self.assertTrue(True)\n",
                encoding="utf-8")
            agent = make_agent(tmp)
            with mock.patch("importlib.util.find_spec",
                            return_value=None):
                started = agent.start_job("pytest", tmp)
            self.assertEqual(started["executed_command"], "python_tests")
            self.assertEqual(started["fallback_from"], "pytest")
            deadline = time.monotonic() + 20
            status = {}
            while time.monotonic() < deadline:
                status = agent.job_status(started["job_id"])
                if not status["running"]:
                    break
                time.sleep(0.1)
            self.assertFalse(status["running"])
            self.assertEqual(status["returncode"], 0)

    def test_missing_tool_diagnosis_not_mute_127(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(tmp)
            with mock.patch.object(agent_module.shutil, "which",
                                   return_value=None):
                result = agent.run_project_command("cargo_test", tmp)
            self.assertEqual(result["returncode"], 127)
            self.assertFalse(result["tool_available"])
            self.assertIn("cargo", result["diagnosis"])
            self.assertTrue(result["install_hint"])


class CountsCompleteTests(unittest.TestCase):
    def test_app_catalog_counts_coherent(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(tmp)
            agent._app_catalog_cache = {
                "apps": [{"name": "A", "path": "C:/A.exe",
                          "sources": ["desktop"]},
                         {"name": "B", "path": "C:/B.exe",
                          "sources": ["desktop", "uninstall"]}],
                # total cachato volutamente sbagliato (off-by-one):
                # il totale servito deve venire dalla lista reale.
                "total": 3, "raw_total": 4, "duplicates_removed": 2,
                "sources": {"desktop": 2, "uninstall": 1},
                "sources_status": {
                    "desktop": {"status": "ok", "count": 3},
                    "uninstall": {"status": "ok", "count": 1}},
                "sources_complete": True, "scanned_at": time.time()}
            agent._app_catalog_cached_at = time.monotonic()
            result = agent.app_catalog()
            self.assertEqual(result["total"], 2)
            self.assertEqual(len(result["apps"]), 2)
            self.assertEqual(result["shown"], 2)
            self.assertEqual(result["omitted"], 0)
            self.assertEqual(result["raw_total"],
                             result["total"]
                             + result["duplicates_removed"])
            self.assertTrue(result["counts_consistent"])
            self.assertTrue(result["complete"])
            filtered = agent.app_catalog(query="A")
            self.assertTrue(filtered["filtered"])
            self.assertEqual(filtered["total"], 2)
            self.assertEqual(filtered["shown"], 1)
            self.assertEqual(filtered["omitted"], 1)
            self.assertEqual(filtered["omitted_reason"], "filtro query")

    def test_ui_tree_counts_complete_coherent(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(tmp)
            agent.uia_client = SimpleNamespace(
                tree=lambda force_refresh=False: {
                    "supported": True, "truncated": True,
                    "is_partial": True, "duplicates_removed": 1,
                    "elements": [
                        {"name": "OK", "role": "Button", "x": 0, "y": 0,
                         "width": 10, "height": 10, "renderable": True},
                        {"name": "OK", "role": "Button", "x": 0, "y": 0,
                         "width": 10, "height": 10, "renderable": True}],
                    "windows": [], "diagnostics": {}},
                invalidate_cache=lambda: None)
            agent.desktop_files = lambda: []
            agent.list_windows = lambda: []
            tree = agent.ui_tree(force=True)
            self.assertEqual(tree["element_count"], 1)
            self.assertEqual(tree["raw_count"],
                             tree["element_count"]
                             + tree["duplicates_removed"])
            self.assertEqual(tree["omitted"],
                             tree["duplicates_removed"])
            self.assertEqual(tree["omitted_reason"], "duplicati rimossi")
            self.assertTrue(tree["truncated"])
            self.assertFalse(tree["complete"])
            self.assertFalse(tree["scan_complete"])
            normalized = agent_module.LocalAgent._normalize_flags(tree)
            self.assertNotIn("flags_inconsistent", normalized)

    def test_ui_tree_unsupported_not_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(tmp)
            agent.uia_client = None
            agent.desktop_files = lambda: []
            agent.list_windows = lambda: []
            with mock.patch.object(agent_module.platform, "system",
                                   return_value="Linux"):
                tree = agent.ui_tree(force=True)
            self.assertFalse(tree["complete"])
            self.assertTrue(tree["incomplete_reason"])


class ClipboardEditorTests(unittest.TestCase):
    def test_clipboard_schema_unified(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(tmp)
            with mock.patch.object(agent_module.platform, "system",
                                   return_value="Linux"):
                written = agent.clipboard("set", "ciao")
                read = agent.clipboard("get")
            for result in (written, read):
                for key in ("operation", "total_chars", "shown_chars",
                            "omitted_chars", "truncated", "complete"):
                    self.assertIn(key, result)
            self.assertEqual(written["operation"], "set")
            self.assertTrue(written["verified"])
            self.assertEqual(read["clipboard"], "ciao")
            self.assertTrue(read["has_text"])
            self.assertFalse(read["empty"])

    def test_editor_read_write_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(tmp)
            target = Path(tmp) / "nota.txt"
            target.write_text("riga\n", encoding="utf-8")
            read = agent.read_text(str(target))
            self.assertTrue(read["editable"])
            self.assertFalse(read["lossy_decode"])
            self.assertEqual(read["sha256_scope"], "full-file")
            written = agent.write_text(
                str(target), "nuova\n",
                expected_sha256=read["sha256"])
            self.assertTrue(written["complete"])
            self.assertFalse(written["truncated"])
            self.assertEqual(written["total_chars"], 6)
            bad = Path(tmp) / "bad.txt"
            bad.write_bytes(b"testo \xff\xfe binario-ish")
            lossy = agent.read_text(str(bad))
            self.assertTrue(lossy["lossy_decode"])
            self.assertFalse(lossy["editable"])

    def test_search_omitted_numeric_form(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.txt").write_text("ago nel pagliaio\n",
                                        encoding="utf-8")
            agent = make_agent(tmp)
            result = agent.search_text(tmp, "ago")
            self.assertEqual(result["omitted_count"], 0)
            self.assertEqual(result["omitted_text"], "0")
            self.assertIsInstance(result["omitted_detail"], dict)
            self.assertTrue(result["complete"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
