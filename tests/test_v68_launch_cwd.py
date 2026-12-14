#!/usr/bin/env python3
"""Launch working directory: executable folder, shortcut override.

Regression: launching OBS Studio inherited the server cwd, so OBS
could not find its locale/data files relative to its install folder.
open_app_path / launch_app / open_desktop_file must start the process
with cwd = the executable's folder, or the shortcut's
WorkingDirectory when the .lnk declares one.
"""
from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import agent  # noqa: E402
import muse_agent_apps as apps_mod  # noqa: E402
import muse_agent_shell as shell_mod  # noqa: E402
import muse_contract as contract  # noqa: E402
from muse_agent_common import (  # noqa: E402
    APP_VERSION, Config, launch_working_directory)


def make(tmp):
    return agent.LocalAgent(Config(
        roots=[pathlib.Path(tmp)],
        runtime_dir=pathlib.Path(tmp) / "runtime",
        enable_input=True, enable_write=True,
        enable_scripts=True, enable_clipboard=True))


class LaunchCwdHelperTests(unittest.TestCase):
    def test_executable_folder_windows_and_posix(self):
        self.assertEqual(
            launch_working_directory(
                r"C:\Program Files\obs-studio\bin\64bit\obs64.exe"),
            r"C:\Program Files\obs-studio\bin\64bit")
        self.assertEqual(
            launch_working_directory("/opt/obs/bin/obs"),
            "/opt/obs/bin")

    def test_shortcut_working_directory_wins(self):
        self.assertEqual(
            launch_working_directory(
                r"C:\Users\user\Desktop\OBS Studio.lnk",
                r"C:\Program Files\obs-studio\bin\64bit\obs64.exe",
                r"C:\Program Files\obs-studio"),
            r"C:\Program Files\obs-studio")

    def test_shortcut_without_working_directory_uses_target_folder(self):
        # Empty WorkingDirectory is the common .lnk case: never the
        # Desktop/Start-menu folder holding the shortcut itself.
        self.assertEqual(
            launch_working_directory(
                r"C:\Users\user\Desktop\OBS Studio.lnk",
                r"C:\Program Files\obs-studio\bin\64bit\obs64.exe", ""),
            r"C:\Program Files\obs-studio\bin\64bit")

    def test_stale_shortcut_directory_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = pathlib.Path(tmp) / "bin" / "obs"
            self.assertEqual(
                launch_working_directory(
                    pathlib.Path(tmp) / "OBS.lnk", target,
                    pathlib.Path(tmp) / "gone"),
                str(target.parent))


class OpenAppPathCwdTests(unittest.TestCase):
    def test_windows_startfile_receives_executable_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe_dir = pathlib.Path(tmp) / "obs-studio" / "bin" / "64bit"
            exe_dir.mkdir(parents=True)
            exe = exe_dir / "obs64.exe"
            exe.write_bytes(b"MZ")
            local = make(tmp)
            calls = []
            with mock.patch.object(apps_mod.platform, "system",
                                   return_value="Windows"), \
                    mock.patch.object(
                        apps_mod.os, "startfile",
                        lambda *a: calls.append(a), create=True):
                out = local.open_app_path(str(exe))
            self.assertEqual(calls, [(str(exe), "open", "", str(exe_dir))])
            self.assertEqual(out["working_directory"], str(exe_dir))

    def test_windows_shortcut_working_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            exe_dir = root / "obs-studio" / "bin" / "64bit"
            exe_dir.mkdir(parents=True)
            shortcut_dir = root / "obs-studio"
            lnk = root / "Desktop" / "OBS Studio.lnk"
            lnk.parent.mkdir()
            lnk.write_bytes(b"L")
            local = make(tmp)
            local._resolve_lnk_targets = lambda probe: probe[0].update(
                target_path=str(exe_dir / "obs64.exe"),
                target_arguments="",
                target_working_directory=str(shortcut_dir))
            calls = []
            with mock.patch.object(apps_mod.platform, "system",
                                   return_value="Windows"), \
                    mock.patch.object(
                        apps_mod.os, "startfile",
                        lambda *a: calls.append(a), create=True):
                out = local.open_app_path(str(lnk))
            self.assertEqual(calls[0][3], str(shortcut_dir))
            self.assertEqual(out["working_directory"], str(shortcut_dir))
            self.assertEqual(out["target_working_directory"],
                             str(shortcut_dir))

    def test_non_windows_popen_receives_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe_dir = pathlib.Path(tmp) / "bin"
            exe_dir.mkdir()
            exe = exe_dir / "obs.exe"
            exe.write_bytes(b"MZ")
            local = make(tmp)
            calls = []

            class FakePopen:
                def __init__(self, *a, **kw):
                    calls.append((a, kw))

            with mock.patch.object(apps_mod.subprocess, "Popen",
                                   FakePopen):
                out = local.open_app_path(str(exe))
            self.assertEqual(calls[0][1]["cwd"], str(exe_dir))
            self.assertEqual(out["working_directory"], str(exe_dir))

    def test_desktop_shortcut_cwd_and_check_launch_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            exe_dir = root / "obs-studio" / "bin" / "64bit"
            exe_dir.mkdir(parents=True)
            lnk = root / "OBS Studio.lnk"
            lnk.write_bytes(b"L")
            local = make(tmp)
            local._resolve_lnk_targets = lambda probe: probe[0].update(
                target_path=str(exe_dir / "obs64.exe"),
                target_arguments="",
                target_working_directory="")
            info = local._check_launch_path(lnk)
            self.assertEqual(info["target_path"],
                             str(exe_dir / "obs64.exe"))
            local._desktop_match = lambda name, path="": {
                "name": "OBS Studio.lnk", "path": str(lnk),
                "folder": str(root), "duplicate_name": False}
            calls = []
            with mock.patch.object(shell_mod.platform, "system",
                                   return_value="Windows"), \
                    mock.patch.object(
                        shell_mod.os, "startfile",
                        lambda *a: calls.append(a), create=True):
                out = local.open_desktop_file("OBS Studio.lnk")
            # No WorkingDirectory on the shortcut: target folder, not
            # the Desktop folder holding the .lnk.
            self.assertEqual(calls[0][3], str(exe_dir))
            self.assertEqual(out["working_directory"], str(exe_dir))

    def test_version_v75(self):
        self.assertEqual(APP_VERSION, "v76")
        self.assertEqual(contract.CONTRACT_VERSION, "v76.1")
        start = (ROOT / "START.bat").read_text(encoding="utf-8")
        self.assertIn("MUSE//CONTROL v76", start)
        self.assertFalse((ROOT / "AVVIA.bat").exists())


if __name__ == "__main__":
    unittest.main()
