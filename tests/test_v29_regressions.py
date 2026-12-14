#!/usr/bin/env python3
"""Regressioni batteria v28 -> v29 (statici + comportamento locale)."""
import sys, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import agent as agent_module

class V29Tests(unittest.TestCase):
    def test_page_envelope_monitor_wins(self):
        page = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
        self.assertIn("monitor,\n    ...payload", page)
        self.assertIn("dismiss_shell", page)
        self.assertIn("context_menu", page)
        self.assertIn("muse-control-onboarding-v71", page)
        self.assertNotIn("prova.txt", page)
        self.assertNotIn("iph"+"ox", page.lower())

    def test_no_personal_names(self):
        for path in ROOT.rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts \
                    and "runtime" not in path.parts \
                    and path.suffix in {".py", ".html", ".md", ".bat", ".ps1", ".yml"}:
                text = path.read_text(encoding="utf-8", errors="ignore").lower()
                self.assertNotIn("iph"+"ox", text, str(path))

    def test_wasapi_lpcguid_pointer(self):
        source = (ROOT / "src" / "muse_media.py").read_text(encoding="utf-8")
        self.assertIn("IntPtr eventContext", source)
        self.assertNotIn("Guid eventContext", source)
        self.assertIn("AllocHGlobal", source)

    def test_switch_monitor_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = agent_module.Config(roots=[Path(tmp)], runtime_dir=Path(tmp)/"r",
                                         token="t"*40, monitor="1")
            agent = agent_module.LocalAgent(config)
            agent.available_monitors = lambda refresh=False: [
                {"number":1,"primary":True,"left":0,"top":0,"width":1920,"height":1080},
                {"number":2,"primary":False,"left":1920,"top":0,"width":1920,"height":1080}]
            result = agent.switch_monitor("2")
            self.assertEqual(result["selected_monitor"], "2")
            self.assertEqual(agent.config.monitor, "2")
            self.assertEqual(agent.monitor_bounds("2")["left"], 1920)

    def test_dedup_name_bounds(self):
        elements = [
            {"role":"Text","name":"18:10","x":10,"y":10,"width":50,"height":20},
            {"role":"Button","name":"18:10","x":10,"y":10,"width":50,"height":20,
             "automation_id":"clock"},
            {"role":"Button","name":"Altro","x":100,"y":10,"width":50,"height":20},
        ]
        deduped, removed = agent_module.LocalAgent._dedup_semantic_elements(elements)
        self.assertEqual(removed, 1)
        self.assertEqual(len(deduped), 2)
        self.assertEqual(deduped[0]["role"], "Button")

    def test_app_name_key_and_merge(self):
        self.assertEqual(agent_module.LocalAgent._app_name_key("App (64-bit) 1.2.3"), "app")
        apps = [
            {"name":"App","path":r"C:\Start\App.lnk","source":"start","sources":["start"],
             "target_path":r"C:\Apps\app.exe"},
            {"name":"App","path":r"C:\Desktop\App.lnk","source":"desktop","sources":["desktop"],
             "target_path":r"C:\Apps\app.exe"},
            {"name":"App 2.0","path":"","source":"uninstall","sources":["uninstall"],
             "install_location":r"C:\Apps"},
        ]
        merged, removed = agent_module.LocalAgent._merge_app_entries(apps)
        self.assertEqual(len(merged), 1)
        self.assertEqual(removed, 2)

if __name__ == "__main__":
    unittest.main()
