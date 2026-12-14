"""v79/v80: mosaic default, dot choice, exact dezoom return."""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
from test_v78_lens_zoom import fake_agent  # noqa: E402
import muse_contract as contract  # noqa: E402

PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
GUIDE = (ROOT / "docs" / "FOR-MUSE.md").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")


class MosaicLensDot(unittest.TestCase):
    def test_zoom_command_returns_to_previous_single_monitor(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = fake_agent(tmp)
            local.config.monitor = "1"
            out = local.command({"text": "zoom Salva"})
            self.assertTrue(out["ok"], out)
            result = out["result"]
            self.assertTrue(result["transient_lens"])
            self.assertTrue(result["returned_to_previous_view"])
            self.assertFalse(result["returned_to_mosaic"])
            self.assertEqual(result["return_view"], "monitor:1")
            self.assertEqual(result["previous_monitor"], "1")
            self.assertEqual(result["selected_monitor"], "1")
            self.assertIsNone(result["capture_region_after"])
            self.assertEqual(local.config.monitor, "1")
            self.assertIsNone(local._capture_region)
            self.assertFalse(local._transient_lens)

    def test_zoom_click_returns_to_mosaic(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = fake_agent(tmp)
            out = local.command({"text": "zoom click Salva"})
            self.assertTrue(out["ok"], out)
            result = out["result"]
            self.assertTrue(result["executed"])
            self.assertTrue(result["returned_to_mosaic"])
            self.assertEqual(local.config.monitor, "all")
            self.assertIsNone(local._capture_region)
            self.assertEqual(len(local.invoke_calls), 1)

    def test_shift_click_lens_then_click_returns(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = fake_agent(tmp)
            opened = local.perform({"action": "capture_region",
                                    "monitor": "2",
                                    "region": {"x": -1920, "y": 0,
                                               "width": 960,
                                               "height": 540},
                                    "transient_lens": True,
                                    "return_to_mosaic": True})["result"]
            self.assertTrue(opened["transient_lens"])
            self.assertEqual(opened["lens_gesture"], "Shift+click")
            self.assertTrue(local._transient_lens)
            local.direct_click = lambda *a, **k: {
                "verified": True, "mouse_used": False,
                "keyboard_used": False, "cursor_moved": False,
                "hud_used": False, "method": "semantic-uia",
                "target": {"name": "Salva"},
                "input_mode": "direct-invisible"}
            clicked = local.perform({"action": "direct_click",
                                     "x": 100, "y": 100,
                                     "monitor": "all"})["result"]
            self.assertTrue(clicked["lens_returned_to_mosaic"])
            self.assertEqual(clicked["return_view"], "mosaic")
            self.assertEqual(local.config.monitor, "all")
            self.assertIsNone(local._capture_region)
            self.assertFalse(local._transient_lens)

    def test_lens_click_error_still_returns(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = fake_agent(tmp)
            local.perform({"action": "capture_region", "monitor": "2",
                           "region": {"x": -1920, "y": 0,
                                      "width": 960, "height": 540},
                           "transient_lens": True})
            def boom(*a, **k):
                raise RuntimeError("click failed")
            local.direct_click = boom
            with self.assertRaises(Exception):
                local.perform({"action": "direct_click", "x": 1,
                               "y": 1, "monitor": "all"})
            self.assertEqual(local.config.monitor, "all")
            self.assertIsNone(local._capture_region)

    def test_dot_monitor_choice_and_gesture_page(self):
        self.assertIn('id="dotMonitor"', PAGE)
        self.assertIn("All together (mosaic)", PAGE)
        self.assertIn("Monitor ${number} only", PAGE)
        self.assertIn("$('dotMonitor').addEventListener('change'", PAGE)
        self.assertIn("openTransientLens", PAGE)
        self.assertIn("returnToPreviousView", PAGE)
        self.assertIn("event.shiftKey && event.button === 0", PAGE)
        self.assertIn("data-lens-gesture=\"Shift+click\"", PAGE)
        self.assertIn("Shift+click: momentary lens", PAGE)
        self.assertIn("PAGE_VERSION = 'v80'", PAGE)

    def test_catalog_status_guide_readme(self):
        self.assertEqual(contract.CONTRACT_VERSION, "v80.1")
        with tempfile.TemporaryDirectory() as tmp:
            local = fake_agent(tmp)
            catalog = local.command_catalog()
            self.assertTrue(catalog["features"]["lens_transient"])
            self.assertEqual(catalog["features"]["lens_gesture"],
                             "Shift+click")
            self.assertEqual(catalog["features"]["lens_return_view"],
                             "previous")
            self.assertTrue(catalog["features"][
                "lens_dezoom_restores_exact_previous_view"])
            status = local.status()
            self.assertTrue(status["read_before_act"]["lens_transient"])
            self.assertEqual(
                status["read_before_act"]["lens_return_view"], "previous")
            self.assertTrue(status["read_before_act"][
                "lens_dezoom_restores_exact_previous_view"])
        self.assertIn("Shift+click", GUIDE)
        self.assertIn("dot always has the monitor choice", GUIDE)
        self.assertIn("Lens only for the click", README)
        self.assertIn("Current release: v80", README)


if __name__ == "__main__":
    unittest.main()
