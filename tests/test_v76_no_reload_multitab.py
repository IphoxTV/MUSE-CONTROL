"""v77: no auto-reload; refresh/multi-tab share session/screen/state."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("MUSE_CONTROL_DEMO", "1")
import agent as agent_mod  # noqa: E402
import muse_contract as contract  # noqa: E402
from muse_agent_common import APP_VERSION  # noqa: E402

PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
DOCS = (ROOT / "docs" / "ERRORS-WEB-MODE.md").read_text(encoding="utf-8")
GUIDE = (ROOT / "docs" / "FOR-MUSE.md").read_text(encoding="utf-8")


def make_agent(tmp):
    cfg = agent_mod.Config(
        roots=[Path(tmp)], runtime_dir=Path(tmp) / "runtime",
        port=47831, token="t" * 40, enable_input=True,
        enable_physical_input_start=True, monitor="1")
    return agent_mod.LocalAgent(cfg)


class V76NoReloadMultiTab(unittest.TestCase):
    def test_version(self):
        self.assertEqual(APP_VERSION, "v81")
        self.assertEqual(contract.CONTRACT_VERSION, "v81.1")
        self.assertIn("PAGE_VERSION = 'v81'", PAGE)
        self.assertIn("CONTRACT_VERSION = 'v81.1'", PAGE)

    def test_no_automatic_reload_or_navigation(self):
        for forbidden in ("location.reload", "location.replace",
                          "location.assign", "http-equiv=\"refresh\"",
                          "http-equiv='refresh'",
                          "addEventListener('beforeunload'"):
            self.assertNotIn(forbidden, PAGE)
        for needle in ("NO_AUTO_RELOAD", "reconnectInPlace",
                       "isBrowserReloadShortcut",
                       "Page reload blocked",
                       "Navigation blocked",
                       "mouse back/forward never leaves tab",
                       "Downloads use fetch+blob",
                       "Deliberately NO beforeunload"):
            self.assertIn(needle, PAGE + DOCS)
        # Same-monitor stream churn deduped; force only on real
        # error/stall/monitor change/visibility reconnect.
        self.assertIn("if (!force && streamMonitor === wanted", PAGE)
        self.assertIn("startStream(true)", PAGE)
        self.assertIn("reconnectInPlace('tab-visible')", PAGE)
        self.assertIn("reconnectInPlace('bfcache-restore')", PAGE)

    def test_refresh_multitab_shared_state_page(self):
        for needle in ("muse-control-shared-state-v81",
                       "muse-control-client-id-v81",
                       "BroadcastChannel('muse-control-v81')",
                       "adoptSharedState",
                       "server session is authoritative",
                       "stale saved monitor",
                       "target preserved",
                       "disarm blocks use but preserves",
                       "tab_id:tabId"):
            self.assertIn(needle, PAGE)
        self.assertIn("No automatic reload (v76)", GUIDE)
        self.assertIn("Tab disappeared", DOCS)

    def test_server_shared_session_and_tabs(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = make_agent(tmp)
            local.note_client_activity("client-shared", "tab-1")
            local.note_client_activity("client-shared", "tab-2")
            status = local.status()
            self.assertTrue(status["shared_session"])
            self.assertTrue(status["multi_tab"])
            self.assertTrue(status["same_screen_all_tabs"])
            self.assertTrue(status["no_auto_reload"])
            self.assertTrue(status["reconnect_in_place"])
            self.assertTrue(status["refresh_recovers_state"])
            self.assertEqual(status["active_tabs"], 2)
            self.assertEqual(status["active_clients"], 1)
            self.assertEqual(status["selected_monitor"], "1")
            fast = local.fast_state()
            self.assertEqual(fast["active_tabs"], 2)
            self.assertTrue(fast["physical_shared_session"])

    def test_physical_consent_shared_across_tabs(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = make_agent(tmp)
            self.assertTrue(local.physical_input_state()
                            ["physical_armed"])
            # Another tab/client in same authenticated session.
            self.assertTrue(local._physical_allowed(
                {"physical_armed": True, "client_id": "other-tab",
                 "tab_id": "tab-2"}))
            out = local.perform({
                "action": "set_physical_input", "armed": False,
                "client_id": "other-tab", "tab_id": "tab-2"})["result"]
            self.assertFalse(out["physical_armed"])
            self.assertFalse(local._physical_allowed(
                {"physical_armed": True, "client_id": "client-a"}))

    def test_tab_id_in_contract(self):
        self.assertIn("tab_id", contract.GLOBAL_FIELDS)
        agent_mod.validate_payload(
            "heartbeat", {"action": "heartbeat",
                          "client_id": "c", "tab_id": "t"})


if __name__ == "__main__":
    unittest.main()
