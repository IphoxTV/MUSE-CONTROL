#!/usr/bin/env python3
"""v75: slow/existing/tray launch verification.

Field evidence v75: dots OK, audit PASS, macro launch OBS Studio had
the correct cwd but returned verified=false with no window observed;
OBS was visible afterwards. The old verifier waited only 3 s, ignored
the launched target_path/process, and direct launch_app waited 5 s
for any new window while ignoring an already-open matching window.
"""
from __future__ import annotations

import pathlib
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import muse_agent_command as command_module  # noqa: E402
import muse_contract as contract  # noqa: E402
from muse_agent_apps import AppsMixin  # noqa: E402
from muse_agent_command import CommandMixin  # noqa: E402
from muse_agent_common import APP_VERSION, Config  # noqa: E402

README = (ROOT / "README.md").read_text(encoding="utf-8")
GUIDE = (ROOT / "docs/FOR-MUSE.md").read_text(encoding="utf-8")
PAGE = (ROOT / "src/page.html").read_text(encoding="utf-8")

OBS_ENTRY = {
    "name": "OBS Studio", "label": "OBS Studio", "aliases": ["OBS"],
    "path": r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs\OBS Studio.lnk",
    "target_path": r"C:\Program Files\obs-studio\bin\64bit\obs64.exe",
    "target_working_directory": r"C:\Program Files\obs-studio\bin\64bit",
    "sources": ["start-menu-all"], "launchable": True,
}
OBS_WINDOW = {
    "native_handle": 7001,
    "title": "OBS 32.2.2 - Profilo: Senza titolo - Scene: Senza titolo",
    "process_name": "obs64.exe", "foreground": True, "external": True,
}
EXPLORER = {
    "native_handle": 10, "title": "Esplora file",
    "process_name": "explorer.exe", "foreground": True,
    "external": True,
}


class SimPC(CommandMixin):
    """OBS appears only after several window polls, or already exists."""

    def __init__(self, *, appear_after_polls=None, existing=False,
                 title_only=False):
        self.windows = [dict(EXPLORER)]
        if existing:
            self.windows.append(dict(OBS_WINDOW))
        self.appear_after_polls = appear_after_polls
        self.title_only = title_only
        self.polls = 0
        self.opened = []

    def _perform_guarded(self, action, payload):
        if action == "app_catalog":
            q = str(payload.get("query") or "")
            apps = AppsMixin.search_apps([dict(OBS_ENTRY)], q)
            inner = {"apps": apps, "total": 1, "shown": len(apps),
                     "total_matches": len(apps)}
        elif action == "open_app_path":
            self.opened.append(dict(payload))
            inner = {
                "opened_app": payload.get("path"),
                "path": payload.get("path"), "uri": None,
                "target_path": OBS_ENTRY["target_path"],
                "working_directory":
                    OBS_ENTRY["target_working_directory"],
                "verified": True,
            }
        elif action == "list_windows":
            windows = self.list_windows()
            inner = {"windows": windows, "total": len(windows),
                     "verified": True}
        elif action == "status":
            inner = {"app_version": APP_VERSION, "verified": True}
        else:
            raise AssertionError(action)
        return {"ok": True, "action": action, "result": inner}

    def list_windows(self):
        self.polls += 1
        if (self.appear_after_polls is not None
                and self.polls >= self.appear_after_polls
                and not any(w["native_handle"] == 7001
                            for w in self.windows)):
            window = dict(OBS_WINDOW)
            if self.title_only:
                window["process_name"] = ""
            self.windows.append(window)
        return [dict(w) for w in self.windows]

    def move_window_to_monitor(self, handle, monitor, **kw):
        return {"verified": True, "monitor": monitor,
                "native_handle": handle}


class V71LaunchVerifyTests(unittest.TestCase):
    def test_slow_obs_window_appears_during_longer_wait(self):
        # Poll 1 is the before snapshot; OBS appears on poll 9, after
        # roughly eight 250 ms verifier sleeps (past the old 3 s cap
        # in spirit, scaled down here with an explicit timeout).
        pc = SimPC(appear_after_polls=9)
        started = time.monotonic()
        result = pc.command({"verb": "launch", "args": {
            "app": "OBS Studio", "verify_timeout_ms": 5000}})
        elapsed = time.monotonic() - started
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["verified"], result)
        verification = result["result"]["verification"]
        self.assertTrue(verification["window_matched"])
        self.assertFalse(verification["matched_existing"])
        self.assertEqual(verification["launch_state"], "new_window")
        self.assertIn("obs64", verification["expected_process_stems"])
        self.assertGreaterEqual(verification["polls"], 8)
        self.assertGreater(elapsed, 1.5)
        self.assertEqual(
            result["result"]["working_directory"],
            OBS_ENTRY["target_working_directory"])

    def test_process_match_even_without_obs_in_title(self):
        pc = SimPC(appear_after_polls=3)
        pc.windows.append(dict(EXPLORER, native_handle=99,
                               title="Studio notes",
                               process_name="code.exe"))
        original = dict(OBS_WINDOW)
        OBS_WINDOW["title"] = "Profilo: Senza titolo - Scene: Senza titolo"
        try:
            result = pc.command({"verb": "launch", "args": {
                "app": "OBS Studio", "verify_timeout_ms": 2000}})
        finally:
            OBS_WINDOW.update(original)
        self.assertTrue(result["ok"], result)
        verification = result["result"]["verification"]
        self.assertEqual(
            verification["matched_window"]["native_handle"], 7001)
        self.assertIn("process_exact", verification["match_reasons"])

    def test_title_match_when_process_unknown(self):
        pc = SimPC(appear_after_polls=3, title_only=True)
        result = pc.command({"verb": "launch", "args": {
            "app": "OBS Studio", "verify_timeout_ms": 2000}})
        self.assertTrue(result["ok"], result)
        verification = result["result"]["verification"]
        self.assertEqual(
            verification["matched_window"]["process_name"], "")
        self.assertTrue(
            any("title" in reason
                for reason in verification["match_reasons"]),
            verification)

    def test_existing_obs_window_is_verified_and_declared(self):
        pc = SimPC(existing=True)
        result = pc.command({"verb": "launch", "args": {
            "app": "OBS Studio", "verify_timeout_ms": 400}})
        self.assertTrue(result["ok"], result)
        verification = result["result"]["verification"]
        self.assertTrue(verification["window_matched"])
        self.assertTrue(verification["matched_existing"])
        self.assertEqual(verification["launch_state"],
                         "existing_window")
        self.assertEqual(
            verification["matched_window"]["native_handle"], 7001)

    def test_no_window_declares_slow_or_tray_not_verified(self):
        pc = SimPC(appear_after_polls=None)
        result = pc.command({"verb": "launch", "args": {
            "app": "OBS Studio", "verify_timeout_ms": 250}})
        self.assertFalse(result["ok"], result)
        self.assertFalse(result["verified"], result)
        verification = result["result"]["verification"]
        self.assertFalse(verification["window_matched"])
        self.assertEqual(
            verification["launch_state"],
            "no_window_observed_slow_or_tray")
        self.assertTrue(verification["slow_or_tray_possible"])
        self.assertIn("tray", verification["warning"].lower())
        self.assertIn("not verified", verification["warning"].lower())

    def test_macro_rechecks_and_continues_when_window_appears(self):
        # Scale the production defaults down: first wait expires,
        # then the macro-level recheck sees OBS and must not stop.
        old_default = command_module.LAUNCH_VERIFY_DEFAULT_TIMEOUT_MS
        old_recheck = command_module.LAUNCH_MACRO_RECHECK_TIMEOUT_MS
        command_module.LAUNCH_VERIFY_DEFAULT_TIMEOUT_MS = 250
        command_module.LAUNCH_MACRO_RECHECK_TIMEOUT_MS = 3000
        try:
            pc = SimPC(appear_after_polls=7)
            result = pc.macro({"steps": [
                {"verb": "launch", "args": {"app": "OBS Studio"}},
                {"verb": "windows", "args": {}},
                {"verb": "status", "args": {}},
            ]})
        finally:
            command_module.LAUNCH_VERIFY_DEFAULT_TIMEOUT_MS = old_default
            command_module.LAUNCH_MACRO_RECHECK_TIMEOUT_MS = old_recheck
        self.assertTrue(result["complete"], result)
        self.assertEqual(result["shown"], 3)
        launch = result["results"][0]
        self.assertTrue(launch["ok"], launch)
        verification = launch["result"]["verification"]
        self.assertTrue(verification["window_matched"])
        self.assertTrue(verification["macro_rechecked"])
        self.assertEqual(verification["launch_state"], "new_window")

    def test_direct_launch_app_existing_and_slow(self):
        from agent import LocalAgent
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            agent = LocalAgent(Config(
                roots=[root], runtime_dir=root / "runtime",
                enable_input=True, enable_write=True,
                enable_scripts=True, enable_clipboard=True))
            agent._app_catalog_cache = {
                "apps": [dict(OBS_ENTRY)],
                "sources": {"start-menu-all": 1}, "raw_total": 1,
                "duplicates_removed": 0, "sources_complete": True,
                "sources_status": {}, "scanned_at": time.time()}
            agent._app_catalog_cached_at = time.monotonic()
            agent.open_app_path = lambda path, uri="": {
                "opened_app": path, "path": path, "uri": uri or None,
                "target_path": OBS_ENTRY["target_path"],
                "working_directory":
                    OBS_ENTRY["target_working_directory"]}
            polls = {"count": 0}

            def slow_windows():
                polls["count"] += 1
                windows = [dict(EXPLORER)]
                if polls["count"] >= 5:
                    windows.append(dict(OBS_WINDOW))
                return windows

            agent.list_windows = slow_windows
            agent.move_window_to_monitor = (
                lambda handle, monitor, **kw: {
                    "verified": True, "monitor": monitor,
                    "native_handle": handle})
            out = agent.launch_app(
                "OBS Studio", "1", verify_timeout_ms=3000)
            self.assertTrue(out["verified"], out)
            self.assertEqual(out["matched_window"]["native_handle"],
                             7001)
            self.assertFalse(out["matched_existing"])
            self.assertEqual(out["launch_state"], "new_window")

            # Already open: verified as existing, not a false failure.
            agent.list_windows = lambda: [dict(EXPLORER),
                                          dict(OBS_WINDOW)]
            out = agent.launch_app(
                "OBS Studio", "1", verify_timeout_ms=300)
            self.assertTrue(out["verified"], out)
            self.assertTrue(out["matched_existing"])
            self.assertEqual(out["launch_state"], "existing_window")

    def test_defaults_features_audit_and_docs(self):
        self.assertGreaterEqual(
            command_module.LAUNCH_VERIFY_DEFAULT_TIMEOUT_MS, 15000)
        self.assertGreaterEqual(
            command_module.LAUNCH_MACRO_RECHECK_TIMEOUT_MS, 3000)
        features = SimPC().command_catalog()["features"]
        self.assertGreaterEqual(
            features["launch_verify_default_timeout_ms"], 15000)
        self.assertTrue(features["launch_verify_existing_window"])
        self.assertTrue(features["launch_verify_process_title_match"])
        self.assertTrue(features["launch_slow_or_tray_declared"])
        self.assertTrue(features["macro_launch_recheck"])
        self.assertEqual(APP_VERSION, "v81")
        self.assertEqual(contract.CONTRACT_VERSION, "v81.1")
        self.assertIn("PAGE_VERSION = 'v81'", PAGE)
        self.assertIn("slow or tray", README.lower())
        self.assertIn("existing window", GUIDE.lower())


if __name__ == "__main__":
    unittest.main()
