#!/usr/bin/env python3
"""v75 web-mode field errors: recursion, visibility, exact focus,
paste, target restore, probe timeouts, fresh screenshot."""
from __future__ import annotations
import pathlib, sys, tempfile, unittest
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import muse_contract as contract
from muse_agent_command import CommandMixin
from muse_agent_common import APP_VERSION, Config
from muse_agent_shell import clamp_window_rect_to_monitor
PAGE = (ROOT / "src/page.html").read_text(encoding="utf-8")
DOC = (ROOT / "docs/ERRORS-WEB-MODE.md").read_text(encoding="utf-8")
BOUNDS = {"left": 1920, "top": -156, "width": 1920, "height": 1080}

class Sim(CommandMixin):
    def __init__(self):
        self.config = type("C", (), {"monitor": "1"})()
        self.windows = [
            {"native_handle": 1, "title": "Grok - chat", "process_name": "brave.exe", "x": 0, "y": 0, "width": 1200, "height": 800, "foreground": False},
            {"native_handle": 2, "title": "Blocco note", "process_name": "notepad.exe", "x": 5000, "y": 2000, "width": 1000, "height": 700, "foreground": False},
        ]
        self.moved = []
    def list_windows(self): return [dict(w) for w in self.windows]
    def monitor_bounds(self, monitor=None): return dict(BOUNDS)
    def move_window_to_monitor(self, handle, monitor, **kw):
        self.moved.append((handle, monitor)); return {"verified": True, "inside_monitor": True}
    def _activate_window_hwnd(self, handle):
        for w in self.windows: w["foreground"] = w["native_handle"] == handle
        return {"verified": True, "native_handle": handle}

class V72Tests(unittest.TestCase):
    def test_typing_no_recursion_iterative_chunks_paste(self):
        self.assertNotIn("sendTypeText(text);\n  } else", PAGE)
        self.assertNotIn("if (physicalArmed) sendKeyCombo(key);", PAGE)
        for needle in ("TYPE_CHUNK_CHARS = 256", "for (const chunk of typeTextChunks(text))",
                       "(physicalArmed && lockedTypeTarget) ? 'type' : 'direct_type'",
                       "pasteDirectText", "navigator.clipboard.readText()"):
            self.assertIn(needle, PAGE)
    def test_clamp_outside_and_partial(self):
        out = clamp_window_rect_to_monitor({"x": 5000, "y": 2000, "width": 1000, "height": 700}, BOUNDS)
        self.assertTrue(out["inside_monitor"]); self.assertLess(out["visible_fraction_before"], 0.5)
        self.assertGreaterEqual(out["x"], 1920); self.assertLessEqual(out["x"] + out["width"], 3840)
        partial = clamp_window_rect_to_monitor({"x": 3500, "y": 0, "width": 1000, "height": 700}, BOUNDS)
        self.assertLessEqual(partial["x"] + partial["width"], 3840)
    def test_exact_window_no_grok_substring(self):
        sim = Sim()
        with self.assertRaises(Exception):
            sim._resolve_window({"title": "chat"})
        self.assertEqual(sim._resolve_window({"title": "Blocco note"})["native_handle"], 2)
        self.assertEqual(sim._resolve_window({"process_name": "notepad"})["native_handle"], 2)
    def test_focus_moves_outside_window_visible(self):
        sim = Sim(); result = sim.command({"verb": "focus", "args": {"title": "Blocco note", "monitor": "1"}})
        self.assertTrue(result["ok"], result); self.assertEqual(sim.moved, [(2, "1")])
    def test_target_restore_exact_and_probe_timeouts(self):
        for needle in ("TYPE_TARGET_STORAGE_KEY", "restoreTypeTarget", "restored-exact",
                       "Never auto-lock", "ui_tree:4500", "'/api/status?client_id='"):
            self.assertIn(needle, PAGE)
    def test_screenshot_force_fresh(self):
        from agent import LocalAgent
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            agent = LocalAgent(Config(roots=[root], runtime_dir=root / "runtime", enable_input=True))
            calls = []
            agent.capture_frame = lambda monitor=None, force_fresh=False: (calls.append(force_fresh), (b"jpg", {"force_fresh": force_fresh}))[1]
            self.assertTrue(agent.capture_screenshot("1")["force_fresh"]); self.assertEqual(calls, [True])
    def test_escape_goes_to_locked_target(self):
        self.assertIn("physicalArmed && lockedTypeTarget && !popupMenuOpen", PAGE)
        self.assertIn("send({action:'key', key:'Escape'})", PAGE)
    def test_convenience_verbs(self):
        src = (ROOT / "src/muse_agent_command.py").read_text()
        for verb in ("wait_for", "snap", "paste", "screenshot",
                     "launch_type", "batch"):
            self.assertIn(f'"{verb}"', src)
        self.assertIn("clicks_before_estimate", src)
        self.assertIn("clicks_after", src)
    def test_doc_version(self):
        self.assertEqual(APP_VERSION, "v80"); self.assertEqual(contract.CONTRACT_VERSION, "v80.1")
        for word in ("Maximum call stack", "Grok", "Ctrl+V", "force-fresh", "Escape never reached", "gl_unavailable", "os_clipboard"):
            self.assertIn(word, DOC)
if __name__ == "__main__": unittest.main()
