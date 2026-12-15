#!/usr/bin/env python3
"""Physical input ARMED at startup, no onboarding wall, no expiry."""
from __future__ import annotations
import pathlib, sys, tempfile, time, unittest
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import agent
import muse_contract as contract
from muse_agent_common import APP_VERSION

PAGE = (ROOT / "src/page.html").read_text(encoding="utf-8")
START_BAT = (ROOT / "START.bat").read_text(encoding="utf-8")
GUIDE = (ROOT / "docs/FOR-MUSE.md").read_text(encoding="utf-8")
TARGET = {"native_handle": 4242, "process_name": "obs64.exe",
          "title": "OBS Studio", "window_key": "hwnd:4242", "pid": 99}

def make(tmp, startup=False):
    return agent.LocalAgent(agent.Config(
        roots=[pathlib.Path(tmp)], runtime_dir=pathlib.Path(tmp)/"runtime",
        token="x"*40, enable_input=True, enable_write=True,
        enable_scripts=True, enable_clipboard=True,
        enable_physical_input_start=startup))

class V67Tests(unittest.TestCase):
    def test_startup_armed_no_expiry_long_task_and_disarm(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = make(tmp, startup=True)
            state = a.physical_input_state()
            self.assertTrue(state["physical_armed"])
            self.assertEqual(state["physical_consent_status"], "approved")
            self.assertEqual(state["physical_consent"]["source"],
                             "startup-user-launch")
            self.assertTrue(state["physical_no_expiry"])
            self.assertIsNone(state["physical_expires_in_seconds"])
            self.assertTrue(state["physical_disarmable_by_user"])
            # Task lunga simulata: tempo lontanissimo, resta ARMATO.
            a._physical_expires_at = time.monotonic() - 999999
            self.assertTrue(a.physical_input_state()["physical_armed"])
            # Richiesta con target aggiorna lock senza disarmare.
            out = a.perform({"action": "request_physical_input",
                "reason": "task lunga OBS",
                "target_identity": TARGET})["result"]
            self.assertTrue(out["physical_armed"])
            self.assertEqual(out["physical_consent"]["target"]["title"],
                             "OBS Studio")
            a._foreground_probe_identity = lambda: dict(TARGET)
            a._require_physical({"physical_armed": True}, "click")
            # Disarmo utente immediato.
            out = a.perform({"action": "set_physical_input",
                             "armed": False})["result"]
            self.assertFalse(out["physical_armed"])
            self.assertEqual(out["physical_consent_status"], "revoked")

    def test_without_startup_pending_approve_no_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = make(tmp, startup=False)
            self.assertFalse(a.physical_input_state()["physical_armed"])
            out = a.perform({"action": "request_physical_input",
                "reason": "OBS", "target_identity": TARGET})["result"]
            self.assertEqual(out["physical_consent_status"], "pending")
            self.assertIsNone(
                out["physical_consent"]["request_expires_in_seconds"])
            ok = a.perform({"action": "decide_physical_input",
                "approved": True,
                "request_id": out["physical_consent"]["request_id"]
                })["result"]
            self.assertTrue(ok["physical_armed"])
            self.assertTrue(ok["physical_consent"]["no_expiry"])

    def test_target_changed_still_revokes(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = make(tmp, startup=True)
            a.perform({"action": "request_physical_input",
                "reason": "OBS", "target_identity": TARGET})
            restored = []
            a._restore_pending_cursor = lambda: restored.append(True) or {
                "mouse_restored": True, "mouse_used": True}
            a._foreground_probe_identity = lambda: {
                "native_handle": 777, "title": "Chat",
                "process_name": "brave.exe"}
            with self.assertRaises(agent.AgentError) as cm:
                a.perform({"action": "click", "x": 1, "y": 2,
                           "physical_armed": True})
            self.assertEqual(cm.exception.details["kind"],
                             "physical_target_changed")
            self.assertTrue(restored)
            self.assertFalse(a.physical_input_state()["physical_armed"])

    def test_start_page_guide_version(self):
        self.assertEqual(APP_VERSION, "v81")
        self.assertEqual(contract.CONTRACT_VERSION, "v81.1")
        self.assertIn("--enable-physical-input-start", START_BAT)
        self.assertIn("ARMED from the start with no expiry", START_BAT)
        self.assertNotIn("maybeOpenOnboarding", PAGE)
        self.assertIn("ARMED from startup with no expiry", PAGE)
        self.assertIn("Physical input ARMED with no expiry", PAGE)
        self.assertIn("Disarm physical input", PAGE)
        self.assertIn("armed from the start", GUIDE)
        self.assertIn("no expiry", GUIDE)
        self.assertIn("START.bat", GUIDE)

if __name__ == "__main__":
    unittest.main()
