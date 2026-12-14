#!/usr/bin/env python3
"""Launch uses a verified catalogue entry, not an English allowlist.

Evidenza v63 PC reale: audit PASS 22/22, `apps blocco note` 1/87
launchable=true, `launch Blocco note` -> App non consentita.
Simulazione catalogo realistico italiano/UWP/Win32/omonimi.
"""
from __future__ import annotations
import pathlib, sys, tempfile, time, unittest
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import muse_contract as contract
from muse_agent_apps import AppsMixin
from muse_agent_command import CommandMixin
from muse_agent_common import APP_VERSION, AgentError, Config

CATALOG = [
    {"name": "Blocco note", "label": "Blocco note",
     "aliases": ["Notepad"],
     "path": r"C:\Windows\System32\notepad.exe",
     "uri": r"shell:AppsFolder\Microsoft.WindowsNotepad_8wekyb3d8bbwe!App",
     "app_id": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App",
     "sources": ["start-apps", "system"], "launchable": True},
    {"name": "Impostazioni", "label": "Impostazioni",
     "aliases": ["Settings"], "path": "", "uri": "ms-settings:",
     "app_id": "windows.immersivecontrolpanel_cw5n1h2txyewy!microsoft.windows.immersivecontrolpanel",
     "sources": ["start-apps", "system"], "launchable": True},
    {"name": "Calcolatrice", "label": "Calcolatrice",
     "aliases": ["Calculator"], "path": "", "uri": "calculator:",
     "sources": ["system"], "launchable": True},
    {"name": "Esplora file", "label": "Esplora file",
     "aliases": ["Explorer", "File Explorer"],
     "path": r"C:\Windows\explorer.exe",
     "sources": ["system"], "launchable": True},
    {"name": "Visual Studio Code", "label": "Visual Studio Code",
     "path": r"C:\Users\user\AppData\Local\Programs\Microsoft VS Code\Code.exe",
     "target_path": r"C:\Users\user\AppData\Local\Programs\Microsoft VS Code\Code.exe",
     "sources": ["start-menu-user"], "launchable": True},
    {"name": "Brave", "label": "Brave (Program Files)",
     "path": r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
     "sources": ["start-menu-all"], "launchable": True,
     "duplicate_name": True},
    {"name": "Brave", "label": "Brave (AppData)",
     "path": r"C:\Users\user\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe",
     "sources": ["desktop"], "launchable": True,
     "duplicate_name": True},
    {"name": "Vecchia App", "label": "Vecchia App", "path": "",
     "install_location": r"C:\Program Files\VecchiaApp",
     "sources": ["uninstall"], "launchable": False},
] + [{"name": f"App {i:02d}", "label": f"App {i:02d}",
      "path": rf"C:\Program Files\App{i}\app{i}.exe",
      "sources": ["start-menu-all"], "launchable": True}
     for i in range(79)]  # totale 87 come evidenza v63


class SimPC(CommandMixin):
    def __init__(self):
        self.opened = []
        self.windows = [{"native_handle": 10, "title": "Esplora file",
                         "process_name": "explorer.exe",
                         "foreground": True}]

    def _perform_guarded(self, action, payload):
        if action == "app_catalog":
            q = str(payload.get("query") or "")
            apps = AppsMixin.search_apps([dict(a) for a in CATALOG], q)
            inner = {"apps": apps, "total": len(CATALOG),
                     "shown": len(apps), "total_matches": len(apps)}
        elif action == "open_app_path":
            self.opened.append(dict(payload))
            target = (str(payload.get("uri") or "") + " " +
                      str(payload.get("path") or "")).lower()
            if "notepad" in target:
                self.windows.append({
                    "native_handle": 20,
                    "title": "Senza titolo - Blocco note",
                    "process_name": "Notepad.exe", "foreground": True})
            elif "code.exe" in target:
                self.windows.append({
                    "native_handle": 21, "title": "Visual Studio Code",
                    "process_name": "Code.exe", "foreground": True})
            inner = {"opened_app": payload.get("uri") or payload.get("path"),
                     "path": payload.get("path") or None,
                     "uri": payload.get("uri") or None, "verified": True}
        elif action == "status":
            inner = {"app_version": APP_VERSION}
        else:
            raise AssertionError(action)
        return {"ok": True, "action": action, "result": inner}

    def list_windows(self):
        return [dict(w) for w in self.windows]

    def move_window_to_monitor(self, handle, monitor, **kw):
        return {"verified": True, "monitor": monitor,
                "native_handle": handle}


class V65Tests(unittest.TestCase):
    def test_evidenza_v63_blocco_note_1_su_87(self):
        pc = SimPC()
        apps = pc.command({"text": "apps blocco note"})
        self.assertTrue(apps["ok"], apps)
        self.assertEqual(apps["result"]["total"], 87)
        self.assertEqual(apps["result"]["shown"], 1)
        self.assertTrue(apps["result"]["apps"][0]["launchable"])
        r = pc.command({"text": "launch Blocco note"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["mapped_action"], "open_app_path")
        self.assertEqual(r["result"]["launched"], "Blocco note")
        self.assertEqual(r["result"]["resolved_from"], "app_catalog")
        self.assertIn("WindowsNotepad", pc.opened[0]["uri"])
        self.assertTrue(r["result"]["verification"]["window_matched"])
        self.assertNotIn("App non consentita", str(r))

    def test_risoluzione_nome_alias_label_id_path_uri(self):
        cases = [
            ({"app": "Notepad"}, "Blocco note", "alias_exact"),
            ({"app": "blocco"}, "Blocco note", "name_prefix"),
            ({"app": "Settings"}, "Impostazioni", "alias_exact"),
            ({"app_id": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"},
             "Blocco note", "app_id_exact"),
            ({"uri": "ms-settings:"}, "Impostazioni", "uri_exact"),
            ({"path": r"c:/windows/system32/NOTEPAD.EXE"},
             "Blocco note", "path_exact"),
            ({"label": "Brave (AppData)"}, "Brave", "label_exact"),
            ({"app": "Visual Studio Code"}, "Visual Studio Code",
             "name_exact"),
        ]
        for args, name, kind in cases:
            resolved = AppsMixin.resolve_app_entry(
                [dict(a) for a in CATALOG], **{
                    "query": args.get("app", ""),
                    "app_id": args.get("app_id", ""),
                    "path": args.get("path", ""),
                    "uri": args.get("uri", ""),
                    "label": args.get("label", "")})
            self.assertEqual(resolved["entry"]["name"], name, args)
            self.assertEqual(resolved["match_kind"], kind, args)
            self.assertTrue(resolved["candidates"], args)

    def test_ambiguo_non_lanciabile_assente_candidati(self):
        pc = SimPC()
        r = pc.command({"text": "launch Brave"})
        self.assertFalse(r["ok"], r)
        self.assertEqual(r["error"]["kind"], "app_ambiguous")
        self.assertEqual(len(r["error"]["details"]["candidates"]), 2)
        self.assertEqual(pc.opened, [])
        r = pc.command({"text": "launch Vecchia App"})
        self.assertFalse(r["ok"], r)
        self.assertEqual(r["error"]["kind"], "app_not_launchable")
        self.assertTrue(r["error"]["details"]["candidates"])
        r = pc.command({"text": "launch Bloco note"})
        self.assertFalse(r["ok"], r)
        self.assertEqual(r["error"]["kind"], "app_not_found")
        self.assertTrue(any(c["name"] == "Blocco note" for c in
                            r["error"]["details"]["candidates"]))
        # Path arbitrario non in catalogo: launch rifiuta, open resta
        # il verbo per programmi/file espliciti.
        r = pc.command({"verb": "launch", "args": {
            "path": r"C:\Temp\evil.exe"}})
        self.assertFalse(r["ok"], r)
        self.assertEqual(r["error"]["kind"], "app_not_found")

    def test_dry_run_stessa_risoluzione_zero_effetti(self):
        pc = SimPC()
        r = pc.command({"verb": "launch", "dry_run": True,
                        "args": {"app": "Blocco note"}})
        self.assertTrue(r["ok"], r)
        plan = r["result"]
        self.assertFalse(plan["executed"])
        self.assertEqual(plan["mapped_action"], "open_app_path")
        self.assertEqual(plan["app_resolved"]["name"], "Blocco note")
        self.assertIn("WindowsNotepad",
                      plan["app_launch_target"]["uri"])
        self.assertEqual(pc.opened, [])
        r = pc.command({"verb": "launch", "dry_run": True,
                        "args": {"app": "Brave"}})
        self.assertFalse(r["result"]["verified"])
        self.assertEqual(len(r["result"]["app_candidates"]), 2)

    def test_merge_system_start_apps_una_entry_lanciabile(self):
        entries = [
            {"name": "Blocco note", "path": "", "sources": ["start-apps"],
             "uri": r"shell:AppsFolder\Microsoft.WindowsNotepad_8wekyb3d8bbwe!App",
             "app_id": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App",
             "launchable": True},
            {"name": "Blocco note",
             "path": r"C:\Windows\System32\notepad.exe",
             "sources": ["system"], "aliases": ["Notepad"],
             "launchable": True},
        ]
        merged, removed = AppsMixin._merge_app_entries(entries)
        self.assertEqual(len(merged), 1)
        self.assertEqual(removed, 1)
        self.assertTrue(merged[0]["launchable"])
        resolved = AppsMixin.resolve_app_entry(merged, query="Blocco note")
        self.assertIn("WindowsNotepad", resolved["target"]["uri"])

    def test_agente_reale_launch_app_catalogo(self):
        from agent import LocalAgent
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            exe = root / "BloccoNote.exe"
            exe.write_bytes(b"MZ")
            agent = LocalAgent(Config(
                roots=[root], runtime_dir=root / "runtime",
                enable_input=True, enable_write=True,
                enable_scripts=True, enable_clipboard=True))
            agent._app_catalog_cache = {
                "apps": [{"name": "Blocco note", "label": "Blocco note",
                          "aliases": ["Notepad"], "path": str(exe),
                          "sources": ["system"], "launchable": True}],
                "sources": {"system": 1}, "raw_total": 1,
                "duplicates_removed": 0, "sources_complete": True,
                "sources_status": {}, "scanned_at": time.time()}
            agent._app_catalog_cached_at = time.monotonic()
            opened = []
            agent.open_app_path = lambda path, uri="": opened.append(
                (path, uri)) or {"opened_app": path, "path": path,
                                 "uri": uri or None}
            agent.list_windows = lambda: []
            import muse_agent_shell as _shell
            _shell.time.sleep = lambda _s: None
            out = agent.launch_app("Blocco note", "1")
            self.assertEqual(out["launched"], "Blocco note")
            self.assertEqual(opened, [(str(exe), "")])
            with self.assertRaises(AgentError) as ctx:
                agent.launch_app("App Inesistente", "1")
            self.assertEqual(ctx.exception.details["kind"],
                             "app_not_found")

    def test_versione_contratto_feature(self):
        self.assertEqual(APP_VERSION, "v72")
        self.assertEqual(contract.CONTRACT_VERSION, "v72.1")
        features = SimPC().command_catalog()["features"]
        self.assertTrue(features["launch_catalog_entry_verified"])
        self.assertTrue(features["launch_candidates_on_error"])


if __name__ == "__main__":
    unittest.main()
