#!/usr/bin/env python3
"""v62: Start/dropdown Expand/Toggle prima di Invoke.

Field evidence: folders ok, Start/Explorer dropdowns not.
Microsoft sources in docs/RESEARCH-DIRECT-SHELL-DROPDOWN.md.
"""
from __future__ import annotations

import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
WORKER = (ROOT / "src" / "muse_uia_worker.ps1").read_text(encoding="utf-8")
DIRECT = (ROOT / "src" / "muse_agent_direct.py").read_text(encoding="utf-8")
RESEARCH = (ROOT / "docs" / "RESEARCH-DIRECT-SHELL-DROPDOWN.md").read_text(
    encoding="utf-8")

import muse_agent_direct as direct_module  # noqa: E402
import muse_contract as contract  # noqa: E402
from muse_agent_common import APP_VERSION, AgentError  # noqa: E402
from muse_agent_direct import DirectMixin  # noqa: E402


class FakeUser32:
    def __init__(self, root_class="CabinetWClass",
                 child_class="Windows.UI.Input.InputSite.WindowClass"):
        self.posts = []
        self.send_input_calls = 0
        self.root_class = root_class
        self.child_class = child_class
        self.on_post = None

    def WindowFromPoint(self, point):
        return 201

    def GetAncestor(self, hwnd, _flag):
        return 200

    def GetWindowThreadProcessId(self, hwnd, pid_ref):
        pid_ref._obj.value = 4242
        return 20

    def GetWindowTextW(self, hwnd, buf, _n):
        buf.value = "Esplora file"
        return len(buf.value)

    def GetClassNameW(self, hwnd, buf, _n):
        value = int(getattr(hwnd, "value", hwnd) or 0)
        buf.value = self.root_class if value == 200 else self.child_class
        return len(buf.value)

    def ScreenToClient(self, hwnd, point_ref):
        return True

    def PostMessageW(self, hwnd, msg, wparam, lparam):
        unwrap = lambda v: int(getattr(v, "value", v) or 0)  # noqa: E731
        self.posts.append((unwrap(hwnd), int(msg),
                           unwrap(wparam), unwrap(lparam)))
        if self.on_post:
            self.on_post(int(msg))
        return True

    def SendInput(self, *args):
        self.send_input_calls += 1
        return 0


class StubAgent(DirectMixin):
    def __init__(self, uia=None, root_class="CabinetWClass"):
        self._user32 = FakeUser32(root_class=root_class)
        self.uia_client = uia
        self._direct_target = None
        self._last_direct = None
        self.start_open = False
        self.uia_calls = []

    def _require_input(self):
        return None

    def _absolute_point(self, x, y, monitor=None):
        return int(x), int(y)

    def _view_bounds(self, monitor=None):
        return {"left": 0, "top": 0, "width": 1920, "height": 1080}

    def _win32_prototypes(self, user32):
        return None

    def _direct_user32(self):
        return self._user32

    @staticmethod
    def _process_name_for_pid(pid):
        return "explorer.exe"

    def _start_open_now(self):
        return self.start_open


def windows():
    return mock.patch.object(direct_module.platform, "system",
                             return_value="Windows")


def no_sleep():
    return mock.patch.object(direct_module.time, "sleep", lambda *_: None)


class StartToggleTests(unittest.TestCase):
    def test_start_toggle_first_opens_no_invoke(self):
        agent = StubAgent(root_class="Shell_TrayWnd")

        class Uia:
            def point_action(self, x, y, mode, **kw):
                agent.uia_calls.append(kw.get("pattern"))
                agent.start_open = True
                return {"acted": True, "method": "toggle",
                        "name": "Start", "role": "Button",
                        "automation_id": "StartButton",
                        "class_name": "StartButton", "native_handle": 0,
                        "process_id": 4242, "is_start": True,
                        "is_dropdown": True,
                        "patterns": ["Toggle", "Invoke"],
                        "effect_verified": True,
                        "attempts": ["point:toggle:toggle:effect=True"],
                        "candidates": []}
        agent.uia_client = Uia()
        with windows(), no_sleep():
            result = agent.direct_click(786, 1048, monitor="1")
        self.assertEqual(result["method"], "uia-toggle")
        self.assertEqual(agent.uia_calls, [None])
        self.assertEqual(agent._user32.posts, [])
        self.assertEqual(agent._user32.send_input_calls, 0)
        self.assertIn("Start open", result["toast"])

    def test_start_order_toggle_expand_legacy_invoke(self):
        agent = StubAgent(root_class="Shell_TrayWnd")

        class Uia:
            def point_action(self, x, y, mode, **kw):
                pattern = kw.get("pattern") or "toggle"
                agent.uia_calls.append(pattern)
                if pattern == "invoke":
                    agent.start_open = True
                return {"acted": True,
                        "method": "legacy-default-action"
                        if pattern == "legacy" else pattern,
                        "name": "Start", "role": "Button",
                        "automation_id": "StartButton",
                        "class_name": "StartButton", "native_handle": 0,
                        "process_id": 4242, "is_start": True,
                        "is_dropdown": True,
                        "patterns": ["Toggle", "ExpandCollapse",
                                     "LegacyIAccessible", "Invoke"],
                        "effect_verified": pattern == "invoke",
                        "attempts": [f"point:{pattern}:ok"],
                        "candidates": []}
        agent.uia_client = Uia()
        with windows(), no_sleep():
            result = agent.direct_click(786, 1048, monitor="1")
        self.assertEqual(agent.uia_calls,
                         ["toggle", "probe", "expand", "probe",
                          "legacy", "probe", "invoke"])
        self.assertEqual([s["method"] for s in result["strategies"]],
                         ["uia-toggle", "uia-expand", "uia-legacy",
                          "uia-invoke"])
        self.assertEqual(agent._user32.send_input_calls, 0)


class ExplorerDropdownTests(unittest.TestCase):
    def _dropdown_uia(self, agent, *, effect=True, probe_state=None):
        class Uia:
            def point_action(self, x, y, mode, **kw):
                pattern = kw.get("pattern")
                agent.uia_calls.append(pattern)
                if pattern == "probe":
                    return {"acted": False, "method": "probe",
                            "name": "Ordina", "role": "SplitButton",
                            "automation_id": "SortButton",
                            "class_name": "DropDownButton",
                            "native_handle": 201, "process_id": 4242,
                            "is_dropdown": True,
                            "patterns": ["ExpandCollapse", "Invoke"],
                            "state": probe_state or {
                                "expand_collapse": "Collapsed"},
                            "attempts": ["point:probe:ok"],
                            "candidates": []}
                return {"acted": True, "method": "expand",
                        "name": "Ordina", "role": "SplitButton",
                        "automation_id": "SortButton",
                        "class_name": "DropDownButton",
                        "native_handle": 201, "process_id": 4242,
                        "is_dropdown": True,
                        "patterns": ["ExpandCollapse", "Invoke"],
                        "pattern_order": ["expand", "toggle", "legacy",
                                          "invoke", "select"],
                        "state_before": {"expand_collapse": "Collapsed"},
                        "state_after": {
                            "expand_collapse": "Expanded" if effect
                            else "Collapsed"},
                        "effect_verified": effect,
                        "attempts": ["point:expand:expand:effect="
                                     + str(effect)],
                        "candidates": []}
        return Uia()

    def test_explorer_dropdown_expand_verified_toast_diag(self):
        agent = StubAgent()
        agent.uia_client = self._dropdown_uia(agent, effect=True)
        with windows(), no_sleep():
            result = agent.direct_click(500, 80, monitor="1")
        self.assertEqual(result["method"], "uia-expand")
        self.assertTrue(result["verified"])
        self.assertEqual(result["effect"]["verification"],
                         "state-verified")
        self.assertIn("SplitButton/Ordina", result["toast"])
        self.assertIn("ExpandCollapse,Invoke", result["toast"])
        self.assertEqual(agent._user32.posts, [])
        self.assertEqual(agent._user32.send_input_calls, 0)

    def test_dropdown_no_effect_postmessage_probe_opens(self):
        agent = StubAgent()
        agent.uia_client = self._dropdown_uia(
            agent, effect=False,
            probe_state={"expand_collapse": "Expanded"})
        with windows(), no_sleep():
            result = agent.direct_click(500, 80, monitor="1")
        self.assertEqual(result["method"], "postmessage-mouse")
        self.assertTrue(result["verified"])
        msgs = [p[1] for p in agent._user32.posts]
        self.assertEqual(msgs[0], 0x0200)  # WM_MOUSEMOVE hover mirato
        self.assertIn(0x0201, msgs)
        self.assertEqual(agent.uia_calls, [None, "probe"])
        self.assertEqual(agent._user32.send_input_calls, 0)

    def test_dropdown_no_effect_explicit_error_diag(self):
        agent = StubAgent()
        agent.uia_client = self._dropdown_uia(agent, effect=False)
        with windows(), no_sleep():
            with self.assertRaises(AgentError) as ctx:
                agent.direct_click(500, 80, monitor="1")
        details = ctx.exception.details
        self.assertEqual(details["kind"], "direct_no_effect")
        self.assertIn("SplitButton Ordina", details["toast"])
        self.assertIn("ExpandCollapse,Invoke", details["toast"])
        self.assertEqual([s["method"] for s in details["strategies"]],
                         ["uia-expand", "postmessage-mouse"])
        self.assertFalse(details["mouse_used"])


class WorkerOrderTests(unittest.TestCase):
    def test_worker_pattern_order_state_verify(self):
        self.assertIn("function Get-PointPatternInfo", WORKER)
        self.assertIn("function Invoke-PointPatternOnce", WORKER)
        self.assertIn("@('expand','toggle','legacy','invoke','select')",
                      WORKER)
        self.assertIn("elseif ($isStartCand) { $kinds = @('toggle') }",
                      WORKER)
        self.assertIn("$pattern.Collapse(); $method = 'collapse'",
                      WORKER)
        self.assertIn("effect_verified", WORKER)
        self.assertIn("is_dropdown", WORKER)
        self.assertIn("pattern_order", WORKER)
        self.assertEqual(DIRECT.count("user32.SendInput("), 1)  # keyboard-only Start v62

    def test_research_primary_sources(self):
        for needle in (
                "uiauto-supportsplitbuttoncontroltype",
                "dropdownbuttonautomationpeer",
                "menuitemautomationpeer.getpattern",
                "uiauto-accessingmsaaservers",
                "nf-winuser-postmessagea",
                "nf-winuser-sendinput",
                "StartMenuExperienceHost"):
            self.assertIn(needle, RESEARCH)

    def test_direct_state_v62(self):
        state = StubAgent().direct_state()
        self.assertEqual(state["start_strategies"][:4],
                         ["uia-toggle", "uia-expand", "uia-legacy",
                          "uia-invoke"])
        self.assertEqual(state["dropdown_pattern_order"],
                         ["expand", "toggle", "legacy", "invoke",
                          "select"])
        self.assertTrue(state["dropdown_effect_verified"])

    def test_version_v62(self):
        self.assertEqual(APP_VERSION, "v81")
        self.assertEqual(contract.CONTRACT_VERSION, "v81.1")
        self.assertIn("PAGE_VERSION = 'v81'", PAGE)
        self.assertIn("<title>MUSE//CONTROL v81</title>", PAGE)


if __name__ == "__main__":
    unittest.main()
