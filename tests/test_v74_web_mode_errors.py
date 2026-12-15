"""v75 web-mode errors: prompt focus lost, Alt+Z char leak,
Start search text never received, window not foreground in screenshot."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import muse_contract as contract  # noqa: E402
from muse_agent_common import APP_VERSION, AgentError  # noqa: E402
from muse_agent_direct import DirectMixin  # noqa: E402

PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
DOCS = (ROOT / "docs" / "ERRORS-WEB-MODE.md").read_text(encoding="utf-8")
INPUT_SRC = (ROOT / "src" / "muse_agent_input.py").read_text()
DIRECT_SRC = (ROOT / "src" / "muse_agent_direct.py").read_text()
COMMAND_SRC = (ROOT / "src" / "muse_agent_command.py").read_text()


def make_agent(tmp):
    os.environ.setdefault("MUSE_CONTROL_DEMO", "1")
    import agent as agent_mod
    cfg = agent_mod.Config(roots=[Path(tmp)], runtime_dir=Path(tmp),
                           enable_input=True, enable_write=True,
                           enable_scripts=True, enable_clipboard=True)
    return agent_mod.LocalAgent(cfg)


TARGET = {"native_handle": 4242, "process_name": "cmd.exe",
          "title": "Prompt", "pid": 7}


class V74(unittest.TestCase):
    def test_version_and_docs(self):
        self.assertEqual(APP_VERSION, "v81")
        self.assertEqual(contract.CONTRACT_VERSION, "v81.1")
        self.assertIn("PAGE_VERSION = 'v81'", PAGE)
        for needle in ("keyboard_focus_lost", "Alt+Z",
                       "start_search_use_command",
                       "foreground_verified", "GetGUIThreadInfo"):
            self.assertIn(needle, DOCS)

    def test_focus_verify_retry_then_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            ag = make_agent(tmp)
            probes = iter([
                {"verified": False, "focus_handle": None},
                {"verified": False, "focus_handle": None},
                {"verified": True, "focus_handle": 4242}])
            ag._raise_locked_target = lambda t: {"raised": True}
            ag._require_keyboard_target = lambda t, phase="", typed_chars=0: {
                "target": TARGET, "foreground_before": TARGET}
            ag._keyboard_focus_probe = lambda t: next(probes)
            with mock.patch("muse_agent_input.platform.system",
                            return_value="Linux"):
                out = ag._ensure_keyboard_focus(TARGET)
            self.assertTrue(out["verified"])
            self.assertGreaterEqual(out["attempts"], 1)

    def test_focus_lost_aborts_zero_chars(self):
        with tempfile.TemporaryDirectory() as tmp:
            ag = make_agent(tmp)
            ag._ensure_keyboard_focus = lambda t, attempts=3: {
                "verified": False, "attempts": 3}
            with self.assertRaises(AgentError) as cm:
                ag._require_keyboard_focus(TARGET, typed_chars=0)
            self.assertEqual(cm.exception.details["kind"],
                             "keyboard_focus_lost")
            self.assertEqual(cm.exception.details["typed_chars"], 0)
            self.assertEqual(cm.exception.details["leak_chars"], 0)

    def test_alt_z_no_char_leak(self):
        # Direct lParam: scan + Alt context bit, transition on up.
        down = DirectMixin._key_lparam(0x2C, alt_down=True)
        self.assertTrue(down & (1 << 29))
        self.assertEqual((down >> 16) & 0xFF, 0x2C)
        up = DirectMixin._key_lparam(0x2C, alt_down=True, up=True)
        self.assertTrue(up & (1 << 30) and up & (1 << 31))
        # No WM_CHAR with modifiers; physical combo one atomic batch.
        self.assertIn("never WM_CHAR with a modifier", DIRECT_SRC)
        self.assertIn("atomic-combo", INPUT_SRC)
        self.assertIn("lastModifierCombo", PAGE)
        self.assertIn("A shortcut is not text", PAGE)

    def test_start_search_refused_and_command_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            ag = make_agent(tmp)
            with self.assertRaises(AgentError) as cm:
                ag._reject_start_search_typing(
                    {"process_name": "SearchHost.exe", "title": "Search"})
            self.assertEqual(cm.exception.details["kind"],
                             "start_search_use_command")
            self.assertEqual(cm.exception.details["typed_chars"], 0)
            # Command search resolves catalog, never types into Start.
            ag._perform_guarded = lambda action, payload: {
                "ok": True, "action": action,
                "result": {"apps": [{"name": "Notepad",
                                     "launchable": True}],
                           "total": 1}}
            out = ag.command({"verb": "start_search",
                              "args": {"query": "notepad"}})
            self.assertTrue(out["ok"], out)
            self.assertFalse(out["result"]["start_typed"])
            self.assertFalse(out["result"]["keyboard_used"])
            self.assertEqual(out["result"]["best"]["name"], "Notepad")
            text_out = ag.command({"text": "search notepad"})
            self.assertTrue(text_out["ok"], text_out)

    def test_screenshot_foreground_verify(self):
        with tempfile.TemporaryDirectory() as tmp:
            ag = make_agent(tmp)
            window = {"native_handle": 99, "title": "Island",
                      "process_name": "island.exe", "foreground": False}
            ag._resolve_window = lambda args: window
            ag.capture_screenshot = lambda monitor=None: {
                "monitor": monitor, "width": 1920}
            # Foreground proof fails: screenshot must not claim visible.
            ag._bring_foreground_verified = lambda w, m: {
                "window": w, "foreground_verified": False,
                "verified": False,
                "foreground_window": {"native_handle": 5,
                                      "title": "VS Code"}}
            out = ag.command({"verb": "screenshot",
                              "args": {"title": "Island"}})
            self.assertFalse(out["result"]["verified"])
            self.assertFalse(out["result"]["window_visible_claim"])
            # Foreground proof succeeds after snap/activate retry.
            ag._bring_foreground_verified = lambda w, m: {
                "window": w, "foreground_verified": True,
                "verified": True, "foreground_window": window}
            out = ag.command({"verb": "screenshot",
                              "args": {"title": "Island",
                                       "bring_to_front": True}})
            self.assertTrue(out["ok"], out)
            self.assertTrue(out["result"]["foreground_verified"])
            self.assertIn("_bring_foreground_verified", COMMAND_SRC)


if __name__ == "__main__":
    unittest.main(verbosity=2)
