#!/usr/bin/env python3
"""v72 compact UI: one top-right dot, small ordered menu, compact
panels, collapsed JSON, no huge overlays.

Field screenshot v72: command/consent panels were enormous and
covered the screen. At rest there must be exactly one dot; recovery,
commands and physical input live in one small ordered menu.
"""
from __future__ import annotations

import pathlib
import re
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import agent  # noqa: E402
import muse_agent_audit as audit  # noqa: E402
import muse_contract as contract  # noqa: E402
from muse_agent_common import APP_VERSION  # noqa: E402

PAGE = (ROOT / "src/page.html").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
GUIDE = (ROOT / "docs/FOR-MUSE.md").read_text(encoding="utf-8")


def make(tmp):
    return agent.LocalAgent(agent.Config(
        roots=[pathlib.Path(tmp)],
        runtime_dir=pathlib.Path(tmp) / "runtime",
        enable_input=True, enable_write=True,
        enable_scripts=True, enable_clipboard=True,
        enable_physical_input_start=True))


class V71CompactUiTests(unittest.TestCase):
    def test_single_dot_and_ordered_small_menu(self):
        self.assertIn('id="controlDot"', PAGE)
        self.assertIn('id="controlMenu"', PAGE)
        self.assertNotIn('id="controlDots"', PAGE)
        # Exactly one dot button at rest: menu rows are labelled rows,
        # not three separate dots.
        self.assertEqual(PAGE.count('class="controlDot"'), 1)
        menu = PAGE[PAGE.index('id="controlMenu"'):]
        menu = menu[:menu.index("</nav>")]
        order = [menu.index(f'id="{name}"') for name in (
            "recoveryBtn", "cmdBtn", "physicalDot", "consentBtn")]
        self.assertEqual(order, sorted(order), menu)
        for label in ("Recovery", "Commands", "Physical input",
                      "Consent details"):
            self.assertIn(label, menu)
        self.assertIn("#controlDot { position:fixed; right:10px; "
                      "top:10px", PAGE)
        self.assertIn("width:min(224px,calc(100vw - 16px))", PAGE)
        self.assertIn("function setControlMenu", PAGE)
        self.assertIn("$('controlDot').addEventListener('click'", PAGE)
        # Physical state is visible on the single dot and menu row.
        self.assertIn("controlDot.dataset.state", PAGE)
        self.assertIn("physicalMenuState", PAGE)

    def test_panels_compact_max_width_height(self):
        # Command panel: anchored top-right, never the old 760px
        # centred slab.
        self.assertIn("#cmdPanel { display:none; position:fixed; "
                      "right:8px; top:38px", PAGE)
        self.assertIn("width:min(420px,calc(100vw - 16px))", PAGE)
        self.assertNotIn("width:min(760px", PAGE)
        self.assertIn("max-height:min(62vh,520px)", PAGE)
        # Consent panel compact, not 520px.
        self.assertIn("width:min(360px,calc(100vw - 16px))", PAGE)
        self.assertNotIn("width:min(520px", PAGE)
        self.assertIn("max-height:min(52vh,420px)", PAGE)
        # Workspace/recovery panel compact too.
        self.assertIn("width:min(380px,calc(100vw - 12px))", PAGE)
        self.assertIn("max-height:min(72vh,620px)", PAGE)
        self.assertNotIn("width:min(460px", PAGE)
        # Consent does not auto-open just because recovery is open.
        self.assertNotIn("body.hud-open #physicalConsent { display:block; }",
                         PAGE)
        # Only one panel at a time.
        self.assertIn("function closeControlPanels", PAGE)

    def test_json_collapsed_by_default(self):
        for details_id, pre_id in (
                ("cmdJsonDetails", "cmdResultJson"),
                ("consentJsonDetails", "physicalConsentJson")):
            match = re.search(
                rf'<details id="{details_id}"[^>]*>(.*?)</details>',
                PAGE, re.S)
            self.assertIsNotNone(match, details_id)
            self.assertNotIn(" open", match.group(0).split(">", 1)[0])
            self.assertIn("<summary>", match.group(1))
            self.assertIn(f'id="{pre_id}"', match.group(1))
        self.assertIn("JSON result", PAGE)
        self.assertIn("Consent JSON", PAGE)
        # JSON text stays in the DOM for the bot even while collapsed.
        self.assertIn("$('cmdResultJson').textContent", PAGE)
        self.assertIn("json.textContent = JSON.stringify", PAGE)

    def test_state_audit_docs_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = make(tmp)
            state = a.direct_state()
            self.assertTrue(state["ui_single_control_dot_top_right"])
            self.assertTrue(state["ui_control_menu_compact"])
            self.assertLessEqual(state["ui_panel_max_width_px"], 420)
            self.assertTrue(state["ui_json_collapsed"])
            self.assertFalse(state["ui_fixed_labels_at_rest"])
            direct = a._technical_audit_runner()._check_direct_primary_no_hud(
                audit._Context(a, {}))
            self.assertEqual(direct["status"], "pass", direct)
        self.assertEqual(APP_VERSION, "v72")
        self.assertEqual(contract.CONTRACT_VERSION, "v72.1")
        self.assertIn("PAGE_VERSION = 'v72'", PAGE)
        self.assertIn("single dot", README.lower())
        self.assertIn("collapsed", README.lower())
        self.assertIn("#controlDot", GUIDE)
        self.assertIn("#controlMenu", GUIDE)
        self.assertNotIn("three small dots", README.lower())


if __name__ == "__main__":
    unittest.main()
