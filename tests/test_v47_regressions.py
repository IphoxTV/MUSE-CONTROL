#!/usr/bin/env python3
"""Regressioni v47: batteria v46 self-scan/claim/conti/Porta/report."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))
import agent  # noqa: E402
import muse_contract as contract  # noqa: E402
import muse_uia as uia  # noqa: E402

PAGE = (SRC / "page.html").read_text(encoding="utf-8")
WORKER = (SRC / "muse_uia_worker.ps1").read_text(encoding="utf-8")


class V47(unittest.TestCase):
    def test_version_contract(self):
        self.assertEqual(agent.APP_VERSION, "v71")
        self.assertIn("PAGE_VERSION = 'v71'", PAGE)
        self.assertIn("CONTRACT_VERSION = 'v71.1'", PAGE)
        self.assertEqual(contract.CONTRACT_VERSION, "v71.1")

    def test_fixture_self_scan_excluded_counts_invariant(self):
        fixture = json.loads(
            (ROOT / "tests/fixtures/scan_replay.json").read_text())
        scan = next(s for s in fixture["scans"]
                    if s["name"] == "self-scan-foreground-controllo")
        result = uia._postprocess_tree({
            "elements": scan["elements"], "windows": scan["windows"],
            "foreground_is_control": True,
            "control_handles": scan["control_handles"],
            "desktop_list_total": scan["desktop_list_total"],
            "desktop_list_shown": scan["desktop_list_shown"],
            "desktop_list_omitted": scan["desktop_list_omitted"],
        })
        names = {e.get("name") for e in result["elements"]}
        self.assertTrue(set(scan["expect_names"]) <= names)
        self.assertFalse(any(str(n).startswith("Controllo generico")
                             for n in names))
        self.assertEqual(result["self_excluded"],
                         scan["expect_self_excluded"])
        self.assertEqual(
            result["raw_count"],
            result["element_count"] + result["duplicates_removed"]
            + result["self_excluded"]
            + result["desktop_list_omitted"])
        self.assertEqual(result["known_total"], result["raw_count"])
        problems = contract.validate_result("ui_tree", {"ui": result})
        self.assertEqual(problems, [])

    def test_worker_control_pinned_next_foreground_priority(self):
        self.assertIn("$kind = 'control'", WORKER)
        self.assertIn("next_foreground", WORKER)
        self.assertIn("'next-foreground'", WORKER)
        self.assertIn("foreground control: nessuna prossima app", WORKER)
        self.assertIn("$desktopShells", WORKER)
        self.assertLess(WORKER.index("foreach ($shell in $desktopShells)"),
                        WORKER.index("Walk-Element $top.next_foreground"))
        self.assertIn("'shell' = @('shell','foreground','window'", WORKER)
        self.assertIn("'resolve' {", WORKER)

    def test_claim_only_after_resolve_page_and_server(self):
        self.assertIn("clearSemanticTarget('resolve in progress')", PAGE)
        self.assertIn("r.selected && r.resolved && r.verified", PAGE)
        self.assertNotIn(
            "selectSemanticTarget(item, label, 'Alt+clic, nessuna azione')",
            PAGE)
        semantic = (SRC / "muse_agent_semantic.py").read_text()
        self.assertIn("claim solo dopo resolve worker reale", semantic)
        self.assertIn('"resolve_method": "uia-resolve"', semantic)

    def test_porta_desktop_always_exposed(self):
        self.assertIn("Bring here: ${reason}", PAGE)
        self.assertIn("desktopStatusText", PAGE)
        self.assertIn("Desktop file", PAGE)
        self.assertIn("Desktop UIA", PAGE)
        self.assertIn("Math.max(1,", PAGE)

    def test_selftest_report_stub_crash_and_bat(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, MUSE_SELFTEST_REPORT_DIR=tmp)
            proc = subprocess.run(
                [sys.executable, str(ROOT / "tools/selftest_windows.py")],
                capture_output=True, text=True, env=env, timeout=60)
            self.assertIn(proc.returncode, (0, 1))
            report = json.loads(
                (pathlib.Path(tmp) / "report.json").read_text())
            self.assertIn(report["status"], ("pass", "fail", "crash"))
            self.assertEqual(report["app_version"], "v71")
            self.assertTrue((pathlib.Path(tmp) / "report.html").is_file())
            self.assertTrue((pathlib.Path(tmp) / "report.txt").is_file())
        bat = (ROOT / "tools/SELFTEST.bat").read_text()
        self.assertIn("bootstrap.txt", bat)
        self.assertIn('if exist "%REPORTDIR%\\report.html"', bat)
        self.assertIn("--no-pause", bat)
        install = (ROOT / "tools/install_selftest.bat").read_text()
        self.assertIn("--no-pause", install)

    def test_gate_report_default_and_run_guard(self):
        gate = (ROOT / "tools/gate_local.py").read_text()
        self.assertIn('"runtime" / "gate-latest.json"', gate)
        self.assertIn("except Exception as exc:", gate)
        self.assertIn("write_report()", gate)


if __name__ == "__main__":
    unittest.main(verbosity=2)
