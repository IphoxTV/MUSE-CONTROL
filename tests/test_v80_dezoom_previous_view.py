"""v80: dezoom restores the exact previous view, not just mosaic."""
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


def open_lens(local, monitor, x):
    return local.perform({
        "action": "capture_region", "monitor": monitor,
        "region": {"x": x, "y": 0, "width": 960, "height": 540},
        "transient_lens": True,
        "return_to_previous_view": True})["result"]


class DezoomPreviousView(unittest.TestCase):
    def test_zoom_from_single_monitor_returns_that_monitor(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = fake_agent(tmp)
            local.config.monitor = "1"
            out = local.command({"text": "zoom Salva"})
            self.assertTrue(out["ok"], out)
            result = out["result"]
            self.assertEqual(result["monitor"], "2")  # lens target
            self.assertTrue(result["returned_to_previous_view"])
            self.assertFalse(result["returned_to_mosaic"])
            self.assertEqual(result["return_view"], "monitor:1")
            self.assertEqual(result["previous_monitor"], "1")
            self.assertEqual(result["selected_monitor"], "1")
            self.assertEqual(local.config.monitor, "1")
            self.assertIsNone(local._capture_region)

    def test_zoom_click_from_mosaic_returns_mosaic(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = fake_agent(tmp)
            local.config.monitor = "all"
            out = local.command({"text": "zoom click Salva"})
            self.assertTrue(out["ok"], out)
            result = out["result"]
            self.assertTrue(result["executed"])
            self.assertTrue(result["returned_to_previous_view"])
            self.assertTrue(result["returned_to_mosaic"])
            self.assertEqual(result["return_view"], "mosaic")
            self.assertEqual(result["selected_monitor"], "all")
            self.assertEqual(local.config.monitor, "all")

    def test_shift_lens_click_from_single_returns_single(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = fake_agent(tmp)
            local.config.monitor = "1"
            opened = open_lens(local, "1", 0)
            self.assertEqual(opened["return_monitor"], "1")
            self.assertEqual(opened["return_view"], "monitor:1")
            self.assertFalse(opened["return_to_mosaic"])
            local.direct_click = lambda *a, **k: {
                "verified": True, "mouse_used": False,
                "keyboard_used": False, "cursor_moved": False,
                "hud_used": False, "method": "semantic-uia",
                "target": {"name": "Salva"},
                "input_mode": "direct-invisible"}
            clicked = local.perform({
                "action": "direct_click", "x": 100, "y": 100,
                "monitor": "1"})["result"]
            self.assertTrue(clicked["returned_to_previous_view"])
            self.assertFalse(clicked["returned_to_mosaic"])
            self.assertEqual(clicked["return_view"], "monitor:1")
            self.assertEqual(clicked["selected_monitor"], "1")
            self.assertEqual(local.config.monitor, "1")
            self.assertIsNone(local._capture_region)

    def test_escape_clear_from_single_and_mosaic(self):
        for previous, lens_monitor, x, view in (
                ("1", "1", 0, "monitor:1"),
                ("all", "2", -1920, "mosaic")):
            with self.subTest(previous=previous), \
                    tempfile.TemporaryDirectory() as tmp:
                local = fake_agent(tmp)
                local.config.monitor = previous
                open_lens(local, lens_monitor, x)
                cleared = local.perform({
                    "action": "capture_region", "clear": True,
                    "monitor": previous,
                    "return_to_previous_view": True,
                    "dezoom": True, "reason": "lens_escape"})["result"]
                self.assertTrue(cleared["returned_to_previous_view"])
                self.assertEqual(cleared["return_view"], view)
                self.assertEqual(cleared["selected_monitor"], previous)
                self.assertEqual(
                    cleared["returned_to_mosaic"], previous == "all")
                self.assertEqual(local.config.monitor, previous)
                self.assertIsNone(local._capture_region)
                self.assertFalse(local._transient_lens)

    def test_click_error_from_single_still_returns_single(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = fake_agent(tmp)
            local.config.monitor = "1"
            open_lens(local, "1", 0)

            def boom(*a, **k):
                raise RuntimeError("click failed")
            local.direct_click = boom
            with self.assertRaises(Exception):
                local.perform({"action": "direct_click", "x": 1,
                               "y": 1, "monitor": "1"})
            self.assertEqual(local.config.monitor, "1")
            self.assertIsNone(local._capture_region)
            self.assertFalse(local._transient_lens)

    def test_previous_crop_is_restored_exactly(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = fake_agent(tmp)
            local.config.monitor = "1"
            local.perform({
                "action": "capture_region", "monitor": "1",
                "region": {"x": 100, "y": 80, "width": 800,
                           "height": 450},
                "client_id": "tab-before"})
            open_lens(local, "1", 0)
            cleared = local.perform({
                "action": "capture_region", "clear": True,
                "monitor": "1", "return_to_previous_view": True,
                "dezoom": True, "reason": "lens_escape"})["result"]
            self.assertEqual(cleared["selected_monitor"], "1")
            self.assertTrue(cleared["crop_enabled"])
            self.assertEqual(cleared["capture_region"]["x"], 100)
            self.assertEqual(cleared["capture_region"]["y"], 80)
            self.assertEqual(cleared["capture_region"]["width"], 800)
            self.assertEqual(cleared["capture_region"]["height"], 450)
            self.assertEqual(
                cleared["capture_region"]["bound_monitor"], "1")
            self.assertEqual(
                cleared["capture_region"]["client_id"], "tab-before")
            self.assertEqual(local._capture_region.x, 100)
            self.assertFalse(local._transient_lens)

    def test_page_contract_catalog_guide_readme(self):
        self.assertEqual(contract.CONTRACT_VERSION, "v80.1")
        self.assertIn("returnToPreviousView", PAGE)
        self.assertIn("applyPreviousView", PAGE)
        self.assertIn("return_to_previous_view:true", PAGE)
        self.assertIn("click/Esc returns to previous view", PAGE)
        self.assertNotIn("monitor:'all', return_to_mosaic:true", PAGE)
        self.assertIn("PAGE_VERSION = 'v80'", PAGE)
        with tempfile.TemporaryDirectory() as tmp:
            local = fake_agent(tmp)
            catalog = local.command_catalog()
            self.assertEqual(
                catalog["features"]["lens_return_view"], "previous")
            self.assertTrue(catalog["features"][
                "lens_dezoom_restores_exact_previous_view"])
            status = local.status()
            self.assertEqual(
                status["read_before_act"]["lens_return_view"], "previous")
            self.assertTrue(status["read_before_act"][
                "lens_dezoom_restores_exact_previous_view"])
        self.assertIn("exact previous view", GUIDE)
        self.assertIn("exact previous view", README)
        self.assertIn("Current release: v80", README)


if __name__ == "__main__":
    unittest.main()
