#!/usr/bin/env python3
"""v62: FromPoint Pane -> targeted StartButton tray / dropdown.

Evidenza PC v58: toast Direct left postmessage-mouse Pane
(783,1050)->(2703,894), Start non aperto. Nessun candidato
StartButton da FromPoint, quindi percorso Start mai partito.
"""
from __future__ import annotations

import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
WORKER = (ROOT / "src" / "muse_uia_worker.ps1").read_text(
    encoding="utf-8-sig")
DIRECT = (ROOT / "src" / "muse_agent_direct.py").read_text(encoding="utf-8")
UIA = (ROOT / "src" / "muse_uia.py").read_text(encoding="utf-8")

import muse_agent_direct as direct_module  # noqa: E402
import muse_contract as contract  # noqa: E402
from muse_agent_common import APP_VERSION, AgentError  # noqa: E402
from muse_agent_direct import DirectMixin  # noqa: E402


class FakeUser32:
    def __init__(self, root_class="Shell_TrayWnd"):
        self.posts = []
        self.send_input_calls = 0
        self.root_class = root_class

    def WindowFromPoint(self, point):
        return 201

    def GetAncestor(self, hwnd, _flag):
        return 200

    def GetWindowThreadProcessId(self, hwnd, pid_ref):
        pid_ref._obj.value = 4242
        return 20

    def GetWindowTextW(self, hwnd, buf, _n):
        buf.value = ""
        return 0

    def GetClassNameW(self, hwnd, buf, _n):
        value = int(getattr(hwnd, "value", hwnd) or 0)
        buf.value = (self.root_class if value == 200 else
                     "Windows.UI.Input.InputSite.WindowClass")
        return len(buf.value)

    def ScreenToClient(self, hwnd, point_ref):
        return True

    def PostMessageW(self, hwnd, msg, wparam, lparam):
        unwrap = lambda v: int(getattr(v, "value", v) or 0)  # noqa: E731
        self.posts.append((unwrap(hwnd), int(msg),
                           unwrap(wparam), unwrap(lparam)))
        return True

    def SendInput(self, *args):
        self.send_input_calls += 1
        return 0


class StubAgent(DirectMixin):
    def __init__(self, root_class="Shell_TrayWnd"):
        self._user32 = FakeUser32(root_class)
        self.uia_client = None
        self._direct_target = None
        self._last_direct = None
        self.start_open = False
        self.uia_calls = []

    def _require_input(self):
        return None

    def _absolute_point(self, x, y, monitor=None):
        # Evidenza reale: vista (783,1050) -> assoluto (2703,894).
        return int(x) + 1920, int(y) - 156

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
        return self.start_open


def windows():
    return mock.patch.object(direct_module.platform, "system",
                             return_value="Windows")


def no_sleep():
    return mock.patch.object(direct_module.time, "sleep", lambda *_: None)


TARGETED = {
    "searched": True, "kind": "tray-start", "root_handle": 200,
    "root_class": "Shell_TrayWnd", "child_handle": 201,
    "method": "findfirst-automation-id-startbutton", "visited": 0,
    "found": 1, "accepted": 1, "start_accepted": True,
    "dropdown_accepted": False, "near_margin_px": 32,
    "candidates": [{
        "name": "Start", "role": "Button", "automation_id": "StartButton",
        "class_name": "StartButton", "is_start": True,
        "is_dropdown": True, "source": "targeted-tray",
        "accepted": True, "distance_px": 2.0,
        "bounds": {"x": 2678, "y": 846, "width": 48, "height": 48},
        "patterns": ["Toggle"]}],
    "error": "",
}


class TargetedStartTests(unittest.TestCase):
    def test_pane_from_point_targeted_start_toggle_opens(self):
        agent = StubAgent()

        class Uia:
            def point_action(self, x, y, mode, **kw):
                agent.uia_calls.append((x, y, kw))
                agent.start_open = True
                return {
                    "acted": True, "method": "toggle", "name": "Start",
                    "role": "Button", "automation_id": "StartButton",
                    "class_name": "StartButton", "native_handle": 0,
                    "process_id": 4242, "is_start": True,
                    "is_dropdown": True, "patterns": ["Toggle"],
                    "effect_verified": True,
                    "resolution": "targeted-tray",
                    "targeted_search": TARGETED,
                    "attempts": ["point:toggle:toggle:effect=True"],
                    "candidates": [
                        {"name": "", "role": "Pane", "is_start": False,
                         "accepted": True, "source": "from-point"},
                        TARGETED["candidates"][0]]}
        agent.uia_client = Uia()
        with windows(), no_sleep():
            result = agent.direct_click(783, 1050, monitor="1")
        self.assertEqual(result["method"], "uia-toggle")
        self.assertIn("Start open", result["toast"])
        self.assertEqual(agent._user32.posts, [])
        self.assertEqual(agent._user32.send_input_calls, 0)
        x, y, kw = agent.uia_calls[0]
        self.assertEqual((x, y), (2703, 894))
        self.assertEqual(kw["root_handle"], 200)
        self.assertEqual(kw["child_handle"], 201)
        self.assertEqual(kw["root_class"], "Shell_TrayWnd")
        diag = result["diagnostics"]["element"]
        self.assertEqual(diag["resolution"], "targeted-tray")
        self.assertTrue(diag["targeted_search"]["start_accepted"])

    def test_targeted_start_no_effect_never_postmessage_success(self):
        agent = StubAgent()

        class Uia:
            def point_action(self, x, y, mode, **kw):
                pattern = kw.get("pattern") or "toggle"
                return {
                    "acted": True, "method": pattern, "name": "Start",
                    "role": "Button", "automation_id": "StartButton",
                    "class_name": "StartButton", "native_handle": 0,
                    "process_id": 4242, "is_start": True,
                    "is_dropdown": True, "patterns": ["Toggle"],
                    "effect_verified": False,
                    "resolution": "targeted-tray",
                    "targeted_search": TARGETED,
                    "attempts": [f"point:{pattern}:ok"],
                    "candidates": [TARGETED["candidates"][0]]}
        agent.uia_client = Uia()
        with windows(), no_sleep():
            with self.assertRaises(AgentError) as ctx:
                agent.direct_click(783, 1050, monitor="1")
        self.assertEqual(ctx.exception.details["kind"], "direct_no_effect")
        self.assertFalse(ctx.exception.details["mouse_used"])
        methods = [s["method"] for s in ctx.exception.details["strategies"]]
        self.assertEqual(methods[:4], ["uia-toggle", "uia-expand",
                                       "uia-legacy", "uia-invoke"])

    def test_explorer_pane_targeted_dropdown_expand(self):
        agent = StubAgent(root_class="CabinetWClass")
        agent._absolute_point = lambda x, y, monitor=None: (int(x), int(y))

        class Uia:
            def point_action(self, x, y, mode, **kw):
                agent.uia_calls.append(kw)
                return {
                    "acted": True, "method": "expand", "name": "Ordina",
                    "role": "SplitButton", "automation_id": "SortButton",
                    "class_name": "DropDownButton", "native_handle": 201,
                    "process_id": 4242, "is_start": False,
                    "is_dropdown": True,
                    "patterns": ["ExpandCollapse", "Invoke"],
                    "effect_verified": True,
                    "resolution": "targeted-window",
                    "targeted_search": {
                        "searched": True, "kind": "explorer-dropdown",
                        "found": 1, "accepted": 1,
                        "dropdown_accepted": True, "candidates": []},
                    "attempts": ["point:expand:expand:effect=True"],
                    "candidates": []}
        agent.uia_client = Uia()
        with windows(), no_sleep():
            result = agent.direct_click(500, 80, monitor="1")
        self.assertEqual(result["method"], "uia-expand")
        self.assertEqual(agent.uia_calls[0]["root_class"], "CabinetWClass")
        self.assertEqual(agent._user32.posts, [])


class WorkerTargetedTests(unittest.TestCase):
    def test_worker_targeted_search_contract(self):
        for needle in (
                "function Find-TargetedPointCandidates",
                "AutomationIdProperty",
                "'StartButton'",
                "TreeScope]::Descendants",
                "findfirst-automation-id-startbutton",
                "raw-subtree-walk",
                "targeted-tray", "targeted-window",
                "near_margin_px = 32",
                "distance -le 32",
                "start_accepted", "dropdown_accepted",
                "targeted_search = $targetedDiag",
                "Shell_SecondaryTrayWnd", "CabinetWClass"):
            self.assertIn(needle, WORKER)
        self.assertEqual(DIRECT.count("user32.SendInput("), 1)  # solo keyboard-only Win/Ctrl+Esc v62

    def test_client_passes_window_context(self):
        for needle in ("root_handle: int = 0", '"root_handle": int(',
                       '"root_class": str(', '"process_name": str('):
            self.assertIn(needle, UIA)

    def test_direct_state_and_version_v62(self):
        state = StubAgent().direct_state()
        self.assertTrue(state["start_targeted_search"])
        self.assertTrue(state["dropdown_targeted_search"])
        self.assertEqual(state["targeted_near_margin_px"], 32)
        self.assertEqual(APP_VERSION, "v72")
        self.assertEqual(contract.CONTRACT_VERSION, "v72.1")
        self.assertIn("PAGE_VERSION = 'v72'", PAGE)
        self.assertIn("<title>MUSE//CONTROL v72</title>", PAGE)




class PointerResearchTests(unittest.TestCase):
    def test_pointer_struct_sizes_and_sequence(self):
        import ctypes
        import muse_pointer as pointer
        self.assertEqual(ctypes.sizeof(pointer.POINTER_INFO), 96)
        self.assertEqual(ctypes.sizeof(pointer.POINTER_TOUCH_INFO), 144)
        self.assertEqual(ctypes.sizeof(pointer.POINTER_PEN_INFO), 120)
        self.assertEqual(ctypes.sizeof(pointer.POINTER_TYPE_INFO), 152)
        seq = pointer.tap_sequence(2703, 894)
        flags = [item.pointerInfo.pointerFlags for item in seq]
        self.assertTrue(flags[0] & pointer.POINTER_FLAG_DOWN)
        self.assertTrue(flags[1] & pointer.POINTER_FLAG_UPDATE)
        self.assertTrue(flags[2] & pointer.POINTER_FLAG_UP)
        self.assertTrue(all(
            item.pointerInfo.ptPixelLocation.x == 2703 for item in seq))

    def _start_uia_no_effect(self, agent):
        class Uia:
            def point_action(self, x, y, mode, **kw):
                pattern = kw.get("pattern") or "toggle"
                return {
                    "acted": True, "method": pattern, "name": "Start",
                    "role": "Button", "automation_id": "StartButton",
                    "class_name": "StartButton", "native_handle": 0,
                    "process_id": 4242, "is_start": True,
                    "is_dropdown": True, "patterns": ["Toggle"],
                    "effect_verified": False,
                    "resolution": "targeted-tray",
                    "targeted_search": TARGETED,
                    "attempts": [f"point:{pattern}:ok"],
                    "candidates": [TARGETED["candidates"][0]]}
        return Uia()

    def test_touch_forbidden_start_continues_to_sc(self):
        agent = StubAgent()
        agent.uia_client = self._start_uia_no_effect(agent)

        class Pointer:
            def tap(self, x, y):
                agent.start_open = True
                return {"acted": True, "api": "synthetic-pointer",
                        "error_code": 0, "error": "",
                        "cursor_before": {"x": 10, "y": 20},
                        "cursor_after": {"x": 10, "y": 20},
                        "cursor_moved": False, "mouse_used": False,
                        "send_input_used": False}
        agent.synthetic_pointer = Pointer()
        with windows(), no_sleep():
            with self.assertRaises(AgentError) as ctx:
                agent.direct_click(783, 1050, monitor="1")
        details = ctx.exception.details
        self.assertEqual(details["kind"], "direct_no_effect")
        self.assertIn("touch=forbidden", details["toast"])
        self.assertIn("startbutton=found", details["toast"])
        methods = [s["method"] for s in details["strategies"]]
        self.assertNotIn("touch-tap", methods)
        self.assertIn("syscommand-sc-tasklist-progman", methods)
        self.assertIn("syscommand-sc-tasklist-tray", methods)

    def test_touch_promotion_regression_never_called(self):
        agent = StubAgent()
        agent.uia_client = self._start_uia_no_effect(agent)

        class Pointer:
            def tap(self, x, y):
                agent.start_open = True
                return {"acted": True, "api": "synthetic-pointer",
                        "error_code": 0, "error": "",
                        "cursor_before": {"x": 10, "y": 20},
                        "cursor_after": {"x": 2703, "y": 894},
                        "cursor_moved": True, "mouse_used": True,
                        "send_input_used": False}
        agent.synthetic_pointer = Pointer()
        with windows(), no_sleep():
            with self.assertRaises(AgentError) as ctx:
                agent.direct_click(783, 1050, monitor="1")
        self.assertEqual(ctx.exception.details["kind"],
                         "direct_no_effect")
        self.assertFalse(ctx.exception.details["cursor_moved"])

    def test_sc_tasklist_progman_before_tray(self):
        agent = StubAgent()
        agent.uia_client = self._start_uia_no_effect(agent)

        class Pointer:
            def tap(self, x, y):
                return {"acted": False, "api": "synthetic-pointer",
                        "error_code": 5, "error": "denied",
                        "cursor_moved": False}
        agent.synthetic_pointer = Pointer()
        agent._user32.FindWindowW = lambda cls, title: 300
        orig_post = agent._user32.PostMessageW

        def post(hwnd, msg, wparam, lparam):
            ok = orig_post(hwnd, msg, wparam, lparam)
            if int(getattr(hwnd, "value", hwnd) or 0) == 300:
                agent.start_open = True
            return ok
        agent._user32.PostMessageW = post
        with windows(), no_sleep():
            result = agent.direct_click(783, 1050, monitor="1")
        self.assertEqual(result["method"],
                         "syscommand-sc-tasklist-progman-wsmm")
        self.assertIn("sc_tasklist=progman", result["toast"])
        syscmd = [p for p in agent._user32.posts if p[1] == 0x0112]
        self.assertEqual(syscmd[0][0], 300)
        self.assertEqual(syscmd[0][2], 0xF130)

    def test_dropdown_postmessage_no_touch(self):
        agent = StubAgent(root_class="CabinetWClass")
        agent._absolute_point = lambda x, y, monitor=None: (int(x), int(y))
        calls = {"probe": 0}

        class Uia:
            def point_action(self, x, y, mode, **kw):
                if kw.get("pattern") == "probe":
                    calls["probe"] += 1
                    return {"acted": False, "method": "probe",
                            "name": "Ordina", "role": "SplitButton",
                            "automation_id": "SortButton",
                            "class_name": "DropDownButton",
                            "is_dropdown": True,
                            "patterns": ["ExpandCollapse"],
                            "state": {"expand_collapse": "Expanded"},
                            "attempts": [], "candidates": []}
                return {"acted": True, "method": "expand",
                        "name": "Ordina", "role": "SplitButton",
                        "automation_id": "SortButton",
                        "class_name": "DropDownButton",
                        "native_handle": 201, "process_id": 4242,
                        "is_dropdown": True,
                        "patterns": ["ExpandCollapse"],
                        "state_before": {"expand_collapse": "Collapsed"},
                        "state_after": {"expand_collapse": "Collapsed"},
                        "effect_verified": False,
                        "attempts": [], "candidates": []}
        agent.uia_client = Uia()

        class Pointer:
            def tap(self, x, y):
                return {"acted": True, "api": "synthetic-pointer",
                        "error_code": 0, "error": "",
                        "cursor_moved": False, "mouse_used": False}
        agent.synthetic_pointer = Pointer()
        with windows(), no_sleep():
            result = agent.direct_click(500, 80, monitor="1")
        self.assertEqual(result["method"], "postmessage-mouse")
        self.assertTrue(agent._user32.posts)
        self.assertIn("touch=forbidden", result["toast"])

if __name__ == "__main__":
    unittest.main()
