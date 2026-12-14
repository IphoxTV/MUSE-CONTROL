#!/usr/bin/env python3
"""v62: clic diretto Start senza effetto (bug reale v55).

Audit v55 PASS ma Start non si apriva e nessun errore: Invoke/
PostMessage accettati non provano l'effetto shell. Ora strategie
invisibili sequenziali con verifica toggle e diagnostica completa.
Never SendInput/user mouse/primary HUD.
"""
from __future__ import annotations

import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
WORKER = (ROOT / "src" / "muse_uia_worker.ps1").read_text(encoding="utf-8")
DIRECT = (ROOT / "src" / "muse_agent_direct.py").read_text(encoding="utf-8")

import muse_agent_direct as direct_module  # noqa: E402
import muse_contract as contract  # noqa: E402
from muse_agent_common import APP_VERSION, AgentError  # noqa: E402
from muse_agent_direct import DirectMixin  # noqa: E402

WM_LBUTTONDOWN = 0x0201
WM_SYSCOMMAND = 0x0112
SC_TASKLIST = 0xF130


class FakeTrayUser32:
    """Shell_TrayWnd root 200, figlio tray 201, Start XAML."""

    def __init__(self, agent_ref=None):
        self.posts = []
        self.send_input_calls = 0
        self.agent_ref = agent_ref
        self.open_on_syscommand = False
        self.open_on_post = False

    def WindowFromPoint(self, point):
        self.point = (point.x, point.y)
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
        # Figlio tray origin at monitor offset (1920,-156)+taskbar.
        point_ref._obj.x -= 1920
        point_ref._obj.y -= 876
        return True

    def PostMessageW(self, hwnd, msg, wparam, lparam):
        unwrap = lambda v: int(getattr(v, "value", v) or 0)  # noqa: E731
        entry = (unwrap(hwnd), int(msg), unwrap(wparam), unwrap(lparam))
        self.posts.append(entry)
        if self.agent_ref is not None:
            if self.open_on_syscommand and entry[1] == WM_SYSCOMMAND \
                    and entry[2] == SC_TASKLIST:
                self.agent_ref.start_open = True
            if self.open_on_post and entry[1] == WM_LBUTTONDOWN:
                self.agent_ref.start_open = True
        return True

    def SendInput(self, *args):
        self.send_input_calls += 1
        return 0


class StubAgent(DirectMixin):
    def __init__(self, uia=None):
        self._user32 = FakeTrayUser32(agent_ref=self)
        self.uia_client = uia
        self._direct_target = None
        self.start_open = False
        self.uia_calls = []

    def _require_input(self):
        return None

    def _absolute_point(self, x, y, monitor=None):
        # Monitor 1 reale: left=1920 top=-156 (offset non zero).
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
        return self.start_open

    def _foreground_identity(self):
        return {"native_handle": 999, "process_name": "brave",
                "title": "Chat", "window_key": "hwnd:999"}


def windows():
    return mock.patch.object(direct_module.platform, "system",
                             return_value="Windows")


def start_uia(agent, *, invoke_acts=True, legacy_acts=False,
              open_on=None):
    class Uia:
        def point_action(self, x, y, mode, **kw):
            agent.uia_calls.append((x, y, mode, kw.get("pattern")))
            pattern = kw.get("pattern")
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


class DirectStartTests(unittest.TestCase):
    def test_invoke_no_effect_then_legacy_verified(self):
        agent = StubAgent()
        agent.uia_client = start_uia(
            agent, invoke_acts=True, legacy_acts=True, open_on="legacy")
        with windows(), mock.patch.object(
                direct_module.time, "sleep", lambda *_: None):
            # Click view coords Start center: abs (2682+24, 868+24)
            result = agent.direct_click(786, 1048, monitor="1")
        self.assertTrue(result["verified"])
        self.assertEqual(result["method"], "uia-legacy")
        self.assertEqual(result["effect"]["verification"],
                         "start-state-toggled")
        self.assertFalse(result["effect"]["start_open_before"])
        self.assertTrue(result["effect"]["start_open_after"])
        self.assertEqual([s["method"] for s in result["strategies"]],
                         ["uia-toggle", "uia-expand", "uia-legacy"])
        self.assertFalse(result["strategies"][0]["effect_verified"])
        # Coordinate: view + offset monitor, UIA riceve assolute.
        self.assertEqual(agent.uia_calls[0][:2], (2706, 892))
        diag = result["diagnostics"]
        self.assertEqual(diag["view_bounds"]["left"], 1920)
        self.assertEqual(diag["absolute"], {"x": 2706, "y": 892})
        self.assertEqual(diag["hit"]["root_class"], "Shell_TrayWnd")
        self.assertEqual(diag["hit"]["process_name"], "explorer.exe")
        self.assertEqual(diag["element"]["automation_id"], "StartButton")
        self.assertFalse(result["mouse_used"])
        self.assertFalse(result["hud_used"])
        self.assertEqual(agent._user32.send_input_calls, 0)
        self.assertEqual(agent._user32.posts, [])

    def test_no_uia_pattern_postmessage_child_verified(self):
        agent = StubAgent()
        agent.uia_client = start_uia(
            agent, invoke_acts=False, legacy_acts=False)
        agent._user32.open_on_post = True
        with windows(), mock.patch.object(
                direct_module.time, "sleep", lambda *_: None):
            result = agent.direct_click(786, 1048, monitor="1")
        self.assertEqual(result["method"], "postmessage-tray-child")
        self.assertTrue(result["verified"])
        down = [p for p in agent._user32.posts
                if p[1] == WM_LBUTTONDOWN][0]
        self.assertEqual(down[0], 201)  # hwnd figlio, non root
        # client point: (2706-1920, 892-876) = (786,16)
        self.assertEqual(down[3], (16 << 16) | 786)
        self.assertEqual(agent._user32.send_input_calls, 0)

    def test_syscommand_sc_tasklist_last_resort(self):
        agent = StubAgent()
        agent.uia_client = start_uia(
            agent, invoke_acts=False, legacy_acts=False)
        agent._user32.open_on_syscommand = True
        with windows(), mock.patch.object(
                direct_module.time, "sleep", lambda *_: None):
            result = agent.direct_click(786, 1048, monitor="1")
        self.assertEqual(result["method"], "syscommand-sc-tasklist-tray-wsmm")
        self.assertTrue(result["verified"])
        syscmd = [p for p in agent._user32.posts
                  if p[1] == WM_SYSCOMMAND]
        self.assertEqual(syscmd[-1], (200, WM_SYSCOMMAND, SC_TASKLIST, 0x57534D4D))
        self.assertEqual([s["method"] for s in result["strategies"]],
                         ["uia-expand", "uia-legacy", "uia-invoke",
                          "syscommand-sc-tasklist-progman-wsmm",
                          "syscommand-sc-tasklist-progman-wsmk",
                          "syscommand-sc-tasklist-progman",
                          "postmessage-tray-child",
                          "syscommand-sc-tasklist-tray-wsmm"])

    def test_all_strategies_no_effect_explicit_error(self):
        agent = StubAgent()
        agent.uia_client = start_uia(
            agent, invoke_acts=True, legacy_acts=True)
        with windows(), mock.patch.object(
                direct_module.time, "sleep", lambda *_: None):
            with self.assertRaises(AgentError) as ctx:
                agent.direct_click(786, 1048, monitor="1")
        details = ctx.exception.details
        self.assertEqual(details["kind"], "direct_no_effect")
        self.assertFalse(details["verified"])
        self.assertFalse(details["mouse_used"])
        self.assertFalse(details["hud_used"])
        self.assertEqual(len(details["strategies"]), 14)
        self.assertEqual(
            details["diagnostics"]["element"]["name"], "Start")
        self.assertEqual(agent._user32.send_input_calls, 2)  # solo Win/Ctrl+Esc keyboard-only

    def test_worker_start_pattern_order_and_diag(self):
        self.assertIn("forcedPattern", WORKER)
        self.assertIn("elseif ($isStartCand) { $kinds = @('toggle') }",
                      WORKER)
        self.assertIn("@('expand','toggle','legacy','invoke','select')",
                      WORKER)
        self.assertIn("candidateDiag", WORKER)
        self.assertIn("Get-PointPatternInfo", WORKER)
        self.assertIn("SC_TASKLIST", DIRECT)
        self.assertIn("WM_SYSCOMMAND", DIRECT)
        self.assertIn("_keyboard_only_sendinput", DIRECT); self.assertNotIn("_win_mouse_input", DIRECT)

    def test_version_v62(self):
        self.assertEqual(APP_VERSION, "v72")
        self.assertEqual(contract.CONTRACT_VERSION, "v72.1")
        self.assertIn("PAGE_VERSION = 'v72'", PAGE)


class LetterboxTests(unittest.TestCase):
    def test_map_point_letterbox_and_zoom(self):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            self.skipTest("node assente")
        script = re.search(r"<script>(.*)</script>", PAGE, re.S).group(1)

        def fn(name):
            i = script.index(f"function {name}(")
            j = script.index("\n}", i)
            return script[i:j + 2]

        harness = """
let screenInfo = {width:1920, height:1080};
let zoomScale = 1, zoomOriginX = .5, zoomOriginY = .5;
const stage = {getBoundingClientRect: () =>
  ({left:0, top:0, width:1280, height:902})};
""" + fn("viewTransform") + "\n" + fn("mapPoint") + r"""
const assert = require('node:assert');
// Letterbox: immagine 1280x720 centrata in 1280x902 (offsetY=91).
// Centro Start monitor (786,1048) -> pagina x=786*1280/1920=524,
// y=91+1048*1280/1920=789.67
let p = mapPoint({clientX:524, clientY:790});
assert.deepStrictEqual(p, {x:786, y:1049});
// Bordo superiore immagine e letterbox sopra rifiutato.
assert.deepStrictEqual(mapPoint({clientX:640, clientY:91}),
  {x:960, y:0});
assert.strictEqual(mapPoint({clientX:640, clientY:40}), null);
console.log('letterbox ok');
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "letterbox.js"
            path.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [node, str(path)], capture_output=True, text=True,
                timeout=30)
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertIn("letterbox ok", result.stdout)


if __name__ == "__main__":
    unittest.main()
