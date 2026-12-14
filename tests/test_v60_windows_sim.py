#!/usr/bin/env python3
"""v62: simulazione Windows completa + deadline/abort/scan.

Riproduce bug v54-v59 nell'harness tests/fixtures/windows_sim.py
e prova fix v62: deadline server 18s/client 25s, progresso,
cache targeted, audit scan budget 4500, Start/tendina/Blocco note.
"""
from __future__ import annotations

import pathlib
import random
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests" / "fixtures"))
PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
WORKER = (ROOT / "src" / "muse_uia_worker.ps1").read_text(
    encoding="utf-8-sig")
DIRECT = (ROOT / "src" / "muse_agent_direct.py").read_text(
    encoding="utf-8")

import muse_agent_direct as direct_module  # noqa: E402
import muse_contract as contract  # noqa: E402
from muse_agent_common import APP_VERSION, AgentError  # noqa: E402
from muse_agent_direct import DirectMixin  # noqa: E402
from windows_sim import (  # noqa: E402
    SimServer, WindowsSim, fuzz_timing, legacy_client_abort,
    legacy_server_estimate_ms)


class FakeUser32:
    def __init__(self, sim, root_class="Shell_TrayWnd"):
        self.sim = sim
        self.root_class = root_class
        self.posts = []
        self.send_input_calls = 0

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
        args = (unwrap(hwnd), int(msg), unwrap(wparam), unwrap(lparam))
        self.posts.append(args)
        return self.sim.post_message(*args)

    def FindWindowW(self, cls, title):
        return 300 if cls == "Progman" else 0

    def SendInput(self, *args):
        self.send_input_calls += 1
        return 0


class SimAgent(DirectMixin):
    def __init__(self, sim, root_class="Shell_TrayWnd"):
        self.sim = sim
        self._user32 = FakeUser32(sim, root_class)
        self.uia_client = sim
        self.synthetic_pointer = sim
        self._direct_target = None
        self._last_direct = None

    def _require_input(self):
        return None

    def _absolute_point(self, x, y, monitor=None):
        if self._user32.root_class == "CabinetWClass":
            return int(x), int(y)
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
        return self.sim.start_open


def windows():
    return mock.patch.object(direct_module.platform, "system",
                             return_value="Windows")


def no_sleep():
    return mock.patch.object(direct_module.time, "sleep", lambda *_: None)


class HarnessTests(unittest.TestCase):
    def test_shell_tree_frompoint_pane_targeted_start(self):
        sim = WindowsSim()
        hit = sim.from_point(2703, 894)
        self.assertEqual(hit.role, "Pane")  # bug v58 riprodotto
        self.assertEqual(hit.class_name,
                         "Windows.UI.Input.InputSite.WindowClass")
        el, diag = sim.targeted_search("Shell_TrayWnd", 2703, 894, 3200)
        self.assertEqual(el.automation_id, "StartButton")
        self.assertTrue(diag["start_accepted"])
        self.assertFalse(diag["cache_hit"])
        el2, diag2 = sim.targeted_search("Shell_TrayWnd", 2703, 894, 3200)
        self.assertIs(el2, el)
        self.assertTrue(diag2["cache_hit"])
        self.assertEqual(sim.targeted_searches, 1)

    def test_targeted_near_margin_rejects_search_click(self):
        sim = WindowsSim()
        el, diag = sim.targeted_search("Shell_TrayWnd", 2400, 894, 3200)
        self.assertIsNone(el)
        self.assertFalse(diag["start_accepted"])

    def test_explorer_dropdown_expand_not_invoke(self):
        # v57/v58: Invoke contenitore no-op, Expand apre.
        sim = WindowsSim()
        r = sim.point_action(560, 80, "left", pattern="invoke",
                             root_class="CabinetWClass", timeout=2.0)
        self.assertFalse(r["effect_verified"])
        self.assertFalse(sim.dropdown_open)
        r = sim.point_action(560, 80, "left",
                             root_class="CabinetWClass", timeout=2.0)
        self.assertEqual(r["method"], "expand")
        self.assertTrue(sim.dropdown_open)

    def test_worker_slow_timeout_declared(self):
        sim = WindowsSim(point_delay_ms=9000)
        with self.assertRaises(TimeoutError) as ctx:
            sim.point_action(2703, 894, "left",
                             root_class="Shell_TrayWnd", timeout=3.5)
        self.assertIn("oltre deadline 3500 ms", str(ctx.exception))

    def test_touch_promotion_and_sc_progman(self):
        sim = WindowsSim(touch_promotes_mouse=True)
        r = sim.touch_tap(2703, 894)
        self.assertTrue(r["cursor_moved"])
        self.assertTrue(sim.start_open)
        sim2 = WindowsSim(sc_effects={"progman": True, "tray": False})
        sim2.post_message(200, 0x0112, 0xF130, 0)  # tray: no-op v58
        self.assertFalse(sim2.start_open)
        sim2.post_message(300, 0x0112, 0xF130, 0)  # Progman v59
        self.assertTrue(sim2.start_open)

    def test_scan_budget_shell_vs_audit_budget(self):
        sim = WindowsSim()
        partial = sim.scan(2200)
        self.assertFalse(partial["complete"])
        self.assertEqual(partial["hard_truncation_reasons"],
                         ["budget:shell"])
        full = sim.scan(4500)
        self.assertTrue(full["complete"])
        self.assertEqual(full["diagnostics"]["by_source"]["shell"], 27)
        self.assertTrue(any(e["automation_id"] == "StartButton"
                            for e in full["elements"]))

    def test_coordinates_negative_dpi_property(self):
        sim = WindowsSim()
        rng = random.Random(60)
        for mon in sim.monitors:
            for _ in range(200):
                x, y = rng.randint(0, 1919), rng.randint(0, 1079)
                ax, ay = mon.view_to_absolute(x, y)
                bx, by = mon.absolute_to_view(ax, ay)
                self.assertAlmostEqual(bx, x, delta=1.0)
                self.assertAlmostEqual(by, y, delta=1.0)
        # Evidenza reale: vista (784,1050) Monitor1 -> (2704,894)
        self.assertEqual(sim.monitor(1).view_to_absolute(784, 1050),
                         (2704, 894))

    def test_notepad_sequence_save_readback_zero_leak(self):
        sim = WindowsSim()
        out = sim.run_notepad_sequence(
            "muse-control-v63-prova-reale.txt",
            "- [ ] Start diretto\n- [ ] tendina\n")
        self.assertEqual(out["readback"],
                         "- [ ] Start diretto\n- [ ] tendina\n")
        self.assertEqual(out["cursor"], {"x": 100, "y": 100})
        # Scrittura verso Brave: zero leak.
        sim.foreground = "brave.exe"
        r = sim.direct_type("LEAK", target_process="brave.exe")
        self.assertEqual(r["typed_chars"], 0)
        self.assertEqual(r["leak_chars"], 0)
        # Salvataggio duplicato rifiutato, niente sovrascrittura.
        sim.foreground = "notepad.exe"
        sim.save_dialog_open = True
        sim.save_filename = "muse-control-v63-prova-reale.txt"
        self.assertFalse(sim.save_file())


class LegacyRegressionTests(unittest.TestCase):
    def test_v59_abort_reproduced_and_v62_deadline_fixes(self):
        estimate = legacy_server_estimate_ms()
        self.assertGreater(estimate, 8000)
        legacy = legacy_client_abort(estimate)
        self.assertEqual(legacy["error"],
                         "signal is aborted without reason")
        self.assertEqual(legacy["strategies"], [])
        # v62: server <=18s < client 25s, progresso, motivo esplicito.
        self.assertIn("direct_click:25000", PAGE)
        self.assertIn("DIRECT_SERVER_DEADLINE_MS = 18000", PAGE)
        self.assertIn("Client timeout ${payload.action}", PAGE)
        self.assertIn("client-timeout", PAGE)
        self.assertIn("directProgressTimer", PAGE)
        self.assertNotIn("controller.abort(), timeoutMs", PAGE)
        self.assertIn("DIRECT_DEADLINE_S = 18.0", DIRECT)
        self.assertIn("deadline-exceeded", DIRECT)

    def test_v54_v58_regressions_covered_by_sim(self):
        # v54 Pane/PostMessage, v55 no-effect, v56 strategie,
        # v57 toast, v58 Toggle/Expand: harness + agent sotto.
        sim = WindowsSim(start_effects={
            "toggle": False, "expand": False,
            "legacy": False, "invoke": False},
            touch_effect=False,
            sc_effects={"progman": False, "tray": False})
        agent = SimAgent(sim)
        with windows(), no_sleep():
            with self.assertRaises(AgentError) as ctx:
                agent.direct_click(784, 1050, monitor="1")
        details = ctx.exception.details
        self.assertEqual(details["kind"], "direct_no_effect")
        methods = [s["method"] for s in details["strategies"]]
        self.assertEqual(methods[:4], ["uia-toggle", "uia-expand",
                                       "uia-legacy", "uia-invoke"])
        self.assertNotIn("touch-tap", methods)
        self.assertIn("syscommand-sc-tasklist-progman-wsmm", methods)
        self.assertIn("strategies=[", details["toast"])
        self.assertIn("time=", details["toast"])
        self.assertLessEqual(details["elapsed_ms"],
                             details["deadline_ms"] + 1000)
        self.assertEqual(agent._user32.send_input_calls, 2)  # keyboard-only Win/Ctrl+Esc, zero mouse
        # Targeted search una sola volta grazie cache sim/worker.
        self.assertEqual(sim.targeted_searches, 1)

    def test_fuzz_timing_property(self):
        stats = fuzz_timing(seed=60, rounds=1000)
        self.assertLessEqual(stats["worst_ms"], 18000)
        self.assertEqual(stats["client_timeout_ms"], 25000)


class AgentSimIntegrationTests(unittest.TestCase):
    def test_start_toggle_opens_cursor_unchanged(self):
        sim = WindowsSim()
        agent = SimAgent(sim)
        with windows(), no_sleep():
            result = agent.direct_click(784, 1050, monitor="1")
        self.assertEqual(result["method"], "uia-toggle")
        self.assertTrue(sim.start_open)
        self.assertIn("mouse=unchanged", result["toast"])
        self.assertIn("time=", result["toast"])
        self.assertEqual(sim.cursor, {"x": 100, "y": 100})
        # Budget per chiamata dichiarato al worker.
        self.assertTrue(all(c["timeout"] and c["timeout"] <= 3.5
                            for c in sim.calls))
        self.assertTrue(all(c["budget_ms"] <= 3200 for c in sim.calls))

    def test_start_noop_patterns_sc_progman_opens_no_touch(self):
        sim = WindowsSim(start_effects={
            "toggle": False, "expand": False,
            "legacy": False, "invoke": False})
        agent = SimAgent(sim)
        with windows(), no_sleep():
            result = agent.direct_click(784, 1050, monitor="1")
        self.assertEqual(result["method"],
                         "syscommand-sc-tasklist-progman-wsmm")
        self.assertTrue(sim.start_open)
        self.assertEqual(sim.cursor, {"x": 100, "y": 100})

    def test_touch_promotion_never_called_sc_continues(self):
        sim = WindowsSim(start_effects={
            "toggle": False, "expand": False,
            "legacy": False, "invoke": False},
            touch_promotes_mouse=True)
        agent = SimAgent(sim)
        with windows(), no_sleep():
            result = agent.direct_click(784, 1050, monitor="1")
        self.assertEqual(result["method"],
                         "syscommand-sc-tasklist-progman-wsmm")
        self.assertEqual(sim.cursor, {"x": 100, "y": 100})
        self.assertNotIn("touch-tap",
                         [s["method"] for s in result["strategies"]])

    def test_dropdown_expand_via_agent(self):
        sim = WindowsSim()
        agent = SimAgent(sim, root_class="CabinetWClass")
        with windows(), no_sleep():
            result = agent.direct_click(560, 80, monitor="1")
        self.assertEqual(result["method"], "uia-expand")
        self.assertTrue(sim.dropdown_open)

    def test_direct_state_v62(self):
        state = SimAgent(WindowsSim()).direct_state()
        self.assertEqual(state["direct_deadline_ms"], 18000)
        self.assertEqual(state["direct_client_timeout_ms"], 25000)
        self.assertTrue(state["direct_progress"])
        self.assertTrue(state["targeted_search_cache"])
        self.assertEqual(state["audit_scan_budget_ms"], 4500)
        self.assertEqual(state["start_wait_ms"], 800)
        self.assertEqual(APP_VERSION, "v71")
        self.assertEqual(contract.CONTRACT_VERSION, "v71.1")
        self.assertIn("PAGE_VERSION = 'v71'", PAGE)

    def test_worker_cache_findfirst_bounded(self):
        for needle in ("targetedCache", "FindFirst",
                       "findfirst-automation-id-startbutton",
                       "cache_hit", "targetedDeadlineMs",
                       "'Shell_TrayWnd' = 340"):
            self.assertIn(needle, WORKER)


class PageSimE2ETests(unittest.TestCase):
    def test_page_against_sim_server_progress_and_result(self):
        import os
        user_site = pathlib.Path.home() / ".local/lib/python3.12/site-packages"
        if user_site.is_dir() and str(user_site) not in sys.path:
            sys.path.insert(0, str(user_site))
        os.environ.setdefault("PYTHONNOUSERSITE", "0")
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("playwright assente")
        sim = WindowsSim()
        with SimServer(sim, action_delay_s=2.2) as server:
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                page = browser.new_page(
                    viewport={"width": 1366, "height": 768})
                errors = []
                page.on("pageerror",
                        lambda exc: errors.append(str(exc)))
                page.goto(server.url)
                page.wait_for_timeout(500)
                self.assertFalse(page.is_visible("#onboarding.open"))
                page.wait_for_timeout(1200)
                box = page.evaluate(
                    "() => { const r = document.getElementById('screen')"
                    ".getBoundingClientRect();"
                    " return {x:r.x,y:r.y,w:r.width,h:r.height}; }")
                scale = min(box["w"] / 1920, box["h"] / 1080)
                off_x = box["x"] + (box["w"] - 1920 * scale) / 2
                off_y = box["y"] + (box["h"] - 1080 * scale) / 2
                # Clic Start vista (784,1050): server simulato lento
                # 2,2s -> progresso toast, poi risultato, mai abort.
                page.mouse.click(off_x + 784 * scale,
                                 off_y + 1050 * scale)
                page.wait_for_function(
                    "() => document.getElementById('directToast')"
                    ".textContent.includes('in progress')",
                    timeout=5000)
                progress = page.text_content("#directToast")
                self.assertIn("server deadline 18s", progress)
                page.wait_for_function(
                    "() => document.getElementById('directToast')"
                    ".textContent.includes('Start open')",
                    timeout=15000)
                toast = page.text_content("#directToast")
                self.assertIn("strategies=[uia-toggle]", toast)
                self.assertIn("mouse=unchanged", toast)
                self.assertNotIn("aborted", toast)
                self.assertTrue(sim.start_open)
                self.assertEqual(errors, [])
                browser.close()


if __name__ == "__main__":
    unittest.main()
