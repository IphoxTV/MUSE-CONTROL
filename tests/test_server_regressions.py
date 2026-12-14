#!/usr/bin/env python3
"""Regressioni lato server (agent/workspace/media/capture).

Niente page.html, niente UIA: solo i quattro moduli server e i loro
schemi. Esecuzione: python3 -m unittest tests.test_server_regressions
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent import AgentError, Config, LocalAgent  # noqa: E402
import muse_capture as cap  # noqa: E402
import muse_media as media  # noqa: E402
from muse_workspace import Workspace, parse_git_status_porcelain  # noqa: E402

try:
    from PIL import Image
    HAS_PIL = True
except ImportError:
    HAS_PIL = False


def make_agent(root: Path, **kwargs) -> LocalAgent:
    return LocalAgent(Config(
        roots=[root], runtime_dir=root / "runtime",
        token="x" * 40, **kwargs))


class TruncationSchemaTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "progetto"
        self.root.mkdir(parents=True)
        self.agent = make_agent(self.root, enable_write=True)
        self.ws = Workspace([self.root], enable_write=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_list_dir_cap_real_total_shown_omitted(self) -> None:
        folder = self.root / "molti"
        folder.mkdir()
        for index in range(505):
            (folder / f"f{index:04d}.txt").write_text("x", encoding="utf-8")
        listing = self.agent.list_dir(str(folder))
        self.assertEqual(listing["total"], 505)
        self.assertEqual(listing["shown"], 500)
        self.assertEqual(len(listing["entries"]), 500)
        self.assertEqual(listing["omitted"], 5)
        self.assertEqual(listing["cap"], 500)
        self.assertTrue(listing["truncated"])
        self.assertIn("500", listing["truncated_reason"])
        small = self.root / "piccola"
        small.mkdir()
        (small / "a.txt").write_text("x", encoding="utf-8")
        listing = self.agent.list_dir(str(small))
        self.assertEqual((listing["total"], listing["shown"],
                          listing["omitted"]), (1, 1, 0))
        self.assertFalse(listing["truncated"])
        self.assertEqual(listing["truncated_reason"], "")

    def test_search_cap_200_never_201_row_null_or_1based(self) -> None:
        target = self.root / "needle.txt"
        target.write_text("\n".join(f"needle {i}" for i in range(250)))
        result = self.ws.search("needle", max_matches_per_file=200)
        # filename + contenuto: il cap è un tetto, mai cap+1.
        self.assertEqual(result["shown_matches"], 200)
        self.assertEqual(len(result["matches"]), 200)
        self.assertEqual(result["cap"], 200)
        self.assertTrue(result["truncated"])
        self.assertIsNone(result["total_matches"])
        for match in result["matches"]:
            self.assertTrue(match["row"] is None or match["row"] >= 1)
            self.assertEqual(match["row"], match["line"])
        filename = [m for m in result["matches"]
                    if m["kind"] == "filename"]
        self.assertEqual(len(filename), 1)
        self.assertIsNone(filename[0]["row"])
        # Stesso schema via agent (molti file: cap globale).
        many = self.root / "molti"
        many.mkdir()
        for index in range(210):
            (many / f"needle{index}.txt").write_text("needle\n", encoding="utf-8")
        via_agent = self.agent.search_text(str(many), "needle")
        self.assertEqual(via_agent["shown_matches"], 200)
        self.assertIsNone(via_agent["total_matches"])

    def test_search_complete_total_is_true_total(self) -> None:
        (self.root / "a.txt").write_text("ciao\nciao\n", encoding="utf-8")
        result = self.ws.search("ciao")
        self.assertFalse(result["truncated"])
        self.assertEqual(result["total_matches"], 2)
        self.assertEqual(result["shown_matches"], 2)
        self.assertEqual([m["row"] for m in result["matches"]], [1, 2])

    def test_read_many_and_snapshot_totals(self) -> None:
        (self.root / "a.txt").write_text("x" * 50)
        result = self.ws.read_many(["a.txt"] * 25)
        self.assertEqual(result["total"], 25)
        # v39: dedup prima del cap, duplicati non consumano slot.
        self.assertEqual(result["shown"], 1)
        self.assertEqual(result["duplicates_removed"], 24)
        self.assertEqual(result["omitted"], 0)
        self.assertFalse(result["truncated"])
        exact = self.ws.read_many(["a.txt"], max_total_chars=100)
        self.assertFalse(exact["truncated"])
        snap = self.ws.snapshot(".", include_git=False,
                                include_hashes=True, hash_max_files=1)
        self.assertEqual(snap["tree_shown"], len(snap["tree"]))
        self.assertEqual(snap["hashes_shown"], 1)
        self.assertFalse(snap["hashes_truncated"]
                         and snap["hashes_omitted"] == 0)


class GitStructuredTest(unittest.TestCase):
    def test_parse_porcelain_structured(self) -> None:
        result = parse_git_status_porcelain(
            "## main...origin/main [ahead 2, behind 1]\x00"
            " M a b.py\x00A  staged.py\x00?? nuovo.txt\x00"
            "R  nuovo.py\x00vecchio.py\x00UU conflitto.py\x00")
        self.assertEqual(result["branch"], "main")
        self.assertEqual(result["upstream"], "origin/main")
        self.assertEqual((result["ahead"], result["behind"]), (2, 1))
        self.assertEqual(result["changed_total"], 5)
        self.assertEqual(result["counts"]["untracked"], 1)
        self.assertEqual(result["counts"]["conflicted"], 1)
        self.assertFalse(result["clean"])
        self.assertIn("main", result["summary"])
        rename = [e for e in result["entries"]
                  if e["label"] == "rinominato"][0]
        self.assertEqual(rename["original_path"], "vecchio.py")
        self.assertNotIn("stdout", result)

    def test_git_status_agent_not_raw(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = make_agent(root)

            def git(*args: str) -> None:
                subprocess.run(["git", "-C", str(root), *args],
                               check=True, capture_output=True)
            try:
                git("init", "-q")
                git("config", "user.email", "t@example.invalid")
                git("config", "user.name", "Test")
                (root / "a.txt").write_text("uno\n", encoding="utf-8")
                git("add", "a.txt")
                git("commit", "-qm", "init")
            except (OSError, subprocess.CalledProcessError):
                self.skipTest("git non disponibile")
            (root / "a.txt").write_text("due\n", encoding="utf-8")
            (root / "nuovo.txt").write_text("nuovo\n", encoding="utf-8")
            status = agent.git_status(str(root))
            self.assertTrue(status["is_repository"])
            self.assertEqual(status["changed_total"], 2)
            self.assertEqual(status["counts"]["untracked"], 1)
            self.assertNotIn("stdout", status)
            self.assertTrue(status["summary"])
            snap = agent.project_snapshot(str(root))
            self.assertEqual(snap["git_status"]["changed_total"], 2)
            self.assertEqual(snap["git"]["changed_total"], 2)
            with tempfile.TemporaryDirectory() as other:
                status = make_agent(Path(other)).git_status(other)
            self.assertFalse(status["is_repository"])
            self.assertEqual(status["entries"], [])
            self.assertIsNone(status["changed_total"])


class AppCatalogTest(unittest.TestCase):
    def test_dedup_variants_and_name_before_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(Path(tmp))
            agent.desktop_files = lambda: [  # type: ignore[method-assign]
                {"name": "Editor.lnk", "path": r"C:\A\Editor.lnk"},
                {"name": "Editor.lnk", "path": r"D:\B\Editor.lnk"},
                {"name": "Editor.lnk", "path": r"c:\a\EDITOR.lnk"},
                {"name": "Altra.lnk", "path": r"C:\Editor\Altra.lnk"},
            ]
            catalog = agent.app_catalog(refresh=True)
            self.assertEqual(catalog["total"], 3)
            self.assertEqual(catalog["shown"], 3)
            self.assertEqual(catalog["duplicates_removed"], 1)
            editors = [a for a in catalog["apps"]
                       if a["name"] == "Editor"]
            self.assertEqual(len(editors), 2)  # varianti reali
            self.assertNotEqual(editors[0]["label"], editors[1]["label"])
            found = agent.app_catalog(query="editor")
            self.assertEqual(found["total"], 3)
            self.assertEqual(found["shown"], 3)
            # Nome prima del percorso: Altra (solo path) è ultima.
            self.assertEqual(found["apps"][-1]["name"], "Altra")
            self.assertEqual(found["apps"][-1]["match_kind"], "path")
            self.assertEqual(found["apps"][0]["match_kind"], "name_exact")

    def test_registry_entry_merges_into_launchable(self) -> None:
        apps = [
            {"name": "Editor", "path": r"C:\A\Editor.lnk",
             "source": "desktop", "sources": ["desktop"]},
            {"name": "Editor", "path": r"C:\A\editor.exe",
             "source": "uninstall", "sources": ["uninstall"],
             "version": "2.0"},
            {"name": "SoloRegistro", "path": "",
             "source": "uninstall", "sources": ["uninstall"]},
        ]
        merged, removed = LocalAgent._merge_app_entries(apps)
        self.assertEqual(removed, 1)
        self.assertEqual(len(merged), 2)
        editor = merged[0]
        self.assertIn("uninstall", editor["sources"])
        self.assertEqual(editor["version"], "2.0")
        self.assertTrue(editor["launchable"])
        self.assertFalse(merged[1]["launchable"])

    def test_canonical_path_args_and_icon(self) -> None:
        self.assertEqual(
            LocalAgent._canonical_app_path(
                r'"C:\Program Files\App\app.exe" /silent'),
            r"c:\program files\app\app.exe")
        self.assertEqual(
            LocalAgent._clean_app_path(r"C:\App\app.exe,0"),
            r"C:\App\app.exe")


class SemanticDedupFreshnessTest(unittest.TestCase):
    def test_clock_triplicated_deduped_variant_kept(self) -> None:
        clock = {"name": "18:16", "role": "Button", "x": 1800, "y": 1040,
                 "width": 80, "height": 40, "native_handle": 7}
        elements = [dict(clock), dict(clock), dict(clock),
                    dict(clock, x=100, native_handle=8)]
        deduped, removed = LocalAgent._dedup_semantic_elements(elements)
        self.assertEqual(len(deduped), 2)
        self.assertEqual(removed, 2)
        self.assertEqual(deduped[0]["duplicate_count"], 2)

    def test_ui_tree_windows_fresh_on_cache_hit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(Path(tmp))
            first = agent.ui_tree()
            self.assertFalse(first["stale"])
            self.assertTrue(first["windows_fresh"])
            self.assertIn("scan_age_ms", first)
            self.assertEqual(first["element_count"],
                             len(first["elements"]))
            self.assertGreaterEqual(first["raw_count"],
                                    first["element_count"])
            second = agent.ui_tree()  # cache hit, finestre rilette
            self.assertTrue(second["windows_fresh"])
            self.assertGreaterEqual(second["windows_scanned_at"],
                                    first["windows_scanned_at"])


class CaptureMetricsCoordinateTest(unittest.TestCase):
    def test_frame_metrics_fps_latency_fallback_label(self) -> None:
        metrics = cap.FrameMetrics(window_seconds=5.0)
        first = metrics.record(10.0, 1000, cap.ENGINE_GDI, True,
                               "dxgi: boom", now=100.0)
        self.assertIsNone(first["fps"])  # un frame: niente fps inventato
        metrics.record(20.0, 2000, cap.ENGINE_GDI, True,
                       "dxgi: boom", now=100.5)
        snap = metrics.record(30.0, 3000, cap.ENGINE_GDI, True,
                              "dxgi: boom", now=101.0)
        self.assertEqual(snap["fps"], 2.0)
        self.assertEqual(snap["latency_ms"], 30.0)
        self.assertEqual(snap["latency_avg_ms"], 20.0)
        self.assertEqual(snap["engine_label"],
                         "GDI CaptureBlt (fallback)")
        self.assertEqual(snap["fallback_label"],
                         "GDI CaptureBlt (fallback)")
        self.assertEqual(cap.engine_label(cap.ENGINE_DXGI),
                         "DXGI Desktop Duplication")

    @unittest.skipUnless(HAS_PIL, "Pillow assente")
    def test_process_frame_coordinate_space_and_fallback(self) -> None:
        raw = cap.RawFrame(
            bgra=bytes([0, 0, 255, 255] * 100 * 50),
            width=100, height=50, left=1920, top=0,
            engine=cap.ENGINE_GDI,
            extra={"fallback_errors": ["dxgi: boom"],
                   "fallback_used": True})
        request = cap.CaptureRequest(
            monitor="2", region=cap.Region(1940, 10, 40, 20))
        result = cap.process_raw_frame(raw, request)
        info = result.info
        self.assertTrue(info["fallback_used"])
        self.assertEqual(info["engine_label"], "GDI CaptureBlt (fallback)")
        self.assertEqual(info["view_bounds"],
                         {"left": 1940, "top": 10, "width": 40,
                          "height": 20})
        self.assertEqual(info["monitor_bounds"]["left"], 1920)
        self.assertEqual(info["monitor_bounds"]["width"], 100)
        self.assertEqual(info["coordinate_space"]["view_origin"],
                         [1940, 10])

    def test_agent_crop_coordinates_and_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent = make_agent(Path(tmp))
            agent._full_screens["1"] = {"left": 1920, "top": 0,
                                        "width": 1920, "height": 1080}
            # v77-A default mosaico: qui il crop e' esplicito su
            # Monitor 1 (coordinate crop del singolo schermo).
            region = agent.set_capture_region(
                {"monitor": "1", "x_percent": 50, "y_percent": 50,
                 "fraction": 0.4})
            self.assertTrue(region["crop_applied"])
            self.assertEqual(region["monitor_bounds"]["width"], 1920)
            view = region["view_bounds"]
            # Clic semantico al centro vista -> assoluto coerente.
            absolute = agent._absolute_point(
                view["width"] // 2, view["height"] // 2, "1")
            self.assertEqual(absolute, (1920 + 960, 540))
            # Secondo crop: base monitor intero, non crop-di-crop.
            again = agent.set_capture_region(
                {"monitor": "1", "x_percent": 50, "y_percent": 50,
                 "fraction": 0.4})
            self.assertEqual(again["region"], region["region"])
            cleared = agent.set_capture_region(
                {"monitor": "1", "clear": True})
            self.assertFalse(cleared["crop_applied"])
            self.assertEqual(cleared["view_bounds"]["width"], 1920)
            data, info = agent.capture_frame("1")
            self.assertTrue(data.startswith(b"\xff\xd8"))
            self.assertIn("metrics", info)
            self.assertIn("latency_ms", info)
            self.assertIn("engine_label", info)
            self.assertIn("fallback_used", info)
            caps = agent.capture_capabilities()
            self.assertIn("metrics", caps)
            self.assertIn("fps", caps)


@unittest.skipUnless(HAS_PIL, "Pillow assente")
class MediaAudioExportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        image = Image.new("RGB", (640, 480), (10, 20, 30))
        import io
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=90)
        cls.jpeg = buffer.getvalue()

    def test_audio_scale_and_device_schema(self) -> None:
        level = media.audio_level()
        for key in ("scale", "peak_scale", "device_name", "device_id",
                    "device", "peak_dbfs", "level_percent",
                    "volume_percent", "channel_peaks"):
            self.assertIn(key, level)
        self.assertEqual(level["scale"]["peak_max"], 1.0)
        caps = media.media_capabilities()
        self.assertEqual(caps["audio_scale"]["peak_min"], 0.0)
        self.assertIn("device_name", media._AUDIO_CSHARP)
        self.assertIn("FriendlyName", media._AUDIO_CSHARP)
        self.assertIn("PKEY_Device_FriendlyName".split("_")[0],
                      media._AUDIO_CSHARP)

    def test_zoom_center_applied_and_crop_coordinates(self) -> None:
        result = media.zoom_jpeg(self.jpeg, center=(0.0, 0.0), factor=2.0)
        self.assertEqual(result.info["center_requested"], [0.0, 0.0])
        applied = result.info["center_applied"]
        self.assertGreater(applied[0], 0.0)  # clampato dentro il frame
        self.assertEqual(result.info["crop_box"], [0, 0, 320, 240])
        self.assertEqual(result.info["crop_box_normalized"],
                         [0.0, 0.0, 0.5, 0.5])
        self.assertIn("coordinate_space", result.info)

    def test_export_preview_absolute_stable_anti_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = make_agent(root, enable_write=True)
            payload = {"action": "media_action",
                       "media_action": "social_export",
                       "preset": "instagram_story", "fit": "contain",
                       "preview": True}
            preview = agent.media_action(payload)
            self.assertTrue(preview["preview"])
            self.assertFalse(preview["written"])
            declared = Path(preview["destination_path"])
            self.assertTrue(declared.is_absolute())
            self.assertFalse(declared.exists())
            self.assertTrue(preview["preview_id"])
            confirmed = agent.media_action({
                "action": "media_action",
                "media_action": "social_export",
                "preset": "instagram_story", "fit": "contain",
                "preview_id": preview["preview_id"]})
            self.assertEqual(Path(confirmed["saved_path"]), declared)
            self.assertTrue(declared.is_file())
            self.assertFalse(confirmed["overwritten"])
            # Stesso percorso richiesto di nuovo: rinomina, mai overwrite,
            # anche con overwrite=True esplicito.
            original = declared.read_bytes()
            again = agent.media_action({
                "action": "media_action",
                "media_action": "social_export",
                "preset": "instagram_story", "fit": "contain",
                "save_path": str(declared), "overwrite": True})
            self.assertNotEqual(Path(again["saved_path"]), declared)
            self.assertEqual(declared.read_bytes(), original)
            self.assertFalse(again["overwritten"])
            self.assertTrue(again["overwrite_ignored"])
            # Preview relativa: risolta assoluta con base dichiarata.
            relative = agent.media_action({
                "action": "media_action",
                "media_action": "social_export",
                "preset": "x_card", "preview": True,
                "save_path": "exports/card.jpg"})
            self.assertTrue(
                Path(relative["destination_path"]).is_absolute())
            self.assertEqual(relative["destination_base"], str(root))

    def test_media_preview_destination_absolute_module(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            preview = media.social_export_preview(
                self.jpeg, "relative-exports", preset="x_card",
                filename="card.jpg")
            self.assertTrue(
                Path(preview.info["destination_path"]).is_absolute())
            self.assertTrue(preview.info["destination_is_absolute"])
            self.assertFalse(preview.info["written"])


class RestrictionsKeptTest(unittest.TestCase):
    def test_system32_and_registry_still_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = make_agent(root, enable_write=True,
                               enable_scripts=True)
            with self.assertRaises(AgentError):
                agent.resolve_allowed_path(
                    r"C:\Windows\System32\evil.txt", write=True)
            script = root / "modifica.py"
            script.write_text("import winreg\nwinreg.SetValueEx(1)\n", encoding="utf-8")
            with self.assertRaises(AgentError) as ctx:
                agent.run_script(str(script), [])
            self.assertEqual(ctx.exception.status, 403)
            # Lettura System32 (simulata) consentita dalla policy.
            ws = Workspace([root], enable_write=True)
            self.assertTrue(ws.limits()["path_policy"]["whole_pc"])
            self.assertTrue(
                ws.limits()["path_policy"]["registry_write_blocked"])

    def test_backup_never_overwrites_same_second(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = make_agent(root, enable_write=True)
            target = root / "a.txt"
            created = agent.write_text(str(target), "uno")
            first = agent.write_text(str(target), "due",
                                     expected_sha256=created["sha256"])
            second = agent.write_text(str(target), "tre",
                                      expected_sha256=first["sha256"])
            self.assertNotEqual(first["backup"], second["backup"])
            self.assertEqual(Path(first["backup"]).read_text(encoding="utf-8"), "uno")
            self.assertEqual(Path(second["backup"]).read_text(encoding="utf-8"), "due")


if __name__ == "__main__":
    unittest.main()
