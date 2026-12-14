#!/usr/bin/env python3
"""v62 command/macro: app/file/script/finestre senza Start/mouse."""
from __future__ import annotations
import pathlib, sys, tempfile, unittest
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src")); sys.path.insert(0, str(ROOT / "tests" / "fixtures"))
PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
import muse_contract as contract
from muse_agent_command import CommandMixin, COMMAND_VERBS
from muse_agent_common import APP_VERSION, Config
from windows_sim import WindowsSim

class Fake(CommandMixin):
    def __init__(self, root):
        self.root = pathlib.Path(root); self.calls = []
        self.windows = [{"native_handle": 10, "title": "Blocco note",
                         "process_name": "notepad.exe", "foreground": True}]
    def _perform_guarded(self, action, payload):
        return self.perform(payload)["result"]
    def perform(self, payload):
        self.calls.append(dict(payload)); a = payload["action"]
        if a == "app_catalog":
            apps = [{"name": "Blocco note", "path": "notepad.exe"}]
            return {"result": {"apps": apps, "total": 1, "shown": 1}}
        if a in {"launch_app", "open_app_path", "open_desktop_file"}:
            return {"result": {"launched": True, "verified": True}}
        if a == "write_text":
            p = pathlib.Path(payload["path"]); p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(payload["text"], encoding="utf-8")
            return {"result": {"path": str(p), "verified": True}}
        if a == "read_text":
            return {"result": {"text": pathlib.Path(payload["path"]).read_text(encoding="utf-8")}}
        if a == "list_dir":
            return {"result": {"entries": [p.name for p in pathlib.Path(payload["path"]).iterdir()],
                               "total": 1, "shown": 1, "omitted": 0}}
        if a in {"run_project_command", "run_script"}:
            return {"result": {"returncode": 0, "success": True, "summary": "ok"}}
        if a == "list_windows":
            return {"result": {"windows": self.windows, "total": 1}}
        if a == "status":
            return {"result": {"app_version": APP_VERSION}}
        raise AssertionError(a)
    def list_windows(self): return list(self.windows)
    def _activate_window_hwnd(self, handle):
        return {"verified": handle == 10, "foreground_after": handle}
    def move_window_to_monitor(self, handle, monitor, **kw):
        return {"verified": True, "inside_monitor": True, "monitor": monitor}
    def window_action(self, handle, action):
        return {"verified": True, "window_action": action}

class CommandTests(unittest.TestCase):
    def test_catalog_text_apps_launch(self):
        with tempfile.TemporaryDirectory() as td:
            f = Fake(td)
            self.assertIn("launch", COMMAND_VERBS)
            r = f.command({"text": "apps blocco note"})
            self.assertEqual(r["result"]["apps"][0]["name"], "Blocco note")
            self.assertFalse(r["mouse_used"]); self.assertFalse(r["hud_used"])
            r = f.command({"verb": "launch", "args": {"app": "Blocco note", "monitor": "1"}})
            self.assertTrue(r["verified"]); self.assertEqual(r["mapped_action"], "open_app_path")

    def test_macro_write_read_list_run_windows_focus_move(self):
        with tempfile.TemporaryDirectory() as td:
            f = Fake(td); path = str(pathlib.Path(td) / "sub" / "prova.txt")
            r = f.macro({"steps": [
                {"verb": "write", "args": {"path": path, "text": "ciao v62"}},
                {"verb": "read", "args": {"path": path}},
                {"verb": "list", "args": {"path": str(pathlib.Path(td) / "sub")}},
                {"verb": "run", "args": {"command": "git_status", "path": td}},
                {"verb": "script", "args": {"text": "print(1)", "language": "python"}},
                {"verb": "windows", "args": {}},
                {"verb": "focus", "args": {"title": "Blocco note"}},
                {"verb": "move", "args": {"process": "notepad", "monitor": "1"}},
            ]})
            self.assertTrue(r["complete"], r)
            self.assertEqual(r["results"][1]["result"]["text"], "ciao v62")
            self.assertTrue(r["results"][0]["result"]["verification"]["matches_expected"])
            self.assertFalse(r["mouse_used"])

    def test_macro_stop_on_error_and_unknown(self):
        with tempfile.TemporaryDirectory() as td:
            f = Fake(td)
            r = f.macro({"steps": [{"verb": "nope", "args": {}},
                                   {"verb": "status", "args": {}}]})
            self.assertFalse(r["complete"]); self.assertEqual(r["shown"], 1)

    def test_real_agent_command_write_read_catalog(self):
        sys.path.insert(0, str(ROOT / "src"))
        from agent import LocalAgent
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            agent = LocalAgent(Config(roots=[root], runtime_dir=root / "runtime",
                                      enable_input=True, enable_write=True,
                                      enable_scripts=True, enable_clipboard=True))
            import time as _time
            agent._app_catalog_cache = {"apps": [{"name": "Blocco note", "path": "notepad.exe"}],
                "sources": {"start": 1}, "raw_total": 1, "duplicates_removed": 0,
                "sources_complete": True, "sources_status": {}, "scanned_at": "sim"}
            agent._app_catalog_cached_at = _time.monotonic()
            path = str(root / "macro.txt")
            out = agent.perform({"action": "macro", "steps": [
                {"verb": "write", "args": {"path": path, "text": "reale"}},
                {"verb": "read", "args": {"path": path}},
                {"verb": "apps", "args": {"query": "zzz-inesistente"}},
            ]})
            result = out["result"]
            self.assertTrue(result["complete"], result)
            self.assertEqual(pathlib.Path(path).read_text(), "reale")
            self.assertIn("command", agent.status()["supported_actions"])
            self.assertIn("macro", agent.status()["supported_actions"])

    def test_contract_ui_version(self):
        contract.validate_payload("command", {"action": "command", "verb": "apps", "args": {}})
        contract.validate_payload("macro", {"action": "macro", "steps": [{"verb": "status"}]})
        self.assertIn('id="cmdInput"', PAGE)
        self.assertIn("action:'command'", PAGE)
        self.assertEqual(APP_VERSION, "v76")
        self.assertEqual(contract.CONTRACT_VERSION, "v76.1")

if __name__ == "__main__":
    unittest.main()
