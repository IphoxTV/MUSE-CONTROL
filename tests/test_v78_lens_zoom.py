"""v80 lens: zoom <text> / zoom click <text>, no coords, no HUD."""
import io
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
from test_v77_mosaic_read_before_act import make_agent  # noqa: E402
import muse_contract as contract  # noqa: E402

PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
GUIDE = (ROOT / "docs" / "FOR-MUSE.md").read_text(encoding="utf-8")


def fake_agent(tmp):
    local = make_agent(tmp)
    from PIL import Image, ImageDraw
    image = Image.new("RGB", (3840, 1080), (18, 20, 28))
    draw = ImageDraw.Draw(image)
    draw.rectangle((220, 100, 300, 130), fill=(30, 160, 80))
    draw.text((238, 108), "Salva", fill=(255, 255, 255))
    buf = io.BytesIO(); image.save(buf, format="JPEG", quality=92)
    jpeg = buf.getvalue()
    local.capture_frame = lambda monitor=None, force_fresh=False: (
        jpeg, {"left": -1920, "top": 0, "width": 3840, "height": 1080,
               "view_bounds": {"left": -1920, "top": 0, "width": 3840,
                               "height": 1080},
               "capture_engine": "fake", "fallback_used": False})
    local.invoke_calls = []
    def invoke(*args, **kwargs):
        local.invoke_calls.append((args, kwargs))
        return {"verified": True, "mouse_used": False,
                "input_mode": "semantic-uia"}
    local.semantic_invoke = invoke
    return local


class LensZoom(unittest.TestCase):
    def test_zoom_text_native_crop_no_coords_no_hud(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = fake_agent(tmp)
            out = local.command({"text": "zoom Salva"})
            self.assertTrue(out["ok"], out)
            result = out["result"]
            self.assertEqual(result["target"]["name"], "Salva")
            self.assertEqual(result["monitor"], "2")
            self.assertGreaterEqual(result["lens"]["width"], 480)
            self.assertEqual(result["image_width"], result["lens"]["width"])
            self.assertTrue(result["native_pixels"])
            self.assertTrue(result["image_data_url"].startswith(
                "data:image/jpeg;base64,"))
            self.assertFalse(result["coordinates_requested"])
            self.assertFalse(result["hud_controls_used"])
            self.assertFalse(result["executed"])
            self.assertTrue(result["read_before_act"]["verified"])
            self.assertEqual(local.invoke_calls, [])

    def test_zoom_click_semantic_verified_and_reread(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = fake_agent(tmp)
            out = local.command({"text": "zoom click Salva"})
            self.assertTrue(out["ok"], out)
            result = out["result"]
            self.assertTrue(result["verified"])
            self.assertTrue(result["executed"])
            self.assertTrue(result["click"]["verified"])
            self.assertTrue(result["after_snapshot"]["readable"])
            self.assertEqual(len(local.invoke_calls), 1)
            args, kwargs = local.invoke_calls[0]
            self.assertEqual(args[:2], ("Salva", "Button"))
            self.assertFalse(kwargs["allow_physical"])

    def test_zoom_alone_last_target_and_action_alias(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = fake_agent(tmp)
            local.command({"verb": "zoom", "args": {"text": "Salva"}})
            out = local.perform({"action": "lens"})
            result = out["result"] if "result" in out else out
            self.assertEqual(result["target"]["resolved_via"], "last_target")
            self.assertEqual(result["target"]["name"], "Salva")

    def test_window_zoom_and_click_window_stops(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = fake_agent(tmp)
            out = local.command({"verb": "zoom", "args": {
                "window": "Blocco note - appunti"}})
            self.assertTrue(out["ok"], out)
            self.assertEqual(out["result"]["target"]["kind"], "window")
            bad = local.command({"verb": "zoom_click", "args": {
                "window": "Blocco note - appunti"}})
            self.assertFalse(bad["ok"])
            self.assertEqual(local.invoke_calls, [])

    def test_missing_and_ambiguous_stop_zero_click(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = fake_agent(tmp)
            missing = local.command({"text": "zoom click Inesistente"})
            self.assertFalse(missing["ok"])
            self.assertEqual(local.invoke_calls, [])
            base = local.ui_tree
            def ambiguous(force=False, budget_ms=None):
                ui = base(force, budget_ms)
                ui["elements"] = ui["elements"] + [
                    {"name": "Salva", "role": "Button", "x": 500,
                     "y": 200, "width": 80, "height": 30,
                     "owner_monitor": 1, "native_handle": 9999}]
                return ui
            local.ui_tree = ambiguous
            out = local.command({"text": "zoom click Salva"})
            self.assertFalse(out["ok"], out)
            self.assertIn("ambiguous", str(out).lower())
            self.assertEqual(local.invoke_calls, [])

    def test_contract_catalog_guide_page(self):
        self.assertEqual(contract.CONTRACT_VERSION, "v80.1")
        for action in ("zoom", "lens", "zoom_click"):
            self.assertIn(action, contract.ACTION_CONTRACTS)
        with tempfile.TemporaryDirectory() as tmp:
            local = fake_agent(tmp)
            catalog = local.command_catalog()
            verbs = {v["verb"] for v in catalog["verbs"]}
            self.assertTrue({"zoom", "zoom_click"} <= verbs)
            self.assertTrue(catalog["features"]["lens_zoom_no_coordinates"])
            status = local.status()
            self.assertTrue(status["read_before_act"]["lens_no_coordinates"])
        self.assertIn("zoom click <visible text>", GUIDE)
        self.assertIn("zoom:20000", PAGE)
        self.assertIn("PAGE_VERSION = 'v80'", PAGE)


if __name__ == "__main__":
    unittest.main()
