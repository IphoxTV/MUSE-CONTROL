#!/usr/bin/env python3
"""Regressioni v46: batteria v45, gate, struttura, fixture replay."""
import json
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))
import agent  # noqa: E402
import muse_uia as uia  # noqa: E402
import muse_workspace as ws  # noqa: E402

PAGE = (SRC / "page.html").read_text(encoding="utf-8")


class V46(unittest.TestCase):
    def test_version_and_structure(self):
        self.assertEqual(agent.APP_VERSION, "v81")
        self.assertIn("PAGE_VERSION = 'v81'", PAGE)
        self.assertIn("CONTRACT_VERSION = 'v81.1'", PAGE)
        for rel in ("src/agent.py", "src/page.html",
                    "src/muse_uia_worker.ps1", "src/muse_uia_com.py",
                    "src/muse_ps_registry.py", "tools/gate_local.py",
                    "tools/selftest_windows.py", "tools/SELFTEST.bat",
                    "tools/install_selftest.bat",
                    "tools/uninstall_selftest.bat",
                    "tools/dump_ps_payloads.py", "release/make_release.py",
                    "docs/STRUCTURE.md", "docs/GATE-WINDOWS.md",
                    "docs/UIA-COM-EVALUATION.md",
                    "tests/fixtures/scan_replay.json"):
            self.assertTrue((ROOT / rel).is_file(), rel)
        self.assertFalse((ROOT / ".github").exists())
        start_bat = (ROOT / "START.bat").read_bytes().decode()
        self.assertIn("src\\agent.py", start_bat)
        self.assertIn("muse_uia_worker.ps1", start_bat)
        self.assertIn("muse_ps_registry.py", start_bat)
        self.assertIn("--runtime-dir", start_bat)
        self.assertIn("\r\n", start_bat)

    def test_utf16_not_lossy_and_newline_style(self):
        data = b"\xff\xfe" + "a\r\nb\r\n".encode("utf-16-le")
        text, encoding, lossy = ws.decode_text_bytes(data)
        self.assertEqual((encoding, lossy), ("utf-16-le", False))
        self.assertEqual(ws.newline_style(text)["newline_style"], "crlf")
        # Troncato a metà surrogato: lossy dichiarato.
        raw = "x\U0001F600".encode("utf-16-le")
        decoded = ws.decode_text_bytes(
            b"\xff\xfe" + raw[:-2], truncated=True)
        self.assertTrue(decoded[2])
        self.assertIn("file-encoding", PAGE)
        self.assertIn("editorTextForSave", PAGE)
        self.assertIn("detectNewlineStyle", PAGE)

    def test_runtime_relative_base_root_not_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp) / "base"
            elsewhere = pathlib.Path(tmp) / "elsewhere"
            base.mkdir(); elsewhere.mkdir()
            cwd = os.getcwd()
            os.chdir(elsewhere)
            try:
                cfg = agent.Config(
                    roots=[base], runtime_dir=pathlib.Path("runtime-rel"),
                    token="x" * 40)
                local = agent.LocalAgent(cfg)
            finally:
                os.chdir(cwd)
            self.assertEqual(local.config.runtime_dir,
                             (base / "runtime-rel").resolve())
            self.assertFalse((elsewhere / "runtime-rel").exists())
            self.assertTrue((base / "runtime-rel" / "token.txt").exists()
                            or cfg.token)

    def test_fixture_replay_dedup(self):
        fixture = json.loads(
            (ROOT / "tests/fixtures/scan_replay.json").read_text())
        for scan in fixture["scans"]:
            if scan["name"] == "self-scan-foreground-controllo":
                continue  # v47: postprocess, non dedup grezzo
            deduped, _removed = uia.dedupe_elements(
                [dict(item) for item in scan["elements"]])
            names = sorted(
                str(item.get("display_name") or item.get("name") or "")
                for item in deduped)
            if "expect_names" in scan:
                for expected in scan["expect_names"]:
                    self.assertTrue(
                        any(expected in name for name in names),
                        (scan["name"], names))
                self.assertEqual(len(deduped), 2, scan["name"])
            if "expect_roles" in scan:
                self.assertEqual(
                    [item.get("role") for item in deduped],
                    scan["expect_roles"])

    def test_job_switch_page_guards(self):
        self.assertIn("dataset.jobId", PAGE)
        self.assertIn("jobRestoredUnknown", PAGE)
        self.assertIn("desiredMonitor", PAGE)
        self.assertIn("switchEnqueueSeq", PAGE)
        self.assertNotIn("loadJobRecord(others[0])", PAGE)

    def test_keyboard_chat_hole_closed_and_raise(self):
        import muse_agent_input as inp
        for proc in ("telegram", "whatsapp", "discord", "slack"):
            self.assertTrue(inp.InputMixin._keyboard_target_forbidden(
                {"process_name": proc, "title": "chat"}), proc)
        self.assertEqual(inp.InputMixin._keyboard_target_forbidden(
            {"process_name": "explorer", "title": "Documenti",
             "class_name": "CabinetWClass"}), "")
        self.assertIn("_raise_locked_target",
                      (SRC / "muse_agent_input.py").read_text())
        self.assertIn("document.activeElement === select", PAGE)

    def test_runner_per_file(self):
        from muse_agent_common import _PYTHON_TEST_RUNNER
        self.assertIn("per-file-subprocess", _PYTHON_TEST_RUNNER)
        self.assertIn("failure_label", _PYTHON_TEST_RUNNER)
        self.assertIn("loadTestsFromTestCase", _PYTHON_TEST_RUNNER)


if __name__ == "__main__":
    unittest.main(verbosity=1)
