import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class LicenseGithubTests(unittest.TestCase):
    def test_apache_license_present(self):
        text = (ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("Apache License", text)
        self.assertIn("Version 2.0, January 2004", text)
        self.assertIn("Copyright 2026 The MUSE//CONTROL contributors", text)
        self.assertIn("Grant of Patent License", text)
        self.assertNotIn("[yyyy]", text)
        self.assertNotIn("[name of copyright owner]", text)

    def test_readme_and_release_include_license(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertTrue(readme.startswith("# MUSE//CONTROL\n"))
        self.assertNotIn("# MUSE//CONTROL v", readme)
        self.assertIn("Current release: v81", readme)
        self.assertIn("assets/demo.gif", readme)
        self.assertIn("## Quickstart", readme)
        self.assertLess(len(readme.splitlines()), 160)
        self.assertNotIn("ERRORS-WEB-MODE", readme)
        self.assertLess(readme.index("## Quickstart"), readme.index("## How it works"))
        self.assertIn("Apache License 2.0", readme)
        self.assertIn("[LICENSE](LICENSE)", readme)
        self.assertNotIn("To be decided", readme)
        release = (ROOT / "release/make_release.py").read_text(encoding="utf-8")
        self.assertIn('"LICENSE"', release)

    def test_screenshot_assets_listed_for_validation(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for name in ("demo.gif", "monitor.png", "command-bar.png", "macro.png",
                     "physical-consent.png", "audit.png"):
            self.assertTrue((ROOT / "assets" / name).is_file(), name)
            self.assertIn(f"assets/{name}", readme)


if __name__ == "__main__":
    unittest.main()
