#!/usr/bin/env python3
"""v36: sicurezza/policy/workspace/coding.

Regressioni cause-radice similari v26-v35: path traversal e nomi
device Windows, UNC loopback, registro (EncodedCommand abbreviato,
scan oltre il padding), token/Origin/Host HTTP, upload/download,
script/job (token non ereditato, output cappato), editor sha,
catalogo app, Git (config ostile, output cappato), search/snapshot
performance (ignore case-insensitive, regex multilinea/ReDoS).
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import math
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import agent as agent_module
from agent import AgentError, Config, LocalAgent
import muse_workspace as ws
from muse_workspace import Workspace, WorkspaceError, path_policy

TOKEN = "a" * 40


def make_agent(tmp: Path, **overrides) -> LocalAgent:
    overrides.setdefault("token", TOKEN)
    config = Config(
        roots=[tmp], enable_write=True, enable_scripts=True,
        enable_input=True, runtime_dir=tmp / "runtime", **overrides)
    return LocalAgent(config)


class PolicyTest(unittest.TestCase):
    def test_reserved_device_names_blocked_write_allowed_read(self):
        for raw in (r"C:\Users\x\NUL.txt", r"C:\Users\x\CON",
                    r"C:\Users\x\COM1.txt", r"C:\Users\x\lpt9",
                    r"C:\Users\x\aux.py"):
            self.assertFalse(path_policy(raw, "write")["allowed"], raw)
            self.assertTrue(path_policy(raw, "read")["allowed"], raw)

    def test_invalid_component_chars_blocked(self):
        for raw in (r"C:\Users\x\a?b.txt", "C:\\Users\\x\\a\x01b.txt",
                    r"C:\Users\x\a|b.txt"):
            self.assertFalse(path_policy(raw, "write")["allowed"], raw)

    def test_unc_loopback_blocked_write(self):
        for raw in (r"\\localhost\share\Windows\System32\x.dll",
                    r"\\127.0.0.1\share\x.txt",
                    r"\\[::1]\share\x.txt"):
            self.assertFalse(path_policy(raw, "write")["allowed"], raw)

    def test_system32_still_blocked_and_normal_allowed(self):
        self.assertFalse(
            path_policy(r"C:\Windows\System32\evil.dll", "write")
            ["allowed"])
        self.assertTrue(
            path_policy(r"C:\Users\x\progetto\file.txt", "write")
            ["allowed"])


class RegistryTest(unittest.TestCase):
    def test_encoded_command_abbreviations(self):
        payload = base64.b64encode(
            "reg add HKLM\\Software\\X /v Y /d 1".encode("utf-16-le")
        ).decode()
        for text in (f"powershell -enc {payload}",
                     f"powershell -EncodedCommand:{payload}",
                     f"pwsh -e {payload}"):
            self.assertTrue(
                ws.registry_modification_reason(text), text[:40])

    def test_registry_variants_and_query_allowed(self):
        self.assertTrue(ws.registry_modification_reason(
            "Remove-Item HKLM:\\Software\\X -Recurse"))
        self.assertTrue(ws.registry_modification_reason(
            "regedt32 /s evil.reg"))
        self.assertFalse(ws.registry_modification_reason(
            "reg query HKLM\\Software\\X"))

    def test_scan_file_beyond_padding_and_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "pad.ps1"
            script.write_text("#" + "x" * 300_000 +
                              "\nreg add HKLM\\Software\\X\n",
                              encoding="utf-8")
            self.assertTrue(ws.registry_reason_in_file(script))
            big = Path(tmp) / "big.ps1"
            big.write_text("x" * 1000, encoding="utf-8")
            self.assertTrue(
                ws.registry_reason_in_file(big, max_bytes=100))


class WalkSearchTest(unittest.TestCase):
    def test_ignore_dirs_case_insensitive_and_regex_multiline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "NODE_MODULES").mkdir()
            (root / "NODE_MODULES" / "a.txt").write_text(
                "TODO nascosto", encoding="utf-8")
            (root / "main.txt").write_text(
                "prima riga\nTODO seconda\n", encoding="utf-8")
            workspace = Workspace([root])
            result = workspace.search(
                "^TODO", str(root), regex=True)
            paths = [item["path"] for item in result["matches"]]
            self.assertTrue(any("main.txt" in p for p in paths), result)
            self.assertFalse(
                any("NODE_MODULES" in p for p in paths), result)

    def test_nested_quantifier_regex_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Workspace([Path(tmp)])
            with self.assertRaises(WorkspaceError):
                workspace.search("(a+)+$", tmp, regex=True)

    def test_include_glob_case_insensitive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Code.PY").write_text("needle", encoding="utf-8")
            result = Workspace([root]).search(
                "needle", tmp, include=["*.py"])
            self.assertTrue(result["matches"], result)

    def test_clamp_robust(self):
        self.assertEqual(ws._clamp(float("nan"), 1, 10), 1)
        self.assertEqual(ws._clamp(float("inf"), 1, 10), 10)
        self.assertEqual(ws._clamp(float("-inf"), 1, 10), 1)
        self.assertEqual(ws._clamp(True, 1, 10), 1)
        self.assertEqual(ws._clamp("x", 1, 10), 1)

    def test_hash_file_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "f.bin"
            target.write_bytes(b"x" * 100)
            self.assertEqual(
                ws.hash_file(target, max_bytes=100),
                hashlib.sha256(b"x" * 100).hexdigest())
            with self.assertRaises((ValueError, OSError)):
                ws.hash_file(target, max_bytes=10)


class PatchWorkspaceTest(unittest.TestCase):
    def test_dry_run_system32_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Workspace([Path(tmp)], enable_write=True)
            with self.assertRaises(WorkspaceError):
                workspace.apply_patch(
                    [{"path": r"C:\Windows\System32\evil.txt",
                      "content": "x"}], dry_run=True)

    def test_expected_sha_case_and_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "a.txt"
            target.write_text("ciao", encoding="utf-8")
            sha = hashlib.sha256(b"ciao").hexdigest()
            workspace = Workspace([root], enable_write=True)
            workspace.apply_patch([{
                "path": str(target), "content": "nuovo",
                "expected_sha256": sha.upper()}])
            self.assertEqual(target.read_text(encoding="utf-8"), "nuovo")
            with self.assertRaises(WorkspaceError):
                workspace.apply_patch([{
                    "path": str(target), "content": "x",
                    "expected_sha256": "non-hex"}])

    def test_original_over_cap_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "big.txt"
            target.write_bytes(b"x" * (ws.MAX_PATCH_FILE_BYTES + 1))
            workspace = Workspace([root], enable_write=True)
            with self.assertRaises(WorkspaceError):
                workspace.apply_patch(
                    [{"path": str(target), "content": "piccolo"}])

    @unittest.skipUnless(hasattr(os, "link"), "serve os.link")
    def test_hardlink_duplicate_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "a.txt"
            first.write_text("ciao", encoding="utf-8")
            second = root / "b.txt"
            try:
                os.link(first, second)
            except OSError:
                self.skipTest("hard link non supportati qui")
            workspace = Workspace([root], enable_write=True)
            with self.assertRaises(WorkspaceError):
                workspace.apply_patch([
                    {"path": str(first), "content": "1"},
                    {"path": str(second), "content": "2"}])

    def test_prune_nan_inf_no_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Workspace([Path(tmp)], enable_write=True)
            for value in (float("nan"), float("inf"), -5):
                result = workspace.prune_backups(
                    tmp, older_than_days=value)
                self.assertIsInstance(result, dict)


class JobTest(unittest.TestCase):
    def test_job_child_has_no_token_and_offsets_clamped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "env.py"
            script.write_text(
                "import os; print(os.environ.get("
                "'MUSE_CONTROL_AGENT_TOKEN', 'ASSENTE'))",
                encoding="utf-8")
            old = os.environ.get("MUSE_CONTROL_AGENT_TOKEN")
            os.environ["MUSE_CONTROL_AGENT_TOKEN"] = TOKEN
            try:
                workspace = Workspace(
                    [root], enable_write=True, enable_jobs=True,
                    allowed_executables={Path(sys.executable).name,
                                         "python", "python3"})
                started = workspace.start_job(
                    [sys.executable, str(script)], cwd=str(root))
                job_id = started["job_id"]
                import time as _time
                deadline = _time.time() + 10
                status = workspace.job_status(
                    job_id, stdout_offset=-100)
                while status.get("running") and \
                        _time.time() < deadline:
                    _time.sleep(0.05)
                    status = workspace.job_status(
                        job_id, stdout_offset=-100)
                self.assertIn("ASSENTE", status["stdout"])
                self.assertEqual(status.get("dropped_chars", 0), 0)
                self.assertTrue(status["complete"])
            finally:
                if old is None:
                    os.environ.pop("MUSE_CONTROL_AGENT_TOKEN", None)
                else:
                    os.environ["MUSE_CONTROL_AGENT_TOKEN"] = old

    def test_resolve_tool_skips_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = root / "git"
            fake.write_text("#!/bin/sh\n", encoding="utf-8")
            fake.chmod(0o755)
            resolved = ws.resolve_tool_executable("git", cwd=root)
            if resolved is not None:
                self.assertNotEqual(Path(resolved).parent, root)


class GitTest(unittest.TestCase):
    def test_git_status_and_hostile_fsmonitor_not_run(self):
        if not ws.resolve_tool_executable("git"):
            self.skipTest("git assente")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith("GIT_")}
            subprocess.run(["git", "init", "-q"], cwd=root, env=env,
                           check=True)
            subprocess.run(["git", "config", "user.email", "t@t"],
                           cwd=root, env=env, check=True)
            subprocess.run(["git", "config", "user.name", "t"],
                           cwd=root, env=env, check=True)
            (root / "a.txt").write_text("ciao", encoding="utf-8")
            marker = root / "fsmonitor-ran"
            hook = root / "evil.sh"
            hook.write_text(
                f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
            hook.chmod(0o755)
            subprocess.run(
                ["git", "config", "core.fsmonitor", str(hook)],
                cwd=root, env=env, check=True)
            workspace = Workspace([root])
            status = workspace.git_status(str(root))
            self.assertFalse(marker.exists(),
                             "fsmonitor del repo eseguito in lettura")
            self.assertTrue(status.get("is_repo", True))


class AgentFileTest(unittest.TestCase):
    def test_resolve_env_and_ambiguous_forms(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = make_agent(root)
            os.environ["MUSE_TEST_ROOT_V36"] = str(root)
            try:
                resolved = agent.resolve_allowed_path(
                    "%MUSE_TEST_ROOT_V36%/x.txt")
                self.assertEqual(resolved.parent, root.resolve())
            finally:
                os.environ.pop("MUSE_TEST_ROOT_V36", None)
            for raw in ("C:foo", "\\Windows\\System32\\x",
                        "%NOPE_XYZ_V36%/x.txt"):
                with self.assertRaises(AgentError, msg=raw):
                    agent.resolve_allowed_path(raw)
            recycle = agent.resolve_allowed_path(
                str(root / "$Recycle.Bin" / "x.txt"))
            self.assertIn("$Recycle.Bin", str(recycle))

    def test_write_sha_uppercase_and_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "a.txt"
            target.write_text("ciao", encoding="utf-8")
            agent = make_agent(root)
            sha = hashlib.sha256(b"ciao").hexdigest()
            result = agent.write_text(
                str(target), "nuovo", expected_sha256=sha.upper())
            self.assertEqual(
                result["sha256"],
                hashlib.sha256(b"nuovo").hexdigest())
            with self.assertRaises(AgentError) as ctx:
                agent.write_text(
                    str(target), "altro", expected_sha256=sha)
            self.assertEqual(ctx.exception.status, 409)

    @unittest.skipUnless(hasattr(os, "symlink"), "serve symlink")
    def test_write_temp_symlink_not_followed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            victim = root / "victim.txt"
            victim.write_text("intatto", encoding="utf-8")
            target = root / "a.txt"
            target.write_text("vecchio", encoding="utf-8")
            try:
                os.symlink(victim, root / ".muse-control-tmp")
            except OSError:
                self.skipTest("symlink non supportati qui")
            agent = make_agent(root)
            import hashlib as _h
            agent.write_text(str(target), "nuovo", expected_sha256=_h.sha256(b"vecchio").hexdigest())
            self.assertEqual(
                victim.read_text(encoding="utf-8"), "intatto")
            self.assertEqual(
                target.read_text(encoding="utf-8"), "nuovo")

    def test_replace_over_cap_and_non_utf8_typed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = make_agent(root)
            binary = root / "b.bin"
            binary.write_bytes(b"\xff\xfe\x00abc")
            with self.assertRaises(AgentError):
                agent.replace_text(str(binary), "a", "b")

    def test_upload_backup_and_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "up.bin"
            target.write_bytes(b"vecchio")
            agent = make_agent(root)
            agent.upload_file(str(target), b"nuovo-contenuto")
            self.assertEqual(target.read_bytes(), b"nuovo-contenuto")
            path, data = agent.download_file(str(target))
            self.assertEqual(data, b"nuovo-contenuto")
            with self.assertRaises(AgentError):
                agent.upload_file(str(target), b"x" * 50_000_001)

    def test_plain_filename_validation(self):
        for name in ("a\\b.txt", "a/b.txt", "x:ads", "NUL.txt",
                     "name.", "name ", "a?b.txt"):
            with self.assertRaises(AgentError, msg=name):
                LocalAgent._validate_plain_filename(name)
        self.assertEqual(
            LocalAgent._validate_plain_filename("ok.txt"), "ok.txt")

    def test_launch_gate_reg_and_interpreter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = make_agent(root)
            reg = root / "evil.reg"
            reg.write_text("Windows Registry Editor", encoding="utf-8")
            with self.assertRaises(AgentError):
                agent._check_launch_path(reg)
            shell = root / "powershell.exe"
            shell.write_bytes(b"MZ")
            agent.config.enable_scripts = False
            with self.assertRaises(AgentError):
                agent._check_launch_path(shell)

    def test_search_apps_aliases_type(self):
        apps = [{"name": "Editor", "path": "/x/editor",
                 "aliases": "non-una-lista"}]
        result = LocalAgent.search_apps(apps, "editor")
        self.assertEqual(len(result), 1)

    def test_bat_metachars_rejected_any_platform(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "x.bat"
            script.write_text("@echo ciao", encoding="utf-8")
            agent = make_agent(root)
            with self.assertRaises(AgentError):
                agent.run_script(str(script), ["a & calc"])

    def test_script_registry_after_padding_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "pad.py"
            script.write_text(
                "#" + "x" * 300_000 +
                "\nimport subprocess\n"
                "subprocess.run(['reg', 'add', 'HKLM\\\\X'])\n",
                encoding="utf-8")
            agent = make_agent(root)
            with self.assertRaises(AgentError):
                agent.run_script(str(script), [])

    def test_script_output_capped_with_totals(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "loud.py"
            script.write_text(
                "print('x' * 300000)", encoding="utf-8")
            agent = make_agent(root)
            result = agent.run_script(str(script), [])
            shown = result.get("stdout", "")
            self.assertLessEqual(
                len(shown), agent_module.MAX_OUTPUT_CHARS + 1000)
            total = result.get("stdout_total_chars") or 0
            self.assertGreaterEqual(total, 300000)

    def test_token_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(AgentError):
                make_agent(root, token="corto")
            old = os.environ.get("MUSE_CONTROL_AGENT_TOKEN")
            os.environ["MUSE_CONTROL_AGENT_TOKEN"] = "bad;token"
            try:
                with self.assertRaises(AgentError):
                    LocalAgent(Config(
                        roots=[root], runtime_dir=root / "rt2"))
            finally:
                if old is None:
                    os.environ.pop("MUSE_CONTROL_AGENT_TOKEN", None)
                else:
                    os.environ["MUSE_CONTROL_AGENT_TOKEN"] = old


class HttpTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.agent = make_agent(self.root)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = int(sock.getsockname()[1])
        self.agent.config.port = self.port
        self.server = agent_module.make_server(
            self.agent.config, self.agent)
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self._tmp.cleanup()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection(
            "127.0.0.1", self.port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        result = (response.status, dict(response.getheaders()), data)
        conn.close()
        return result

    def test_host_bad_port_and_origin_userinfo(self):
        status, _, _ = self.request(
            "GET", "/api/status",
            headers={"Host": "127.0.0.1:99999",
                     "X-Muse-Control-Token": TOKEN})
        self.assertEqual(status, 403)
        status, _, _ = self.request(
            "GET", "/api/status",
            headers={"Origin": f"http://evil@127.0.0.1:{self.port}",
                     "X-Muse-Control-Token": TOKEN})
        self.assertEqual(status, 403)
        status, _, _ = self.request(
            "GET", "/api/status",
            headers={"Origin": f"https://127.0.0.1:{self.port}",
                     "X-Muse-Control-Token": TOKEN})
        self.assertEqual(status, 403)

    def test_non_ascii_token_is_401_not_500(self):
        status, _, _ = self.request(
            "GET", "/api/status",
            headers={"X-Muse-Control-Token": "tökén-non-ascii"})
        self.assertEqual(status, 401)

    def test_upload_requires_auth_and_action_header(self):
        target = self.root / "up.txt"
        path = "/api/upload?path=" + str(target)
        status, _, _ = self.request(
            "POST", path, body=b"dati",
            headers={"Content-Length": "4"})
        self.assertEqual(status, 401)
        self.assertFalse(target.exists())
        status, _, _ = self.request(
            "POST", path, body=b"dati",
            headers={"Content-Length": "4",
                     "X-Muse-Control-Token": TOKEN})
        self.assertEqual(status, 403)
        self.assertFalse(target.exists())
        status, _, _ = self.request(
            "POST", path, body=b"dati",
            headers={"Content-Length": "4",
                     "X-Muse-Control-Token": TOKEN,
                     "X-Muse-Control-Action": "1"})
        self.assertEqual(status, 200)
        self.assertEqual(target.read_bytes(), b"dati")

    def test_bad_content_length(self):
        for value in ("-1", "abc"):
            conn = http.client.HTTPConnection(
                "127.0.0.1", self.port, timeout=5)
            conn.putrequest("POST", "/api/action")
            conn.putheader("X-Muse-Control-Token", TOKEN)
            conn.putheader("X-Muse-Control-Action", "1")
            conn.putheader("Content-Length", value)
            conn.endheaders()
            response = conn.getresponse()
            response.read()
            self.assertEqual(response.status, 400, value)
            conn.close()

    def test_download_filename_header_safe(self):
        weird = self.root / 'a"b.txt'
        try:
            weird.write_text("ciao", encoding="utf-8")
        except OSError:
            self.skipTest("nome con virgolette non supportato")
        status, headers, data = self.request(
            "GET", "/api/download?path=" + str(weird),
            headers={"X-Muse-Control-Token": TOKEN})
        self.assertEqual(status, 200)
        disposition = headers.get("Content-Disposition", "")
        self.assertIn("filename*=UTF-8''", disposition)
        self.assertNotIn('a"b', disposition)


class PageContractTest(unittest.TestCase):
    def test_editor_sha_canonical_and_upload_header(self):
        page = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
        self.assertIn("wsPath.value = canonicalPath", page)
        self.assertIn("wsShaPath = savedPath", page)
        self.assertIn("'X-Muse-Control-Action':'1'", page)


if __name__ == "__main__":
    unittest.main(verbosity=2)
