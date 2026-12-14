#!/usr/bin/env python3
"""v62: pipeline clic diretto Start pagina->server.

Bug reali v62: rilevatore Start sempre None (self in classmethod),
Legacy mai instradata (pattern kwarg ingoiato), attesa toggle breve
con rischio doppio toggle, diagnostica soppressa in pagina.
"""
from __future__ import annotations

import ast
import ctypes
import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
WORKER = (ROOT / "src" / "muse_uia_worker.ps1").read_text(encoding="utf-8")
DIRECT = (ROOT / "src" / "muse_agent_direct.py").read_text(encoding="utf-8")
SHELL = (ROOT / "src" / "muse_agent_shell.py").read_text(encoding="utf-8")

import muse_agent_direct as direct_module  # noqa: E402
import muse_agent_shell as shell_module  # noqa: E402
import muse_contract as contract  # noqa: E402
from muse_agent_common import APP_VERSION, AgentError  # noqa: E402
from muse_agent_direct import DirectMixin  # noqa: E402
from muse_agent_shell import ShellMixin  # noqa: E402
from muse_uia import UIAClient  # noqa: E402

WM_LBUTTONDOWN = 0x0201
WM_SYSCOMMAND = 0x0112


class FakeTrayUser32:
    def __init__(self, agent_ref=None):
        self.posts = []
        self.send_input_calls = 0
        self.agent_ref = agent_ref

    def WindowFromPoint(self, point):
        return 201

    def GetAncestor(self, hwnd, _flag):
        return 200

    def IsWindow(self, hwnd):
        return int(getattr(hwnd, "value", hwnd) or 0) in (200, 201)

    def GetWindowThreadProcessId(self, hwnd, pid_ref):
        pid_ref._obj.value = 4242
        return 20

    def GetWindowTextW(self, hwnd, buf, _n):
        buf.value = ""
        return 0

    def GetClassNameW(self, hwnd, buf, _n):
        value = int(getattr(hwnd, "value", hwnd) or 0)
        buf.value = "Shell_TrayWnd" if value == 200 else "TrayNotifyWnd"
        return len(buf.value)

    def ScreenToClient(self, hwnd, point_ref):
        point_ref._obj.x -= 1920
        point_ref._obj.y -= 876
        return True

    def PostMessageW(self, hwnd, msg, wparam, lparam):
        unwrap = lambda v: int(getattr(v, "value", v) or 0)  # noqa: E731
        self.posts.append(
            (unwrap(hwnd), int(msg), unwrap(wparam), unwrap(lparam)))
        return True

    def SendInput(self, *args):
        self.send_input_calls += 1
        return 0


class StubAgent(DirectMixin):
    def __init__(self, uia=None):
        self._user32 = FakeTrayUser32(agent_ref=self)
        self.uia_client = uia
        self._direct_target = None
        self._last_direct = None
        self.start_open = False
        self.start_polls = 0
        self.open_after_polls = None
        self.uia_calls = []

    def _require_input(self):
        return None

    def _absolute_point(self, x, y, monitor=None):
        return 1920 + int(x), -156 + int(y)

    def _view_bounds(self, monitor=None):
        return {"left": 1920, "top": -156, "width": 1920, "height": 1080}

    def _win32_prototypes(self, user32):
        return None

    def _direct_user32(self):
        return self._user32

    @staticmethod
    def _process_name_for_pid(pid):
        return "explorer.exe"

    def _start_open_now(self):
        self.start_polls += 1
        if self.open_after_polls is not None and \
                self.start_polls >= self.open_after_polls:
            self.start_open = True
        return self.start_open


def windows():
    return mock.patch.object(direct_module.platform, "system",
                             return_value="Windows")


def start_uia(agent, *, invoke_acts=True, legacy_acts=False,
              open_on=None, raise_on_legacy=False):
    class Uia:
        def point_action(self, x, y, mode, **kw):
            agent.uia_calls.append((x, y, mode, kw.get("pattern")))
            pattern = kw.get("pattern")
            if pattern == "legacy" and raise_on_legacy:
                raise TypeError("boom legacy")
            acted = legacy_acts if pattern == "legacy" else invoke_acts
            if acted and open_on == (pattern or "toggle"):
                agent.start_open = True
            return {"acted": acted,
                    "method": "legacy-default-action"
                    if pattern == "legacy" else (pattern or "toggle"),
                    "name": "Start", "role": "Button",
                    "automation_id": "StartButton",
                    "class_name": "StartButton",
                    "native_handle": 0, "process_id": 4242,
                    "is_start": True,
                    "bounds": {"x": 2682, "y": 868,
                               "width": 48, "height": 48},
                    "attempts": [f"point:{pattern or 'toggle'}:ok"],
                    "patterns": ["Toggle", "ExpandCollapse",
                                 "LegacyIAccessible", "Invoke"],
                    "is_dropdown": True,
                    "candidates": [{"name": "Start", "role": "Button",
                                    "is_start": True}]}
    return Uia()


class ShellDetectorTests(unittest.TestCase):
    def test_visible_shell_windows_classmethod_no_self_nameerror(self):
        """Regressione radice: self in classmethod -> detector None."""
        tree = ast.parse(SHELL)
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and \
                    node.name == "_visible_shell_windows":
                names = {n.id for n in ast.walk(node)
                         if isinstance(n, ast.Name)}
                self.assertNotIn("self", names)
                break
        else:
            self.fail("_visible_shell_windows assente")

        class FakeUser32:
            def GetForegroundWindow(self):
                return 123

            def EnumWindows(self, callback, _lparam):
                return bool(callback(123, 0))

            def IsWindowVisible(self, hwnd):
                return True

            def GetWindowRect(self, hwnd, rect_ref):
                rect = rect_ref._obj
                rect.left, rect.top, rect.right, rect.bottom = \
                    1920, 100, 2600, 900
                return True

            def GetClassNameW(self, hwnd, buf, _n):
                buf.value = "Windows.UI.Core.CoreWindow"
                return len(buf.value)

            def GetWindowThreadProcessId(self, hwnd, pid_ref):
                pid_ref._obj.value = 777
                return 1

        class FakeDwm:
            def DwmGetWindowAttribute(self, *args):
                return 1

        class Agent(ShellMixin):
            @staticmethod
            def _win32_prototypes(user32):
                return None

            @staticmethod
            def _process_name_for_pid(pid):
                return "StartMenuExperienceHost.exe"

        fake_windll = SimpleNamespace(
            user32=FakeUser32(), dwmapi=FakeDwm())
        with mock.patch.object(shell_module.platform, "system",
                               return_value="Windows"), \
                mock.patch.object(ctypes, "windll", fake_windll,
                                  create=True), \
                mock.patch.object(
                    ctypes, "WINFUNCTYPE",
                    lambda *a: (lambda fn: fn), create=True):
            found = Agent._visible_shell_windows()
        self.assertEqual([w["surface"] for w in found], ["start"])
        self.assertTrue(Agent._windows_enumeration_ok)


class PointActionPlumbingTests(unittest.TestCase):
    def test_pattern_legacy_reaches_worker_params(self):
        client = UIAClient(is_windows=True)
        captured = {}

        def fake_request(op, params, timeout):
            captured.update(op=op, params=params)
            return {"acted": True, "method": "legacy-default-action"}

        client._worker_request = fake_request
        client._worker_disabled = lambda: False
        result = client.point_action(2706, 892, "left", pattern="legacy")
        self.assertTrue(result["acted"])
        self.assertEqual(captured["op"], "point_action")
        self.assertEqual(captured["params"]["pattern"], "legacy")
        self.assertEqual(
            (captured["params"]["x"], captured["params"]["y"]),
            (2706, 892))

    def test_worker_one_start_strategy_per_call(self):
        self.assertIn("elseif ($isStartCand) { $kinds = @('toggle') }",
                      WORKER)
        self.assertNotIn("@('invoke','legacy','toggle','select')", WORKER)
        self.assertIn("$forcedPattern", WORKER)


class DirectStartPipelineTests(unittest.TestCase):
    def test_delayed_open_stops_no_double_toggle(self):
        """Invoke apre con ritardo: attesa lo vede, Legacy/Post/Sys mai."""
        agent = StubAgent()
        agent.uia_client = start_uia(agent, invoke_acts=True,
                                     legacy_acts=True)
        # start_before = poll 1 (chiuso); apre al poll 12 (~550 ms).
        agent.open_after_polls = 12
        with windows():
            result = agent.direct_click(786, 1048, monitor="1")
        self.assertTrue(result["verified"])
        self.assertEqual(result["method"], "uia-toggle")
        self.assertEqual([s["method"] for s in result["strategies"]],
                         ["uia-toggle"])
        self.assertEqual(agent.uia_calls, [(2706, 892, "left", None)])
        self.assertEqual(agent._user32.posts, [])
        self.assertEqual(agent._user32.send_input_calls, 0)
        self.assertIn("Start open", result["toast"])
        self.assertEqual(agent._last_direct["method"], "uia-toggle")
        self.assertEqual(result["strategies"][0]["wait_ms"], 800)

    def test_legacy_actually_invoked_after_invoke_noop(self):
        agent = StubAgent()
        agent.uia_client = start_uia(
            agent, invoke_acts=True, legacy_acts=True, open_on="legacy")
        with windows(), mock.patch.object(
                direct_module.time, "sleep", lambda *_: None):
            result = agent.direct_click(786, 1048, monitor="1")
        self.assertEqual(result["method"], "uia-legacy")
        self.assertEqual(agent.uia_calls[-1][3], "legacy")
        self.assertEqual(agent._user32.posts, [])

    def test_uia_exception_diagnostic_not_swallowed(self):
        agent = StubAgent()
        agent.uia_client = start_uia(
            agent, invoke_acts=True, legacy_acts=True,
            raise_on_legacy=True)
        with windows(), mock.patch.object(
                direct_module.time, "sleep", lambda *_: None):
            with self.assertRaises(AgentError) as ctx:
                agent.direct_click(786, 1048, monitor="1")
        details = ctx.exception.details
        self.assertEqual(details["kind"], "direct_no_effect")
        legacy = [s for s in details["strategies"]
                  if s["method"] == "uia-legacy"][0]
        self.assertFalse(legacy["acted"])
        self.assertTrue(any("boom legacy" in str(a)
                            for a in legacy["attempts"]))
        self.assertIn("NO EFFECT", details["toast"])
        self.assertEqual(agent._last_direct["method"], "direct_no_effect")
        # PostMessage + SC_TASKLIST comunque tentati dopo Legacy.
        msgs = [p[1] for p in agent._user32.posts]
        self.assertIn(WM_LBUTTONDOWN, msgs)
        self.assertIn(WM_SYSCOMMAND, msgs)
        self.assertEqual(agent._user32.send_input_calls, 2)  # keyboard-only

    def test_direct_state_toast_wait_last(self):
        agent = StubAgent()
        state = agent.direct_state()
        self.assertEqual(state["start_wait_ms"], 800)
        self.assertTrue(state["direct_toast"])
        self.assertIn("last_direct", state)


class PageToastTests(unittest.TestCase):
    def test_toast_log_pending_error_details(self):
        for needle in ('id="directToast"', 'id="wsDirectLog"',
                       "function showDirectToast",
                       "function noteDirectPending",
                       "function noteDirectResult",
                       "function noteDirectError",
                       "noteDirectPending(snapshot)",
                       "noteDirectResult(entry.payload, result)",
                       "noteDirectError(entry.payload, error)",
                       "err.details = detail",
                       "waiting for strategies",
                       "Last direct:",
                       "errorEl.style.display = 'none'"):
            self.assertIn(needle, PAGE)
        # Toast visibile anche HUD chiuso: non nella lista display:none.
        hud_rule = PAGE.split("body.hud-closed", 1)[1].split("}", 1)[0]
        self.assertNotIn("directToast", hud_rule)
        self.assertEqual(DIRECT.count("user32.SendInput("), 1)  # keyboard-only Start v62

    def test_version_v62(self):
        self.assertEqual(APP_VERSION, "v76")
        self.assertEqual(contract.CONTRACT_VERSION, "v76.1")
        self.assertIn("PAGE_VERSION = 'v76'", PAGE)
        self.assertIn("<title>MUSE//CONTROL v76</title>", PAGE)


if __name__ == "__main__":
    unittest.main()
