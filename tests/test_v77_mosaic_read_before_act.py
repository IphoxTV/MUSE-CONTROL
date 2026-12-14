"""v77-A: mosaico tutti-schermi default/alias + read-before-act.

Locale, non pacchetto finale: versione resta v77 finche' il
pacchetto non viene chiuso; qui si provano le due feature.
Layout finto: Monitor 2 a sinistra (-1920,0 1920x900), Monitor 1
primario (0,0 1920x1080). Bounding box virtuale 3840x1080 con zona
morta in basso a sinistra (y>=900, x<0).
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("MUSE_CONTROL_DEMO", "1")
import agent as agent_mod  # noqa: E402
import muse_capture as cap  # noqa: E402
import muse_contract as contract  # noqa: E402

PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
GUIDE = (ROOT / "docs" / "FOR-MUSE.md").read_text(encoding="utf-8")
START = (ROOT / "START.bat").read_text(encoding="utf-8")

MONITORS = [
    {"number": 1, "value": "1", "label": "Monitor 1",
     "device_name": "\\\\.\\DISPLAY1", "primary": True,
     "left": 0, "top": 0, "width": 1920, "height": 1080,
     "resolution": "1920×1080", "position": [0, 0],
     "bounds": {"left": 0, "top": 0, "width": 1920, "height": 1080,
                "right": 1920, "bottom": 1080}},
    {"number": 2, "value": "2", "label": "Monitor 2",
     "device_name": "\\\\.\\DISPLAY2", "primary": False,
     "left": -1920, "top": 0, "width": 1920, "height": 900,
     "resolution": "1920×900", "position": [-1920, 0],
     "bounds": {"left": -1920, "top": 0, "width": 1920,
                "height": 900, "right": 0, "bottom": 900}},
]
WINDOWS = [{"title": "Blocco note - appunti", "process_name": "notepad",
            "native_handle": 4242, "foreground": True,
            "x": -1800, "y": 40, "width": 900, "height": 700}]


def make_agent(tmp, **over):
    cfg = agent_mod.Config(
        roots=[Path(tmp)], runtime_dir=Path(tmp) / "runtime",
        port=47831, token="t" * 40, enable_input=True,
        enable_write=True, enable_scripts=True,
        enable_physical_input_start=True, **over)
    local = agent_mod.LocalAgent(cfg)
    local.available_monitors = lambda refresh=False: [
        dict(m) for m in MONITORS]
    local.list_windows = lambda: [dict(w) for w in WINDOWS]
    local.ui_tree = lambda force=False, budget_ms=None: {
        "supported": True, "complete": True, "stale": False,
        "elements": [
            {"name": "Salva", "role": "Button", "x": -1700, "y": 100,
             "width": 80, "height": 30, "owner_monitor": 2,
             "native_handle": 4242},
            {"name": "Documento", "role": "Edit", "x": 100, "y": 100,
             "width": 400, "height": 30, "owner_monitor": 1,
             "native_handle": 4242}],
        "windows": [dict(w) for w in WINDOWS]}
    frame = {"n": 0}

    def capture(monitor=None, force_fresh=False):
        frame["n"] += 1
        return b"\xff\xd8fake-jpeg-stable", {
            "left": -1920, "top": 0, "width": 3840, "height": 1080,
            "view_bounds": {"left": -1920, "top": 0, "width": 3840,
                            "height": 1080},
            "capture_engine": "fake", "fallback_used": False,
            "monitor": "all"}
    local.capture_frame = capture
    return local


class V77MosaicDefault(unittest.TestCase):
    def test_default_is_mosaic_everywhere(self):
        self.assertEqual(agent_mod.Config().monitor, "all")
        self.assertEqual(agent_mod.parse_args([]).monitor, "all")
        self.assertIn("--monitor all", START)
        self.assertIn("let monitor = savedMonitor || 'all';", PAGE)
        self.assertIn("All screens (mosaic)", PAGE)
        with tempfile.TemporaryDirectory() as tmp:
            local = make_agent(tmp)
            self.assertEqual(local.config.monitor, "all")
            status = local.status()
            self.assertEqual(status["selected_monitor"], "all")
            self.assertTrue(status["mosaic"]["is_mosaic"])
            self.assertTrue(status["mosaic_default"])
            self.assertEqual(status["default_monitor"], "all")

    def test_mosaic_alias_all_layers(self):
        for alias in ("mosaic", "mosaico", "all", "tutti", "both"):
            self.assertEqual(cap.normalize_monitor(alias), "all")
            self.assertEqual(
                agent_mod.LocalAgent._normalize_monitor_value(alias),
                "all")
            out = contract.normalize_payload(
                {"action": "switch_monitor", "monitor": alias})
            self.assertEqual(out["monitor"], "all")
        out = contract.normalize_payload(
            {"action": "command", "verb": "launch",
             "args": {"app": "x", "monitor": "mosaic"}})
        self.assertEqual(out["args"]["monitor"], "all")
        self.assertEqual(out["args"]["monitor_alias_from"], "mosaic")
        with tempfile.TemporaryDirectory() as tmp:
            local = make_agent(tmp, monitor="1")
            result = local.perform(
                {"action": "switch_monitor",
                 "monitor": "mosaic"})["result"]
            self.assertEqual(result["selected_monitor"], "all")
            self.assertTrue(result["mosaic"]["mosaic"])
            self.assertEqual(result["mosaic"]["alias"], "mosaic=all")

    def test_labels_bounds_global(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = make_agent(tmp)
            out = local.list_monitors_action()
            mosaic = out["mosaic"]
            self.assertEqual(mosaic["monitor_count"], 2)
            self.assertEqual(mosaic["virtual_bounds"],
                             {"left": -1920, "top": 0, "width": 3840,
                              "height": 1080, "right": 1920,
                              "bottom": 1080})
            labels = {m["label"]: m["bounds"]
                      for m in mosaic["monitors"]}
            self.assertEqual(labels["Monitor 2"]["left"], -1920)
            self.assertEqual(labels["Monitor 1"]["right"], 1920)
            self.assertEqual(out["default_view"], "mosaic")

    def test_click_mapping_right_monitor_and_dead_zone(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = make_agent(tmp)
            # Vista mosaico origine (-1920,0): x=100 -> assoluto
            # (-1820,100) su Monitor 2; x=2000 -> (80,100) Monitor 1.
            left = local.point_mapping(100, 100, "all")
            self.assertEqual((left["absolute_x"], left["absolute_y"]),
                             (-1820, 100))
            self.assertEqual(left["monitor_number"], 2)
            right = local.point_mapping(2000, 100, "mosaic")
            self.assertEqual(right["absolute_x"], 80)
            self.assertEqual(right["monitor_number"], 1)
            self.assertEqual(local._absolute_point(100, 100, "all"),
                             (-1820, 100))
            # Zona morta: vista (100,1000) -> (-1820,1000), nessuno
            # schermo (Monitor 2 alto 900): rifiuto, niente input.
            with self.assertRaises(agent_mod.AgentError) as ctx:
                local.point_mapping(100, 1000, "all")
            self.assertEqual(ctx.exception.details["kind"],
                             "point_outside_monitors")
            self.assertFalse(ctx.exception.details["executed"])
            with self.assertRaises(agent_mod.AgentError):
                local._absolute_point(100, 1000, "all")
            # Singolo monitor: coordinate globali negative incluse.
            single = local.point_mapping(100, 100, "2")
            self.assertEqual(single["absolute_x"], -1820)
            self.assertEqual(single["monitor_number"], 2)

    def test_click_result_declares_mapping(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = make_agent(tmp)
            seen = {}
            local.click = lambda x, y, button="left", double=False, \
                monitor=None: seen.update(x=x, y=y, monitor=monitor) or {
                    "mouse_used": True, "mouse_restored": True,
                    "input_mode": "physical-sendinput",
                    "absolute_x": -1820, "absolute_y": 100}
            local.capture_screenshot = lambda monitor=None: {
                "monitor": "all", "width": 3840, "height": 1080}
            result = local.perform(
                {"action": "click", "x": 100, "y": 100,
                 "monitor": "mosaic",
                 "physical_armed": True})["result"]
            self.assertEqual(result["point_mapping"]["monitor_number"], 2)
            self.assertEqual(result["clicked"]["monitor_number"], 2)
            self.assertEqual(seen["monitor"], "all")


class V77ReadBeforeAct(unittest.TestCase):
    def test_snapshot_semantic_stable_ocr_honest(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = make_agent(tmp)
            snap = local.read_snapshot(
                {"expected_text": "Salva",
                 "expected_window": {"title": "Blocco note",
                                     "foreground": True}})
            self.assertTrue(snap["readable"])
            self.assertTrue(snap["verified"])
            self.assertTrue(snap["frame"]["stable"])
            self.assertEqual(len(snap["frame"]["frame_hashes"]), 2)
            self.assertEqual(snap["frame"]["frame_hashes"][0],
                             snap["frame"]["frame_hashes"][1])
            self.assertEqual(snap["uia"]["element_count"], 2)
            self.assertEqual(snap["foreground_window"]["native_handle"],
                             4242)
            # OCR: disponibile solo se tesseract reale su PATH.
            self.assertEqual(snap["ocr"]["available"],
                             bool(shutil.which("tesseract")))
            if not snap["ocr"]["available"]:
                self.assertIn("OCR non disponibile",
                              " ".join(snap["unreadable_reasons"]))
            checks = snap["verification"]["checks"]
            self.assertTrue(all(c["found"] for c in checks))
            self.assertEqual(checks[0]["via"], "uia.name")

    def test_guard_stops_when_expected_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = make_agent(tmp)
            acted = []
            local.direct_click = lambda *a, **k: acted.append(a) or {
                "verified": True, "method": "fake",
                "mouse_used": False, "keyboard_used": False,
                "cursor_moved": False, "hud_used": False,
                "input_mode": "direct-invisible", "target": None}
            with self.assertRaises(agent_mod.AgentError) as ctx:
                local.perform(
                    {"action": "direct_click", "x": 100, "y": 100,
                     "monitor": "all",
                     "expected_text": "TestoCheNonEsiste"})
            self.assertEqual(ctx.exception.status, 409)
            self.assertEqual(ctx.exception.details["kind"],
                             "read_before_act_expected_not_found")
            self.assertFalse(ctx.exception.details["executed"])
            self.assertEqual(acted, [])  # nessuna azione eseguita

    def test_guard_stops_when_unreadable(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = make_agent(tmp)
            local.ui_tree = lambda force=False, budget_ms=None: {
                "supported": False, "elements": [], "windows": [],
                "error": "UIA non disponibile"}
            local.list_windows = lambda: []
            with self.assertRaises(agent_mod.AgentError) as ctx:
                local.perform(
                    {"action": "direct_click", "x": 100, "y": 100,
                     "read_before_act": True})
            self.assertEqual(ctx.exception.details["kind"],
                             "read_before_act_unreadable")
            self.assertFalse(ctx.exception.details["executed"])

    def test_guard_stops_when_frame_unstable(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = make_agent(tmp)
            counter = {"n": 0}

            def changing(monitor=None, force_fresh=False):
                counter["n"] += 1
                return f"frame-{counter['n']}".encode(), {
                    "left": -1920, "top": 0, "width": 3840,
                    "height": 1080, "capture_engine": "fake"}
            local.capture_frame = changing
            with self.assertRaises(agent_mod.AgentError) as ctx:
                local.perform(
                    {"action": "direct_click", "x": 100, "y": 100,
                     "require_stable_frame": True,
                     "stable_timeout_ms": 0})
            self.assertEqual(ctx.exception.details["kind"],
                             "read_before_act_frame_unstable")

    def test_guard_passes_and_report_attached(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = make_agent(tmp)
            local.direct_click = lambda *a, **k: {
                "verified": True, "method": "fake",
                "mouse_used": False, "keyboard_used": False,
                "cursor_moved": False, "hud_used": False,
                "input_mode": "direct-invisible", "target": None}
            result = local.perform(
                {"action": "direct_click", "x": 100, "y": 100,
                 "monitor": "mosaic", "expected_text": ["Salva"],
                 "expected_window": "Blocco note"})["result"]
            self.assertTrue(result["verified"])
            self.assertTrue(result["read_before_act"]["verified"])
            self.assertEqual(result["point_mapping"]["monitor_number"], 2)

    def test_command_and_macro_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = make_agent(tmp)
            target = Path(tmp) / "out.txt"
            out = local.perform(
                {"action": "command", "verb": "write",
                 "args": {"path": str(target), "text": "ciao",
                          "expected_text": "NonEsiste"}})["result"]
            self.assertFalse(out["ok"])
            self.assertFalse(target.exists())  # stop prima di scrivere
            self.assertEqual(out["error"]["kind"],
                             "read_before_act_expected_not_found")
            ok = local.perform(
                {"action": "macro", "steps": [
                    {"verb": "write",
                     "args": {"path": str(target), "text": "ciao",
                              "expected_window": {
                                  "process_name": "notepad"}}}]})["result"]
            self.assertTrue(ok["ok"], ok)
            self.assertEqual(target.read_text(), "ciao")
            self.assertIn("read_before_act", ok["results"][0])

    def test_snapshot_and_mosaic_verbs(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = make_agent(tmp, monitor="1")
            snap = local.perform(
                {"action": "command", "verb": "read_snapshot",
                 "args": {"expected_text": "Documento"}})["result"]
            self.assertTrue(snap["ok"], snap)
            self.assertTrue(snap["result"]["verified"])
            mos = local.perform(
                {"action": "command", "text": "mosaic"})["result"]
            self.assertTrue(mos["ok"], mos)
            self.assertEqual(local.config.monitor, "all")
            direct = local.perform(
                {"action": "read_snapshot",
                 "expected_text": "Salva"})["result"]
            self.assertTrue(direct["verified"])
            self.assertTrue(direct["snapshot"]["mosaic"]["mosaic"])

    def test_contract_guard_fields(self):
        contract.validate_payload(
            "semantic_click",
            {"action": "semantic_click", "x": 1, "y": 2,
             "expected_text": "Salva", "read_before_act": True})
        with self.assertRaises(contract.ContractError):
            contract.validate_payload(
                "direct_click",
                {"action": "direct_click", "x": 1, "y": 2,
                 "expected_text": 42})
        with self.assertRaises(contract.ContractError):
            contract.validate_payload(
                "direct_click",
                {"action": "direct_click", "x": 1, "y": 2,
                 "expected_window": {"foreground": True}})
        summary = contract.contract_summary()
        self.assertEqual(summary["monitor_aliases"]["mosaic"], "all")
        self.assertEqual(summary["default_monitor"], "all")

    def test_page_dom_mosaic_and_docs(self):
        for needle in ('id="monitorMosaic"', 'id="monitorMosaicJson"',
                       'id="monitorMosaicLabels"',
                       'id="pointMappingJson"',
                       'id="readBeforeActJson"',
                       "renderMonitorMosaic", "pointMappingFor",
                       "Mosaic dead zone", "mosaic=all",
                       "expected_text must be string"):
            self.assertIn(needle, PAGE)
        for needle in ("mosaic", "read_snapshot", "expected_text",
                       "expected_window", "stable"):
            self.assertIn(needle, GUIDE)


if __name__ == "__main__":
    unittest.main()
