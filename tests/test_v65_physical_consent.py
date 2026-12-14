#!/usr/bin/env python3
"""Physical-input explicit user consent, visible DOM, FOR-MUSE guide.

Simulazione: richiesta bot pending (mouse protetto), negato, scaduto,
approvato+target lock, target cambiato revoca+ripristino cursore.
"""
from __future__ import annotations
import pathlib, sys, tempfile, time, unittest
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import agent
import muse_contract as contract
from muse_agent_common import APP_VERSION

PAGE = (ROOT / "src/page.html").read_text(encoding="utf-8")
GUIDE = (ROOT / "docs/FOR-MUSE.md").read_text(encoding="utf-8")
TARGET = {"native_handle": 4242, "process_name": "obs64.exe",
          "title": "OBS Studio", "window_key": "hwnd:4242", "pid": 99}

def make(tmp):
    return agent.LocalAgent(agent.Config(
        roots=[pathlib.Path(tmp)], runtime_dir=pathlib.Path(tmp)/"runtime",
        token="test-token-0123456789-abcdefghij", enable_input=True, enable_write=True,
        enable_scripts=True, enable_clipboard=True))

class V65Tests(unittest.TestCase):
    def test_request_pending_not_armed_then_denied(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = make(tmp)
            out = a.perform({"action":"request_physical_input",
                "reason":"impostare OBS tendine",
                "target_identity":TARGET})["result"]
            self.assertFalse(out["physical_armed"])
            self.assertEqual(out["physical_consent_status"], "pending")
            self.assertEqual(out["physical_consent"]["target"]["title"],
                             "OBS Studio")
            self.assertTrue(out["physical_consent"]["dom_visible"])
            self.assertTrue(out["physical_consent"]["bot_must_never_approve"])
            with self.assertRaises(agent.AgentError) as cm:
                a.perform({"action":"click","x":1,"y":2,
                           "physical_armed":True})
            self.assertEqual(cm.exception.details["consent_status"],
                             "pending")
            rid = out["physical_consent"]["request_id"]
            denied = a.perform({"action":"decide_physical_input",
                "approved":False,"request_id":rid})["result"]
            self.assertEqual(denied["physical_consent_status"], "denied")
            self.assertFalse(denied["physical_armed"])

    def test_request_and_approved_no_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = make(tmp)
            out = a.perform({"action":"request_physical_input",
                "reason":"OBS","target_identity":TARGET,
                "ttl_seconds":60})["result"]
            self.assertEqual(out["physical_consent_status"], "pending")
            self.assertIsNone(out["physical_expires_in_seconds"])
            ok = a.perform({"action":"decide_physical_input",
                "approved":True,
                "request_id":out["physical_consent"]["request_id"]})["result"]
            self.assertTrue(ok["physical_armed"])
            self.assertEqual(ok["physical_consent_status"], "approved")
            self.assertIn("ARMED with no expiry", ok["indicator"])
            a._physical_expires_at = time.monotonic()-999999
            state = a.physical_input_state()
            self.assertTrue(state["physical_armed"])
            self.assertTrue(state["physical_no_expiry"])

    def test_target_changed_revokes_and_restores_cursor(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = make(tmp)
            out = a.perform({"action":"request_physical_input",
                "reason":"OBS","target_identity":TARGET})["result"]
            a.perform({"action":"decide_physical_input","approved":True,
                "request_id":out["physical_consent"]["request_id"]})
            a._cursor_restore_point = (10, 20)
            restored = []
            a._restore_pending_cursor = lambda: restored.append(True) or {
                "mouse_restored": True, "mouse_used": True}
            a._foreground_probe_identity = lambda: {
                "native_handle": 777, "title": "Chat",
                "process_name": "brave.exe"}
            with self.assertRaises(agent.AgentError) as cm:
                a.perform({"action":"click","x":1,"y":2,
                           "physical_armed":True})
            self.assertEqual(cm.exception.details["kind"],
                             "physical_target_changed")
            self.assertTrue(restored)
            self.assertEqual(a.physical_input_state()
                             ["physical_consent_status"], "revoked")
            self.assertFalse(a.physical_input_state()["physical_armed"])

    def test_target_match_allows_and_cursor_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = make(tmp)
            out = a.perform({"action":"request_physical_input",
                "reason":"OBS","target_identity":TARGET})["result"]
            a.perform({"action":"decide_physical_input","approved":True,
                "request_id":out["physical_consent"]["request_id"]})
            a._foreground_probe_identity = lambda: dict(TARGET)
            a._require_physical({"physical_armed":True}, "click")
            # Ripristino cursore simulato esatto.
            pos = [(500, 500)]
            a._get_user_cursor = lambda: pos[0]
            a._set_user_cursor = lambda p: pos.__setitem__(0, p) or True
            info = a._restore_user_cursor((10, 20))
            self.assertTrue(info["mouse_restored"])
            self.assertEqual(pos[0], (10, 20))

    def test_dom_guide_version_contract(self):
        self.assertEqual(APP_VERSION, "v80")
        self.assertEqual(contract.CONTRACT_VERSION, "v80.1")
        for needle in ('id="physicalConsent"',
                'aria-label="Physical mouse/keyboard input consent"',
                'id="physicalConsentJson"',
                'aria-label="Physical input consent status JSON"',
                "Approve physical input (user only)",
                "Deny physical input (user only)",
                "Request physical input", "Disarm physical input",
                "docs/FOR-MUSE.md",
                "request_physical_input", "decide_physical_input"):
            self.assertIn(needle, PAGE)
        for needle in ("command/macro", "direct on the monitor",
                "armed from the start", "only the user can approve",
                "physicalConsentJson", "macro",
                "no expiry", "START.bat"):
            self.assertIn(needle, GUIDE)

if __name__ == "__main__":
    unittest.main()
