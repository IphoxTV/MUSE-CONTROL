import base64
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import agent as agent_module
import muse_capture as cap
import muse_media as media

ROOT = Path(__file__).resolve().parent.parent


def make_agent(tmp):
    config = agent_module.Config(
        roots=[Path(tmp)], enable_input=True, enable_write=True,
        enable_scripts=True, enable_clipboard=True,
        runtime_dir=Path(tmp) / "runtime", token="t" * 40)
    return agent_module.LocalAgent(config)


class FakeMonitor:
    def __init__(self, number, left=0, primary=False):
        self.number = number; self.left = left; self.primary = primary
    def as_dict(self):
        return {"number": self.number, "device_name": f"\\\\.\\DISPLAY{self.number}",
                "primary": self.primary, "left": self.left, "top": 0,
                "width": 1920, "height": 1080}


class StreamTests(unittest.TestCase):
    def test_dynamic_monitors_and_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(tmp)
            original = agent_module.list_monitors
            agent_module.list_monitors = lambda: [
                FakeMonitor(1, 0, True), FakeMonitor(2, 1920),
                FakeMonitor(3, 3840)]
            try:
                listed = agent.list_monitors_action()
                self.assertEqual([m["number"] for m in listed["monitors"]], [1, 2, 3])
                self.assertTrue(listed["complete"] and not listed["truncated"])
                result = agent.switch_monitor("3")
                self.assertEqual(agent.config.monitor, "3")
                self.assertEqual(result["monitor_bounds"]["left"], 3840)
                self.assertEqual(agent.status()["selected_monitor"], "3")
                result = agent.switch_monitor("all")
                self.assertEqual(result["monitor_bounds"]["width"], 5760)
                with self.assertRaises(agent_module.AgentError):
                    agent.switch_monitor("9")
            finally:
                agent_module.list_monitors = original

    def test_flags_normalized(self):
        result = agent_module.LocalAgent._normalize_flags(
            {"total": 12, "shown": 12, "omitted": 5, "truncated": True,
             "complete": False, "truncated_reason": "x",
             "nested": {"total": 10, "shown": 4, "truncated": False,
                        "complete": True, "truncated_reason": ""}})
        # v30: normalizzazione non riscrive la semantica del produttore
        self.assertEqual(result["omitted"], 5)
        self.assertTrue(result["truncated"]); self.assertFalse(result["complete"])
        self.assertIn("flags_inconsistent", result)
        self.assertEqual(result["nested"]["omitted"], 6)
        self.assertFalse(result["nested"]["truncated"])
        self.assertTrue(result["nested"]["complete"])

    def test_clipboard_accents_emoji(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(tmp)
            text = "città perché 🎮 — già"
            agent.clipboard("set", text)
            self.assertEqual(agent.clipboard("get")["clipboard"], text)
        source = "\n".join(p.read_text(encoding="utf-8") for p in [*sorted((ROOT / "src").glob("muse_agent_*.py")), ROOT / "src" / "agent.py"])
        self.assertNotIn("MUSE_CONTROL_CLIPBOARD_B64", source)
        self.assertIn("[Console]::In.ReadToEnd()", source)
        self.assertIn("FromBase64String", source)

    def test_app_dedup_identity(self):
        apps = [
            {"name": "Code", "path": r"C:\Apps\Code\Code.exe",
             "source": "desktop", "sources": ["desktop"]},
            {"name": "Visual Studio Code 1.0", "path": r"C:\Apps\Code\Code.exe",
             "source": "uninstall", "sources": ["uninstall"],
             "install_location": r"C:\Apps\Code"},
            {"name": "Code", "path": r"D:\Altro\Code.exe",
             "source": "desktop", "sources": ["desktop"]},
        ]
        merged, removed = agent_module.LocalAgent._merge_app_entries(apps)
        self.assertEqual(len(merged), 2)
        self.assertGreaterEqual(removed, 1)

    def test_export_preview_exact_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(tmp)
            agent.capture_frame = lambda monitor=None: (
                b"frame", {"width": 100, "height": 100, "left": 0, "top": 0,
                           "frame_cached": True, "frame_age_ms": 57000})
            calls = []
            original = agent_module.media_action
            def fake_media(request, data):
                calls.append(data)
                return SimpleNamespace(
                    data=b"PREVIEW-BYTES-" + str(len(calls)).encode(),
                    info={"width": 1080, "height": 1920})
            agent_module.media_action = fake_media
            try:
                preview = agent.media_action({
                    "media_action": "social_export", "dry_run": True,
                    "save_path": str(Path(tmp) / "out.jpg")})
                self.assertEqual(
                    base64.b64decode(preview["preview_image_base64"]),
                    b"PREVIEW-BYTES-1")
                self.assertEqual(preview["source_screen"]["frame_age_ms"], 57000)
                confirmed = agent.media_action({
                    "media_action": "social_export",
                    "preview_id": preview["preview_id"],
                    "save_path": preview["destination_path"]})
                self.assertTrue(confirmed["exact_preview_bytes"])
                self.assertEqual(Path(confirmed["saved_path"]).read_bytes(),
                                 b"PREVIEW-BYTES-1")
            finally:
                agent_module.media_action = original

    def test_metrics_content_vs_presented(self):
        metrics = cap.FrameMetrics(window_seconds=5)
        metrics.record(10, 100, cap.ENGINE_DXGI, False, now=1000.0,
                       frame_cached=False, content_age_ms=0)
        snap = metrics.record(1, 100, cap.ENGINE_DXGI, False, now=1000.1,
                              frame_cached=True, content_age_ms=57000)
        self.assertIsNotNone(snap["presented_fps"])
        self.assertEqual(snap["content_age_ms"], 57000)
        self.assertFalse(snap["stream_fresh"])  # contenuto 57s: non fresco
        stale = metrics.snapshot(now=1005.0)
        self.assertIsNone(stale["presented_fps"])
        self.assertFalse(stale["stream_fresh"])

    def test_wasapi_interop_static(self):
        source = (ROOT / "src" / "muse_media.py").read_text(encoding="utf-8")
        self.assertIn("IntPtr eventContext", source)
        self.assertNotIn("Guid eventContext", source)
        self.assertIn("LayoutKind.Explicit, Size=24", source)
        self.assertIn("PropVariantClear", source)
        self.assertIn("[PreserveSig]", source)
        self.assertIn("[ComImport", source)
        caps = media.media_capabilities()
        self.assertIn("audio_meter_available", caps)
        self.assertIn("audio_meter_last_error", caps)

    def test_page_static(self):
        page = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
        for needle in ("wsMonitor", "switch_monitor", "Both (virtual desktop)",
                       "onboarding", "Don't show again", "Aiuto",
                       "localStorage", "wsExportPreview", "preview_image_base64",
                       "RTT API", "screen still for", "AbortController",
                       "scan_age_ms"):
            self.assertIn(needle, page)
        self.assertNotIn("monitor === '1' ? '2'", page)


if __name__ == "__main__":
    unittest.main()
