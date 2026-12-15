#!/usr/bin/env python3
"""v63: barra comandi fuori HUD, dry-run/idempotenza/undo/verifica onesta.

Simulazione scenari reali completi con envelope vero di
_perform_guarded ({ok,action,result}): v62 lo trattava come risultato
e la verifica readback era falsa ma dichiarata ok.
"""
from __future__ import annotations
import hashlib, json, pathlib, sys, tempfile, unittest
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
import muse_contract as contract
from muse_agent_command import CommandMixin
from muse_agent_common import APP_VERSION, Config


class SimPC(CommandMixin):
    """PC simulato: catalogo app, finestre, file veri su disco temp."""
    def __init__(self, root):
        self.root = pathlib.Path(root)
        self.calls = []
        self.windows = [{"native_handle": 10, "title": "Esplora file",
                         "process_name": "explorer.exe",
                         "foreground": True}]
        self.apps = [
            {"name": "Blocco note", "path": "notepad.exe"},
            {"name": "Blocco note++", "path": "notepadpp.exe"},
            {"name": "Visual Studio Code", "path": "code.exe"}]
        self.launched = []
    def _perform_guarded(self, action, payload):
        self.calls.append(action)
        if action == "app_catalog":
            q = str(payload.get("query") or "").lower()
            apps = [a for a in self.apps if q in a["name"].lower()]
            inner = {"apps": apps, "total": len(self.apps),
                     "shown": len(apps), "total_matches": len(apps)}
        elif action in {"launch_app", "open_app_path", "open_desktop_file"}:
            name = str(payload.get("app") or payload.get("path") or "")
            self.launched.append(name)
            if "blocco" in name.lower() or "notepad" in name.lower():
                self.windows.append({
                    "native_handle": 20, "title": "Senza titolo - Blocco note",
                    "process_name": "notepad.exe", "foreground": True})
            inner = {"launched": True, "verified": True}
        elif action == "write_text":
            p = pathlib.Path(payload["path"])
            if p.exists() and not payload.get("expected_sha256") \
                    and not payload.get("confirmation_token"):
                inner = {"path": str(p), "written": False,
                         "requires_confirmation": True,
                         "confirmation_token": "tok",
                         "success": False}
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(payload["text"], encoding="utf-8")
                inner = {"path": str(p), "written": True, "success": True,
                         "sha256": hashlib.sha256(
                             payload["text"].encode()).hexdigest()}
        elif action == "replace_text":
            p = pathlib.Path(payload["path"])
            text = p.read_text(encoding="utf-8")
            assert text.count(payload["old_text"]) == 1
            text = text.replace(payload["old_text"], payload["new_text"])
            p.write_text(text, encoding="utf-8")
            inner = {"path": str(p), "written": True, "success": True,
                     "sha256": hashlib.sha256(text.encode()).hexdigest()}
        elif action == "read_text":
            inner = {"text": pathlib.Path(payload["path"]).read_text(
                encoding="utf-8")}
        elif action == "list_dir":
            entries = sorted(p.name for p in
                             pathlib.Path(payload["path"]).iterdir())
            inner = {"entries": entries, "total": len(entries),
                     "shown": len(entries), "omitted": 0}
        elif action in {"run_project_command", "run_script"}:
            inner = {"returncode": 0, "success": True, "summary": "ok"}
        elif action == "list_windows":
            inner = {"windows": self.windows, "total": len(self.windows)}
        elif action == "status":
            inner = {"app_version": APP_VERSION}
        else:
            raise AssertionError(action)
        return {"ok": True, "action": action, "result": inner,
                "frame_version": 1}
    def list_windows(self):
        return [dict(w) for w in self.windows]
    def _activate_window_hwnd(self, handle):
        for w in self.windows:
            w["foreground"] = w["native_handle"] == handle
        return {"verified": any(w["native_handle"] == handle
                                for w in self.windows)}
    def move_window_to_monitor(self, handle, monitor, **kw):
        return {"verified": True, "monitor": monitor}
    def window_action(self, handle, action):
        return {"verified": True, "window_action": action}


class V63Tests(unittest.TestCase):
    def test_scenario_completo_app_file_script_finestre(self):
        with tempfile.TemporaryDirectory() as td:
            pc = SimPC(td)
            path = str(pathlib.Path(td) / "note" / "prova.txt")
            r = pc.macro({"idempotency_key": "scenario-1", "steps": [
                {"verb": "suggest", "args": {"query": "launch bloc"}},
                {"verb": "apps", "args": {"query": "blocco"}},
                {"verb": "launch", "args": {
                    "app": "Blocco note", "verify_timeout_ms": 0}},
                {"verb": "write", "args": {"path": path,
                                           "text": "checklist v63"}},
                {"verb": "read", "args": {"path": path}},
                {"verb": "list", "args": {
                    "path": str(pathlib.Path(td) / "note")}},
                {"verb": "script", "args": {"text": "print(1)",
                                            "language": "python"}},
                {"verb": "windows", "args": {}},
                {"verb": "focus", "args": {"title": "Blocco note"}},
                {"verb": "move", "args": {"process": "notepad",
                                          "monitor": "1"}},
            ]})
            self.assertTrue(r["complete"], r)
            self.assertTrue(r["verified"])
            self.assertEqual(pathlib.Path(path).read_text(),
                             "checklist v63")
            write = r["results"][3]
            self.assertTrue(write["result"]["verification"]
                            ["matches_expected"])
            self.assertIn("undo_token", write["result"])
            launch = r["results"][2]
            self.assertTrue(launch["result"]["verification"]
                            ["window_matched"])
            suggest = r["results"][0]["result"]["suggestions"]
            self.assertTrue(any(s["kind"] == "app" for s in suggest))

    def test_dry_run_nessun_effetto(self):
        with tempfile.TemporaryDirectory() as td:
            pc = SimPC(td)
            path = str(pathlib.Path(td) / "x.txt")
            r = pc.macro({"dry_run": True, "steps": [
                {"verb": "launch", "args": {"app": "Blocco note"}},
                {"verb": "write", "args": {"path": path, "text": "no"}},
            ]})
            self.assertTrue(r["complete"], r)
            self.assertFalse(r["executed"])
            self.assertEqual(pc.launched, [])
            self.assertFalse(pathlib.Path(path).exists())
            plan = r["results"][0]["result"]
            self.assertEqual(plan["app_resolved"]["name"], "Blocco note")

    def test_idempotenza_replay_e_conflitto(self):
        with tempfile.TemporaryDirectory() as td:
            pc = SimPC(td)
            payload = {"verb": "launch", "idempotency_key": "k1",
                       "args": {"app": "Blocco note",
                                "verify_timeout_ms": 0}}
            first = pc.command(dict(payload))
            second = pc.command(dict(payload))
            self.assertTrue(first["ok"], first)
            self.assertTrue(second["replayed"])
            self.assertEqual(len(pc.launched), 1)
            conflict = pc.command({"verb": "status",
                                   "idempotency_key": "k1", "args": {}})
            self.assertFalse(conflict["ok"])
            self.assertEqual(conflict["error"]["kind"],
                             "idempotency_conflict")

    def test_undo_creazione_sovrascrittura_conflitto(self):
        with tempfile.TemporaryDirectory() as td:
            pc = SimPC(td)
            path = pathlib.Path(td) / "a.txt"
            r = pc.command({"text": f"write {path} :: prima"})
            self.assertTrue(r["ok"], r)
            token = r["result"]["undo_token"]
            # Sovrascrittura senza sha: NON ok (v62 dichiarava ok).
            r2 = pc.command({"verb": "write", "args": {
                "path": str(path), "text": "seconda"}})
            self.assertFalse(r2["ok"], r2)
            self.assertEqual(path.read_text(), "prima")
            # Undo creazione: file rimosso.
            u = pc.command({"text": f"undo {token}"})
            self.assertTrue(u["ok"], u)
            self.assertFalse(path.exists())
            # Undo sovrascrittura con sha.
            path.write_text("vecchio", encoding="utf-8")
            sha = hashlib.sha256(b"vecchio").hexdigest()
            r3 = pc.command({"verb": "write", "args": {
                "path": str(path), "text": "nuovo",
                "expected_sha256": sha}})
            self.assertTrue(r3["ok"], r3)
            path.write_text("manomesso", encoding="utf-8")
            u2 = pc.command({"verb": "undo", "args": {
                "undo_token": r3["result"]["undo_token"]}})
            self.assertFalse(u2["ok"])
            self.assertEqual(u2["error"]["kind"], "undo_conflict")

    def test_launch_senza_finestra_non_verificato(self):
        with tempfile.TemporaryDirectory() as td:
            pc = SimPC(td)
            r = pc.command({"verb": "launch", "args": {
                "app": "Visual Studio Code", "verify_timeout_ms": 0}})
            self.assertFalse(r["ok"], r)
            self.assertFalse(r["verified"])
            self.assertIn("warning", r["result"]["verification"])

    def test_errori_strutturati_e_sintassi(self):
        with tempfile.TemporaryDirectory() as td:
            pc = SimPC(td)
            r = pc.command({"text": "lanch Blocco note"})
            self.assertFalse(r["ok"])
            self.assertIn("launch", r["error"]["details"]["did_you_mean"])
            r = pc.command({"text": json.dumps(
                {"action": "macro", "steps": [{"verb": "status"}]})})
            self.assertTrue(r["ok"], r)
            r = pc.command({"text": "run git_status " + td})
            self.assertTrue(r["ok"], r)
            self.assertTrue(r["verified"])

    def test_agente_reale_scenario(self):
        from agent import LocalAgent
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            agent = LocalAgent(Config(
                roots=[root], runtime_dir=root / "runtime",
                enable_input=True, enable_write=True,
                enable_scripts=True, enable_clipboard=True))
            import time as _t
            agent._app_catalog_cache = {
                "apps": [{"name": "Blocco note", "path": "notepad.exe"}],
                "sources": {"start": 1}, "raw_total": 1,
                "duplicates_removed": 0, "sources_complete": True,
                "sources_status": {}, "scanned_at": "sim"}
            agent._app_catalog_cached_at = _t.monotonic()
            path = str(root / "macro.txt")
            out = agent.perform({"action": "macro",
                                 "idempotency_key": "real-1", "steps": [
                {"verb": "apps", "args": {"query": "blocco"}},
                {"verb": "write", "args": {"path": path,
                                           "text": "reale v63"}},
                {"verb": "read", "args": {"path": path}},
                {"verb": "script", "args": {"text": "print('ok')",
                                            "language": "python"}},
                {"verb": "windows", "args": {}},
            ]})
            result = out["result"]
            self.assertTrue(result["complete"], result)
            self.assertEqual(pathlib.Path(path).read_text(), "reale v63")
            # Replay macro: nessun rieseguito, stesso esito.
            out2 = agent.perform({"action": "macro",
                                  "idempotency_key": "real-1", "steps": [
                {"verb": "apps", "args": {"query": "blocco"}},
                {"verb": "write", "args": {"path": path,
                                           "text": "reale v63"}},
                {"verb": "read", "args": {"path": path}},
                {"verb": "script", "args": {"text": "print('ok')",
                                            "language": "python"}},
                {"verb": "windows", "args": {}},
            ]})
            self.assertTrue(out2["result"]["replayed"])
            # Dry-run agente reale: niente scritto.
            dry_path = str(root / "dry.txt")
            out3 = agent.perform({"action": "command", "verb": "write",
                                  "dry_run": True, "args": {
                                      "path": dry_path, "text": "no"}})
            self.assertTrue(out3["result"]["ok"], out3)
            self.assertFalse(pathlib.Path(dry_path).exists())

    def test_ui_barra_fuori_hud_json_dom(self):
        for marker in ('id="cmdBtn"', 'id="cmdPanel"', 'id="cmdInput"',
                       'id="cmdResultJson"', 'id="cmdTemplates"',
                       'id="cmdSuggest"', "Commands: open commands",
                       "Command for the PC", "Run command",
                       "Simulate (dry-run)", "idempotency_key",
                       "ctrlKey", "renderCmdTemplates"):
            self.assertIn(marker, PAGE)
        self.assertNotIn('id="wsCommand"', PAGE)
        # Barra fuori dal workspace HUD: cmdBtn prima di workspace.
        self.assertLess(PAGE.index('id="cmdBtn"'),
                        PAGE.index('id="workspace"'))
        self.assertEqual(APP_VERSION, "v81")
        self.assertEqual(contract.CONTRACT_VERSION, "v81.1")
        contract.validate_payload("command", {
            "action": "command", "verb": "write", "dry_run": True,
            "idempotency_key": "k", "args": {}})
        contract.validate_payload("macro", {
            "action": "macro", "dry_run": True,
            "idempotency_key": "k", "steps": [{"verb": "status"}]})


if __name__ == "__main__":
    unittest.main()
