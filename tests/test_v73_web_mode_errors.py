"""v75 web-mode errors: aliases, PowerShell resolver, script execution,
search caps, content alias, Enter no-lock, paste submit."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import muse_contract as contract  # noqa: E402
import muse_agent_common as common  # noqa: E402
from muse_agent_common import APP_VERSION  # noqa: E402

PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
DOCS = (ROOT / "docs" / "ERRORS-WEB-MODE.md").read_text(encoding="utf-8")


def make_agent(tmp):
    os.environ.setdefault("MUSE_CONTROL_DEMO", "1")
    import agent as agent_mod
    cfg = agent_mod.Config(roots=[Path(tmp)], runtime_dir=Path(tmp),
                           enable_input=True, enable_write=True,
                           enable_scripts=True, enable_clipboard=True)
    return agent_mod.LocalAgent(cfg)


class V73(unittest.TestCase):
    def test_version(self):
        self.assertEqual(APP_VERSION, "v80")
        self.assertEqual(contract.CONTRACT_VERSION, "v80.1")
        self.assertIn("PAGE_VERSION = 'v80'", PAGE)

    def test_aliases_canonical(self):
        self.assertEqual(contract.normalize_payload(
            {"action": "batch", "steps": []})["action"], "macro")
        ps = contract.normalize_payload(
            {"action": "ps", "command": "Get-Date"})
        self.assertEqual((ps["action"], ps["language"], ps["text"]),
                         ("run_script", "powershell", "Get-Date"))
        sh = contract.normalize_payload(
            {"action": "shell", "content": "echo hi"})
        self.assertEqual((sh["action"], sh["language"], sh["text"]),
                         ("run_script", "cmd", "echo hi"))
        w = contract.normalize_payload(
            {"action": "write_text", "path": "x", "content": "hello"})
        self.assertEqual(w["text"], "hello")
        with self.assertRaises(contract.ContractError):
            contract.normalize_payload(
                {"action": "write_text", "path": "x",
                 "text": "a", "content": "b"})
        for needle in ("batch", "WinError 2", "22 s", "0-byte",
                       "paste_empty", "direct_key"):
            self.assertIn(needle, DOCS)

    def test_powershell_resolver_absolute(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "pwsh.exe"
            fake.write_text("x")
            with mock.patch.dict(os.environ, {"MUSE_PWSH": str(fake)}):
                self.assertEqual(common.powershell_executable(), str(fake))
                self.assertEqual(common.powershell_command_prefix()[0],
                                 str(fake))
        src = (ROOT / "src" / "muse_agent_common.py").read_text()
        self.assertIn("WindowsPowerShell", src)
        self.assertNotIn('return ["powershell.exe"', src)

    def test_write_content_not_zero_bytes_and_batch_ps_shell(self):
        with tempfile.TemporaryDirectory() as tmp:
            ag = make_agent(tmp)
            target = str(Path(tmp) / "out.txt")
            out = ag.perform({"action": "batch", "steps": [
                {"verb": "write",
                 "args": {"path": target, "content": "ciao v75"}},
                {"verb": "read", "args": {"path": target}}]})
            self.assertTrue(out["result"]["ok"], out)
            self.assertEqual(Path(target).read_text(), "ciao v75")
            # shell inline on non-Windows: honest cmd_missing, no fake ok
            if sys.platform != "win32":
                with self.assertRaises(Exception) as cm:
                    ag.perform({"action": "shell", "text": "echo hi"})
                self.assertIn("cmd", str(cm.exception).lower())

    def test_run_script_ps1_bat_honest_or_executed(self):
        with tempfile.TemporaryDirectory() as tmp:
            ag = make_agent(tmp)
            bat = Path(tmp) / "x.bat"
            bat.write_text("@echo bat-ran\r\n")
            if sys.platform != "win32" and not __import__("shutil").which("wine"):
                with self.assertRaises(Exception) as cm:
                    ag.run_script(str(bat), [])
                self.assertIn("not executed", str(cm.exception))
            ps1 = Path(tmp) / "x.ps1"
            ps1.write_text("Write-Output 'ps-ran'\n")
            if common.powershell_executable():
                res = ag.run_script(str(ps1), [])
                self.assertTrue(res["executed"])
                self.assertIn("ps-ran", res.get("stdout", ""))
            else:
                with self.assertRaises(Exception):
                    ag.run_script(str(ps1), [])

    def test_search_regex_caps(self):
        import muse_workspace as ws
        self.assertLessEqual(ws.MAX_SEARCH_SECONDS, 8.0)
        self.assertLessEqual(ws.DEFAULT_SEARCH_SECONDS, 5.0)
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "a.txt").write_text("alpha123\nbeta\n" + "x" * 20000)
            ag = make_agent(tmp)
            res = ag.perform({"action": "search_text", "path": tmp,
                              "query": r"alpha\d+", "regex": True,
                              "max_seconds": 99})["result"]
            self.assertEqual(res["shown"], 1)
            self.assertLessEqual(res["limits"]["max_seconds"], 8.0)

    def test_paste_submit_clipboard_and_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            ag = make_agent(tmp)
            ag.clipboard("set", "from-clipboard")
            typed, keys = [], []
            ag.direct_type = lambda text: typed.append(text) or {"verified": True}
            ag.direct_key = lambda key: keys.append(key) or {"verified": True}
            out = ag.command({"verb": "paste",
                              "args": {"text": "", "submit": True}})
            self.assertTrue(out["ok"], out)
            self.assertEqual("".join(typed), "from-clipboard")
            self.assertEqual(keys, ["Enter"])
            self.assertTrue(out["result"]["submitted"])
            ag.clipboard("set", "")
            out = ag.command({"verb": "paste", "args": {"submit": True}})
            self.assertTrue(out["ok"], out)
            self.assertEqual(keys, ["Enter", "Enter"])
            out = ag.command({"verb": "paste", "args": {}})
            self.assertFalse(out["ok"])

    def test_enter_no_lock_page(self):
        self.assertIn("no locked target", PAGE)
        self.assertIn("sendKeyCombo([...mods, main].join('+'))", PAGE)


if __name__ == "__main__":
    unittest.main(verbosity=2)
