#!/usr/bin/env python3
"""v75: one top-right dot + compact menu at rest, error popup >=10s,
audit expects physical armed at startup, HUD above overlay."""
from __future__ import annotations
import pathlib, re, sys, tempfile, unittest
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import agent
import muse_agent_audit as audit
import muse_contract as contract
from muse_agent_common import APP_VERSION

PAGE = (ROOT / "src/page.html").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
GUIDE = (ROOT / "docs/FOR-MUSE.md").read_text(encoding="utf-8")

def make(tmp, startup=True):
    return agent.LocalAgent(agent.Config(
        roots=[pathlib.Path(tmp)], runtime_dir=pathlib.Path(tmp)/"runtime",
        token="test-token-0123456789-abcdefghij", enable_input=True, enable_write=True,
        enable_scripts=True, enable_clipboard=True,
        enable_physical_input_start=startup))

class V71Tests(unittest.TestCase):
    def test_dots_dom_aria_no_fixed_labels(self):
        # v75 supersedes three dots: one dot, small ordered menu.
        self.assertIn('id="controlDot"', PAGE)
        self.assertIn('id="controlMenu"', PAGE)
        self.assertNotIn('id="controlDots"', PAGE)
        self.assertEqual(PAGE.count('class="controlDot"'), 1)
        menu = PAGE[PAGE.index('id="controlMenu"'):]
        menu = menu[:menu.index("</nav>")]
        for row in ("recoveryBtn", "cmdBtn", "physicalDot",
                    "consentBtn"):
            self.assertIn(f'id="{row}"', menu)
            self.assertIn('aria-label="', menu)
        self.assertIn("#controlDot { position:fixed; right:10px; "
                      "top:10px", PAGE)
        self.assertIn('#controlDot[data-state="approved"]', PAGE)
        self.assertIn('#physicalDot[data-state="approved"] .menuDot',
                      PAGE)
        self.assertIn("togglePhysicalInputFromUser", PAGE)
        self.assertIn("$('physicalDot').addEventListener('click',", PAGE)
        self.assertIn("$('controlDot').addEventListener('click'", PAGE)
        # Consent panel: compact popup only, never fixed at rest.
        self.assertIn("#physicalConsent { display:none;", PAGE)
        self.assertIn('#physicalConsent[data-state="pending"]', PAGE)
        self.assertNotIn("body.hud-open #physicalConsent { display:block; }",
                         PAGE)
        self.assertIn("width:min(360px,calc(100vw - 16px))", PAGE)
        self.assertIn("width:min(420px,calc(100vw - 16px))", PAGE)
        # DOM state for the navigating bot stays complete, JSON
        # collapsed in details but present.
        for needle in ('id="physicalConsentJson"',
                       'id="physicalConsentSummary"',
                       'id="consentJsonDetails"',
                       'id="cmdJsonDetails"',
                       "physicalDot.dataset.state",
                       "controlDot.dataset.state",
                       "aria-pressed"):
            self.assertIn(needle, PAGE)

    def test_error_popup_at_least_10s_and_hud_above_overlay(self):
        self.assertIn("errorEl.style.display = 'none', 10000", PAGE)
        self.assertIn("bad ? 10000 : 4500", PAGE)
        # Workspace/audit above semantic stack panel; dots above all.
        self.assertIn("position:fixed; left:6px; top:6px; z-index:60",
                      PAGE)
        self.assertIn("position:absolute; z-index:30; pointer-events:auto",
                      PAGE)  # semantic stack panel
        self.assertIn("#controlDot { position:fixed; right:10px; "
                      "top:10px; z-index:72", PAGE)

    def test_audit_expects_startup_armed(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = make(tmp, startup=True)
            ctx = audit._Context(a, {})
            runner = a._technical_audit_runner()
            safety = runner._check_safety_no_input(ctx)
            self.assertEqual(safety["status"], "pass", safety)
            self.assertTrue(
                safety["details"]["physical"]["expected_startup_armed"])
            direct = runner._check_direct_primary_no_hud(
                audit._Context(a, {}))
            self.assertEqual(direct["status"], "pass", direct)
            state = a.direct_state()
            self.assertTrue(state["ui_single_control_dot_top_right"])
            self.assertFalse(state["ui_fixed_labels_at_rest"])
            self.assertGreaterEqual(state["error_popup_min_ms"], 10000)
            self.assertTrue(state["hud_above_semantic_overlay"])
            self.assertFalse(state["physical_recovery_only"])

    def test_version_docs(self):
        self.assertEqual(APP_VERSION, "v81")
        self.assertEqual(contract.CONTRACT_VERSION, "v81.1")
        self.assertIn("PAGE_VERSION = 'v81'", PAGE)
        self.assertIn("single dot", README)
        self.assertIn("at least 10 seconds", README)
        self.assertIn("#physicalDot", GUIDE)
        self.assertIn("Never click `#physicalDot`", GUIDE)

if __name__ == "__main__":
    unittest.main()
