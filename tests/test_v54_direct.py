#!/usr/bin/env python3
"""v55 redesign: diretto invisibile primario, HUD solo recupero.

Design rule: it must not move the user's mouse, and
scrivere usava l'HUD. Deve usare il PC come navigando su
internet: clic/scrittura diretti sull'immagine, HUD solo
recupero se si incanta/forzare spostamenti finestre.
"""
from __future__ import annotations

import pathlib
import re
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
WORKER = (ROOT / "src" / "muse_uia_worker.ps1").read_text(
    encoding="utf-8")
DIRECT = (ROOT / "src" / "muse_agent_direct.py").read_text(
    encoding="utf-8")

import muse_agent_direct as direct_module  # noqa: E402
import muse_contract as contract  # noqa: E402
from muse_agent_common import (  # noqa: E402
    APP_VERSION, DIRECT_ACTIONS, SUPPORTED_ACTIONS, AgentError)
from muse_agent_direct import DirectMixin  # noqa: E402


class FakeUser32:
    def __init__(self, title="Senza titolo - Blocco note",
                 process_pid=42):
        self.title = title
        self.pid = process_pid
        self.posts = []
        self.send_input_calls = 0

    def WindowFromPoint(self, point):
        return 201

    def GetAncestor(self, hwnd, _flag):
        return 200

    def IsWindow(self, hwnd):
        return int(getattr(hwnd, 'value', hwnd) or 0) in (200, 201)

    def GetWindowThreadProcessId(self, hwnd, pid_ref):
        pid_ref._obj.value = self.pid
        return 20

    def GetWindowTextW(self, hwnd, buf, _n):
        buf.value = self.title if int(getattr(hwnd, "value", hwnd) or 0) == 200 else ""
        return len(buf.value)

    def GetClassNameW(self, hwnd, buf, _n):
        buf.value = "Notepad" if int(getattr(hwnd, "value", hwnd) or 0) == 200 else "Edit"
        return len(buf.value)

    def ScreenToClient(self, hwnd, point_ref):
        point_ref._obj.x -= 100
        point_ref._obj.y -= 50
        return True

    def PostMessageW(self, hwnd, msg, wparam, lparam):
        unwrap = lambda v: int(getattr(v, "value", v) or 0)
        self.posts.append((unwrap(hwnd), int(msg),
                           unwrap(wparam), unwrap(lparam)))
        return True

    def SendInput(self, *args):
        self.send_input_calls += 1
        return 0


class StubAgent(DirectMixin):
    def __init__(self, user32=None, uia=None, process="notepad"):
        self._user32 = user32 or FakeUser32()
        self.uia_client = uia
        self._process = process
        self._direct_target = None

    def _require_input(self):
        return None

    def _absolute_point(self, x, y, monitor=None):
        return int(x), int(y)

    def _win32_prototypes(self, user32):
        return None

    def _direct_user32(self):
        return self._user32

    @staticmethod
    def _process_name_for_pid(pid):
        return "notepad"

    def _foreground_identity(self):
        return {"native_handle": 999, "process_name": "brave",
                "title": "Chat", "window_key": "hwnd:999"}


def windows():
    return mock.patch.object(direct_module.platform, "system",
                             return_value="Windows")


class DirectClickTests(unittest.TestCase):
    def test_uia_pattern_no_mouse_no_hud(self):
        class Uia:
            def point_action(self, x, y, mode, **kw):
                assert mode == "left"
                return {"acted": True, "method": "invoke",
                        "name": "Salva", "role": "Button",
                        "automation_id": "Save", "native_handle": 201}
        agent = StubAgent(uia=Uia())
        with windows():
            result = agent.direct_click(300, 200)
        self.assertTrue(result["verified"])
        self.assertEqual(result["method"], "uia-invoke")
        self.assertFalse(result["mouse_used"])
        self.assertFalse(result["cursor_moved"])
        self.assertFalse(result["hud_used"])
        self.assertFalse(result["physical_armed"])
        self.assertEqual(agent._user32.posts, [])
        self.assertEqual(agent._user32.send_input_calls, 0)
        self.assertEqual(result["target"]["process_name"], "notepad")

    def test_postmessage_fallback_child_hwnd(self):
        agent = StubAgent(uia=None)
        with windows():
            result = agent.direct_click(300, 200, double=True)
        msgs = [p[1] for p in agent._user32.posts]
        self.assertEqual(msgs, [0x0200, 0x0201, 0x0202, 0x0203, 0x0202])
        self.assertTrue(all(p[0] == 201
                            for p in agent._user32.posts))
        # client coords: 300-100, 200-50
        self.assertEqual(agent._user32.posts[0][3],
                         (150 << 16) | 200)
        self.assertEqual(result["method"], "postmessage-mouse")
        self.assertFalse(result["mouse_used"])

    def test_right_click_contextmenu_never_invoke(self):
        class Uia:
            def point_action(self, x, y, mode, **kw):
                return {"acted": False, "method": "no-pattern"}
        agent = StubAgent(uia=Uia())
        with windows():
            agent.direct_click(10, 10, button="right")
        msgs = [p[1] for p in agent._user32.posts]
        self.assertIn(0x0204, msgs)  # WM_RBUTTONDOWN
        self.assertIn(0x007B, msgs)  # WM_CONTEXTMENU

    def test_brave_under_point_refused_zero_input(self):
        user32 = FakeUser32(title="MUSE//CONTROL v55")
        agent = StubAgent(user32=user32)
        agent._process_name_for_pid = staticmethod(lambda pid: "brave")
        with windows():
            with self.assertRaises(AgentError) as ctx:
                agent.direct_click(10, 10)
        self.assertEqual(ctx.exception.details["kind"],
                         "direct_forbidden_target")
        self.assertEqual(user32.posts, [])

    def test_drag_and_scroll_postmessage(self):
        agent = StubAgent()
        with windows():
            drag = agent.direct_drag(100, 100, 300, 260)
            scroll = agent.direct_scroll(200, 200, delta_y=120)
        self.assertEqual(drag["method"], "postmessage-drag")
        self.assertFalse(drag["mouse_used"])
        msgs = [p[1] for p in agent._user32.posts]
        self.assertIn(0x0200, msgs)   # WM_MOUSEMOVE
        self.assertIn(0x020A, msgs)   # WM_MOUSEWHEEL
        wheel = [p for p in agent._user32.posts if p[1] == 0x020A][0]
        self.assertEqual((wheel[2] >> 16) & 0xFFFF, (-120) & 0xFFFF)
        self.assertEqual(scroll["method"], "postmessage-wheel")


class DirectKeyboardTests(unittest.TestCase):
    def _clicked_agent(self):
        agent = StubAgent()
        with windows():
            agent.direct_click(300, 200)
        agent._user32.posts.clear()
        return agent

    def test_type_to_last_direct_click_wm_char(self):
        agent = self._clicked_agent()
        with windows():
            result = agent.direct_type("Ciao\n")
        chars = [p[2] for p in agent._user32.posts if p[1] == 0x0102]
        self.assertEqual(chars, [ord(c) for c in "Ciao"] + [0x0D])
        self.assertTrue(all(p[0] == 201
                            for p in agent._user32.posts))
        self.assertEqual(result["typed_chars"], 5)
        self.assertEqual(result["leak_chars"], 0)
        self.assertFalse(result["mouse_used"])
        self.assertFalse(result["hud_used"])

    def test_shortcut_ctrl_s(self):
        agent = self._clicked_agent()
        with windows():
            result = agent.direct_key("ctrl+s")
        msgs = [(p[1], p[2]) for p in agent._user32.posts]
        self.assertIn((0x0100, 0x11), msgs)
        self.assertIn((0x0100, ord("S")), msgs)
        self.assertEqual(result["leak_chars"], 0)

    def test_no_target_brave_foreground_zero_leak(self):
        agent = StubAgent()
        with windows():
            with self.assertRaises(AgentError) as ctx:
                agent.direct_type("segreto")
        self.assertEqual(ctx.exception.details["leak_chars"], 0)
        self.assertEqual(agent._user32.posts, [])


class ContractAndPageTests(unittest.TestCase):
    def test_version_and_actions(self):
        self.assertEqual(APP_VERSION, "v72")
        self.assertEqual(contract.CONTRACT_VERSION, "v72.1")
        for action in DIRECT_ACTIONS:
            self.assertIn(action, SUPPORTED_ACTIONS)
            self.assertIn(action, contract.ACTION_CONTRACTS)
            self.assertTrue(
                contract.ACTION_CONTRACTS[action]["verified_required"])

    def test_no_sendinput_in_direct_module(self):
        self.assertEqual(DIRECT.count("user32.SendInput("), 1)
        self.assertTrue("SetCursorPos" not in DIRECT, "SetCursorPos")

    def test_worker_point_action_from_point(self):
        self.assertTrue("function Invoke-PointAction" in WORKER, "function Invoke-PointAction")
        self.assertTrue("AutomationElement]::FromPoint" in WORKER, "AutomationElement]::FromPoint")
        self.assertTrue("'point_action'" in WORKER, "'point_action'")
        for pattern in ("Invoke-PatternOnce", "ScrollPattern",
                        "SetFocus"):
            self.assertTrue(pattern in WORKER, pattern)

    def test_page_default_only_monitor_recovery(self):
        self.assertTrue('<body class="hud-closed">' in PAGE, '<body class="hud-closed">')
        self.assertTrue('id="recoveryBtn"' in PAGE, 'id="recoveryBtn"')
        self.assertTrue("body.hud-closed" in PAGE, "body.hud-closed")
        self.assertTrue("let hudOpen = false;" in PAGE, "let hudOpen = false;")
        # overlay semantico off di default
        self.assertTrue(
            "storageGet('muse-control-overlay-v72') === '1'" in PAGE, 
            "storageGet('muse-control-overlay-v72') === '1'")

    def test_page_primary_direct_gestures(self):
        for needle in ("action:'direct_click'", "action:'direct_drag'",
                       "'direct_scroll'", "action:'direct_type'",
                       "action:'direct_key'"):
            self.assertTrue(needle in PAGE, needle)
        # scrittura disarmata non bloccata dall'HUD
        self.assertTrue("notePhysicalBlocked('type')" not in PAGE, "notePhysicalBlocked('type')")
        self.assertTrue("notePhysicalBlocked('scroll')" not in PAGE, "notePhysicalBlocked('scroll')")

    def test_audit_check_registered(self):
        audit = (ROOT / "src" / "muse_agent_audit.py").read_text(
            encoding="utf-8")
        self.assertTrue("direct_primary_no_hud" in audit, "direct_primary_no_hud")
        self.assertTrue('"direct_click"' in audit, '"direct_click"')  # forbidden audit


if __name__ == "__main__":
    unittest.main()
