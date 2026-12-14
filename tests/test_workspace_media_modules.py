#!/usr/bin/env python3
"""Test Linux per muse_workspace.py e muse_media.py.

Esecuzione:  python3 -m unittest tests.test_workspace_media_modules -v
oppure:      python3 tests/test_workspace_media_modules.py
Nessuna rete, nessuna scrittura fuori da cartelle temporanee.
Le parti Windows (GDI+, WASAPI) sono verificate solo per onestà del
contratto: su Linux devono dichiararsi non disponibili, mai fingere.
"""
from __future__ import annotations

import io
import os
import platform
import re
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import muse_media as media
import muse_workspace as workspace_module
from muse_workspace import JobManager, Workspace, WorkspaceError, compact_output

try:
    from PIL import Image
    HAS_PIL = True
except ImportError:
    HAS_PIL = False


def make_jpeg(width: int = 640, height: int = 480) -> bytes:
    image = Image.new("RGB", (width, height))
    pixels = image.load()
    for x in range(width):
        for y in range(height):
            pixels[x, y] = (x * 255 // max(width - 1, 1),
                            y * 255 // max(height - 1, 1), 128)
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=90)
    return buffer.getvalue()


class WorkspaceSearchSnapshotTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "progetto"
        (self.root / "src").mkdir(parents=True)
        (self.root / "node_modules" / "lib").mkdir(parents=True)
        (self.root / "src" / "main.py").write_text(
            "def start_bat():\n    return 'pronto'\n# TODO rifinire\n",
            encoding="utf-8")
        (self.root / "src" / "util.py").write_text(
            "TODO = 'costante'\n", encoding="utf-8")
        (self.root / "node_modules" / "lib" / "x.js").write_text(
            "TODO dipendenza\n", encoding="utf-8")
        (self.root / "binario.bin").write_bytes(b"\x00TODO\x00")
        (self.root / "README.md").write_text("# Progetto\n", encoding="utf-8")
        self.ws = Workspace([self.root], enable_write=True, enable_jobs=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_search_prunes_ignored_dirs_and_binary(self) -> None:
        result = self.ws.search("TODO")
        paths = {match["path"] for match in result["matches"]}
        self.assertEqual(paths, {"src/main.py", "src/util.py"})
        self.assertGreaterEqual(result["skipped_dirs"], 1)
        self.assertFalse(result["truncated"])
        self.assertIn("elapsed_ms", result)

    def test_search_include_glob_and_filename_kind(self) -> None:
        result = self.ws.search("main", include=["*.py"])
        kinds = {(m["path"], m["kind"]) for m in result["matches"]}
        self.assertIn(("src/main.py", "filename"), kinds)

    def test_search_regex_and_result_limit_declared(self) -> None:
        # Esattamente al cap e nessun altro match: NON troncato,
        # totale vero dichiarato (schema coerente v25-fix).
        result = self.ws.search(r"def \w+", regex=True, max_results=1)
        self.assertEqual(len(result["matches"]), 1)
        self.assertFalse(result["truncated"])
        self.assertEqual(result["total_matches"], 1)
        self.assertEqual(result["shown_matches"], 1)
        self.assertEqual(result["cap"], 1)
        # Con match oltre il cap: troncato, totale sconosciuto (None).
        over = self.ws.search("TODO", max_results=1)
        self.assertEqual(len(over["matches"]), 1)
        self.assertTrue(over["truncated"])
        self.assertIsNone(over["total_matches"])
        self.assertIn("limite", over["truncated_reason"])

    def test_search_invalid_regex_is_typed_error(self) -> None:
        with self.assertRaises(WorkspaceError) as ctx:
            self.ws.search("([", regex=True)
        self.assertEqual(ctx.exception.code, "query_invalid")

    def test_snapshot_compact_with_git_declared(self) -> None:
        snap = self.ws.snapshot(".")
        self.assertIn("src/", snap["tree"])
        self.assertNotIn("node_modules/", snap["tree"])
        self.assertIn("README.md", snap["key_files"])
        self.assertEqual(snap["extensions"][".py"], 2)
        self.assertFalse(snap["git"]["is_repository"])
        self.assertTrue(snap["recent_files"])

    def test_snapshot_hashes_opt_in(self) -> None:
        snap = self.ws.snapshot(".", include_hashes=True, include_git=False)
        self.assertEqual(len(snap["hashes"]["src/main.py"]), 64)

    def test_resolve_whole_pc_outside_root_allowed(self) -> None:
        # v25: nessuna cartella predefinita, PC intero anche fuori root.
        outside = Path(self.tmp.name) / "fuori.txt"
        outside.write_text("fuori root\n", encoding="utf-8")
        self.assertEqual(self.ws.resolve("../fuori.txt"),
                         outside.resolve())
        result = self.ws.read_many([str(outside)])
        self.assertIn("fuori root", result["files"][0]["text"])
        snap = self.ws.snapshot(str(Path(self.tmp.name)))
        self.assertIn("fuori.txt", snap["tree"])
        found = self.ws.search("fuori root", str(Path(self.tmp.name)))
        self.assertGreaterEqual(found["total_matches"], 1)
        with self.assertRaises(WorkspaceError):
            self.ws.resolve("")

    def test_read_many_hash_and_per_file_error(self) -> None:
        result = self.ws.read_many(["src/main.py", "manca.py"])
        self.assertIn("def start_bat", result["files"][0]["text"])
        self.assertEqual(len(result["files"][0]["sha256"]), 64)
        self.assertIn("error", result["files"][1])


class WorkspaceV25Test(unittest.TestCase):
    """Regressioni v25: limiti dichiarati, prune, git diff, schema errori."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "progetto"
        (self.root / "src").mkdir(parents=True)
        (self.root / "src" / "main.py").write_text(
            "TODO v25\n", encoding="utf-8")
        for junk in ("node_modules", ".cache", ".nascosta", "x.egg-info"):
            folder = self.root / junk
            folder.mkdir()
            (folder / "junk.txt").write_text("TODO junk\n",
                                             encoding="utf-8")
        self.ws = Workspace([self.root], enable_write=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_prune_aggressive_and_declared(self) -> None:
        result = self.ws.search("TODO")
        self.assertEqual({m["path"] for m in result["matches"]},
                         {"src/main.py"})
        self.assertTrue(result["complete"])
        self.assertIn(".cache", result["skipped_dir_names"])
        self.assertIn(".nascosta", result["skipped_dir_names"])
        self.assertEqual(result["limits"]["max_files"], 20_000)
        self.assertEqual(result["omitted_detail"]["files_unscanned"], 0)

    def test_snapshot_limits_and_omitted_declared(self) -> None:
        snap = self.ws.snapshot(".", max_entries=1, max_files=2)
        self.assertTrue(snap["truncated"])
        self.assertFalse(snap["complete"])
        self.assertGreater(snap["tree_omitted"], 0)
        self.assertEqual(snap["limits"]["max_files"], 2)
        self.assertEqual(snap["paths_relative_to"], str(self.root.resolve()))

    def test_error_schema_uniform(self) -> None:
        try:
            self.ws.search("([", regex=True)
            self.fail("attesa WorkspaceError")
        except WorkspaceError as exc:
            payload = exc.to_dict()
        self.assertFalse(payload["ok"])
        self.assertIsInstance(payload["error"], str)
        self.assertEqual(payload["error_detail"]["code"], "query_invalid")
        self.assertEqual(payload["error_detail"]["message"],
                         payload["error"])
        result = self.ws.read_many(["manca.py"])
        self.assertFalse(result["files"][0]["ok"])
        self.assertEqual(result["files"][0]["error_detail"]["code"],
                         "path_missing")
        self.assertEqual(result["omitted_files"], 0)

    def test_system32_write_blocked_read_allowed(self) -> None:
        # Percorso Windows grezzo: bloccato anche fuori da Windows.
        with self.assertRaises(WorkspaceError) as ctx:
            self.ws.apply_patch([{
                "path": r"C:\Windows\System32\evil.txt",
                "content": "x"}])
        self.assertEqual(ctx.exception.code, "system_path_write_blocked")
        for blocked in (r"C:\Windows\SysWOW64\x.dll",
                        r"C:\Windows\WinSxS\x", r"D:\Recovery\x"):
            with self.assertRaises(WorkspaceError):
                self.ws.apply_patch([{"path": blocked, "content": "x"}])
        # Lettura in System32 simulata via SystemRoot: consentita.
        system32 = self.root / "Windows" / "System32"
        system32.mkdir(parents=True)
        (system32 / "hosts").write_text("127.0.0.1 localhost\n",
                                        encoding="utf-8")
        old = os.environ.get("SystemRoot")
        os.environ["SystemRoot"] = str(self.root / "Windows")
        try:
            result = self.ws.read_many([str(system32 / "hosts")])
            self.assertIn("localhost", result["files"][0]["text"])
            with self.assertRaises(WorkspaceError):
                self.ws.apply_patch([{
                    "path": str(system32 / "evil.txt"), "content": "x"}])
            self.assertFalse((system32 / "evil.txt").exists())
        finally:
            if old is None:
                os.environ.pop("SystemRoot", None)
            else:
                os.environ["SystemRoot"] = old

    def test_registry_script_blocked_read_allowed(self) -> None:
        ws = Workspace([self.root], enable_write=True, enable_jobs=True)
        for argv in (["reg", "add", r"HKLM\Software\X"],
                     ["regedit", "/s", "x.reg"],
                     ["powershell", "-Command",
                      "Set-ItemProperty -Path HKLM:\\Software\\X "
                      "-Name Y -Value 1"]):
            with self.assertRaises(WorkspaceError) as ctx:
                ws.start_job(argv, cwd=".")
            self.assertEqual(ctx.exception.code, "registry_write_blocked")
        script = self.root / "modifica.ps1"
        script.write_text("reg delete HKCU\\Software\\X /f\n",
                          encoding="utf-8")
        with self.assertRaises(WorkspaceError) as ctx:
            ws.start_job(["powershell", "-File", str(script)], cwd=".")
        self.assertEqual(ctx.exception.code, "registry_write_blocked")
        # Lettura registro non bloccata dalla policy (fallirà semmai
        # per eseguibile assente su Linux, non per registry_write_blocked).
        try:
            ws.start_job(["reg", "query", r"HKLM\Software"], cwd=".")
        except WorkspaceError as exc:
            self.assertNotEqual(exc.code, "registry_write_blocked")

    def test_no_default_folder_all_drives(self) -> None:
        ws = Workspace()
        self.assertTrue(ws.roots)
        self.assertIsNone(ws.limits()["path_policy"]["default_folder"])
        self.assertTrue(ws.limits()["path_policy"]["whole_pc"])

    def test_git_diff_outside_repo_no_usage_dump(self) -> None:
        result = self.ws.git_diff(".")
        self.assertFalse(result["is_repository"])
        self.assertEqual(result["diff"], "")
        self.assertNotIn("usage:", str(result).lower())

    def test_git_diff_in_repo_stat_and_untracked(self) -> None:
        import subprocess
        def git(*args: str) -> None:
            subprocess.run(["git", "-C", str(self.root), *args],
                           check=True, capture_output=True)
        try:
            git("init", "-q")
            git("config", "user.email", "test@example.invalid")
            git("config", "user.name", "Test")
            git("add", "src/main.py")
            git("commit", "-qm", "init")
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("git non disponibile")
        (self.root / "src" / "main.py").write_text(
            "TODO cambiato\n", encoding="utf-8")
        (self.root / "nuovo.txt").write_text("nuovo\n", encoding="utf-8")
        result = self.ws.git_diff(".")
        self.assertTrue(result["is_repository"])
        self.assertIn("main.py", result["diff"])
        self.assertNotIn("usage:", result["stderr"].lower())
        self.assertGreaterEqual(result["untracked_total"], 1)
        full = self.ws.git_diff(".", full=True)
        self.assertIn("TODO cambiato", full["diff"])


class WorkspacePatchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "a.txt").write_text("uno\ndue\n", encoding="utf-8")
        (self.root / "b.txt").write_text("alfa\n", encoding="utf-8")
        self.ws = Workspace([self.root], enable_write=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_patch_multi_file_atomic_success(self) -> None:
        import hashlib as _h
        result = self.ws.apply_patch([
            {"path": "a.txt", "old": "due", "new": "DUE",
             "expected_sha256": _h.sha256(b"uno\ndue\n").hexdigest()},
            {"path": "nuovo/c.txt", "content": "creato\n",
             "create_only": True},
        ], include_diff=True)
        self.assertEqual((self.root / "a.txt").read_text(encoding="utf-8"), "uno\nDUE\n")
        self.assertEqual((self.root / "nuovo" / "c.txt").read_text(encoding="utf-8"),
                         "creato\n")
        self.assertIn("DUE", result["changed"][0]["diff"])
        self.assertTrue(result["changed"][1]["created"])

    def test_patch_validation_failure_writes_nothing(self) -> None:
        with self.assertRaises(WorkspaceError):
            self.ws.apply_patch([
                {"path": "a.txt", "old": "uno", "new": "UNO"},
                {"path": "b.txt", "old": "assente", "new": "x"},
            ])
        self.assertEqual((self.root / "a.txt").read_text(encoding="utf-8"), "uno\ndue\n")

    def test_patch_expected_hash_conflict(self) -> None:
        with self.assertRaises(WorkspaceError) as ctx:
            self.ws.apply_patch([{
                "path": "a.txt", "content": "sovrascritto",
                "expected_sha256": "0" * 64}])
        self.assertEqual(ctx.exception.code, "patch_conflict")
        self.assertEqual(ctx.exception.status, 409)

    def test_patch_dry_run_and_write_gate(self) -> None:
        result = self.ws.apply_patch(
            [{"path": "a.txt", "old": "uno", "new": "UNO"}], dry_run=True)
        self.assertTrue(result["dry_run"])
        self.assertEqual((self.root / "a.txt").read_text(encoding="utf-8"), "uno\ndue\n")
        readonly = Workspace([self.root], enable_write=False)
        with self.assertRaises(WorkspaceError) as ctx:
            readonly.apply_patch(
                [{"path": "a.txt", "old": "uno", "new": "UNO"}])
        self.assertEqual(ctx.exception.code, "write_disabled")

    def test_prune_backups_dry_then_real(self) -> None:
        old = time.time() - 90 * 86_400
        for index in range(4):
            backup = self.root / f"a.txt.muse-control-backup-2026010{index}"
            backup.write_text("vecchio", encoding="utf-8")
            os.utime(backup, (old + index, old + index))
        dry = self.ws.prune_backups(".", keep_newest=1)
        self.assertEqual(len(dry["candidates"]), 3)
        self.assertEqual(dry["deleted"], 0)
        self.assertTrue((self.root / "a.txt.muse-control-backup-20260100").exists())
        real = self.ws.prune_backups(".", keep_newest=1, dry_run=False)
        self.assertEqual(real["deleted"], 3)
        self.assertTrue((self.root / "a.txt.muse-control-backup-20260103").exists())


class JobTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ws = Workspace([self.root], enable_jobs=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_job_incremental_offsets(self) -> None:
        started = self.ws.start_job(
            [sys.executable, "-c",
             "print('prima', flush=True); print('seconda', flush=True)"],
            cwd=".")
        final = self.ws.wait_job(started["job_id"], timeout=20)
        self.assertEqual(final["returncode"], 0)
        self.assertIn("prima", final["stdout"])
        again = self.ws.job_status(
            started["job_id"],
            stdout_offset=final["stdout_next_offset"])
        self.assertEqual(again["stdout"], "")
        self.assertEqual(again["dropped_chars"], 0)

    def test_job_stderr_separate_and_exit_code(self) -> None:
        started = self.ws.start_job(
            [sys.executable, "-c",
             "import sys; sys.stderr.write('guasto\\n'); sys.exit(3)"],
            cwd=".")
        final = self.ws.wait_job(started["job_id"], timeout=20)
        self.assertEqual(final["returncode"], 3)
        self.assertIn("guasto", final["stderr"])

    def test_job_timeout_kills_process(self) -> None:
        started = self.ws.start_job(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            cwd=".", timeout=1)
        final = self.ws.wait_job(started["job_id"], timeout=20)
        self.assertTrue(final["timed_out"])
        self.assertFalse(final["running"])

    def test_job_cancel(self) -> None:
        started = self.ws.start_job(
            [sys.executable, "-c", "import time; time.sleep(30)"], cwd=".")
        cancelled = self.ws.cancel_job(started["job_id"])
        self.assertTrue(cancelled["cancelled"])
        final = self.ws.wait_job(started["job_id"], timeout=20)
        self.assertFalse(final["running"])
        self.assertTrue(final["cancelled"])

    def test_job_rejects_shell_string_and_allowlist(self) -> None:
        with self.assertRaises(WorkspaceError):
            self.ws.start_job("echo ciao", cwd=".")  # type: ignore[arg-type]
        manager = JobManager(allowed_executables={"python"})
        with self.assertRaises(WorkspaceError) as ctx:
            manager.start(["curl", "https://example.invalid"], self.root)
        self.assertEqual(ctx.exception.code, "job_executable_denied")

    def test_job_prune_keeps_running(self) -> None:
        started = self.ws.start_job(
            [sys.executable, "-c", "import time; time.sleep(30)"], cwd=".")
        try:
            pruned = self.ws.prune_jobs(ttl_seconds=0)
            self.assertEqual(pruned["pruned_jobs"], 0)
            self.assertEqual(len(self.ws.list_jobs()["jobs"]), 1)
        finally:
            self.ws.cancel_job(started["job_id"])
            self.ws.wait_job(started["job_id"], timeout=20)

    def test_compact_output_keeps_errors_and_declares_omission(self) -> None:
        text = "x" * 5_000 + "\nERROR: disco pieno\n" + "y" * 5_000
        result = compact_output(text, max_chars=1_000)
        self.assertTrue(result["truncated"])
        self.assertIn("ERROR: disco pieno", result["text"])
        self.assertGreater(result["omitted_chars"], 0)
        self.assertLessEqual(len(result["text"]), 1_100)


@unittest.skipUnless(HAS_PIL, "Pillow assente: fixture JPEG non generabile")
class MediaTransformTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.jpeg = make_jpeg(640, 480)

    def test_inspect_pure_parser(self) -> None:
        info = media.inspect_image(self.jpeg, "foto.jpg")
        self.assertEqual((info["width"], info["height"]), (640, 480))
        self.assertEqual(info["format"], "jpeg")
        self.assertEqual(len(info["sha256"]), 64)
        self.assertFalse(info["has_exif"])

    def test_inspect_rejects_garbage(self) -> None:
        with self.assertRaises(media.MediaError):
            media.inspect_image(b"non una immagine")

    def test_crop_normalized_exact_dimensions(self) -> None:
        result = media.crop_jpeg(self.jpeg, (0.25, 0.25, 0.75, 0.75))
        self.assertEqual((result.info["width"], result.info["height"]),
                         (320, 240))
        self.assertTrue(result.info["exact_dimensions"])
        self.assertIn(result.info["backend"], media.media_capabilities()
                      ["backends"])
        check = media.inspect_image(result.data)
        self.assertEqual((check["width"], check["height"]), (320, 240))

    def test_crop_pixels_and_clamping(self) -> None:
        result = media.crop_jpeg(self.jpeg, (-50, -50, 200, 150),
                                 box_mode="pixels")
        self.assertEqual(result.info["crop_box"], [0, 0, 200, 150])

    def test_zoom_keeps_output_size(self) -> None:
        result = media.zoom_jpeg(self.jpeg, center=(0.5, 0.5), factor=2.0)
        self.assertEqual((result.info["width"], result.info["height"]),
                         (640, 480))
        self.assertEqual(result.info["zoom_factor"], 2.0)

    def test_social_cover_and_contain_exact_preset(self) -> None:
        cover = media.social_export(self.jpeg, "instagram_portrait")
        self.assertEqual((cover.info["width"], cover.info["height"]),
                         (1080, 1350))
        self.assertTrue(cover.info["upscaled"])  # dichiarato, non nascosto
        contain = media.social_export(self.jpeg, "instagram_story",
                                      fit="contain", background="#102030")
        self.assertEqual((contain.info["width"], contain.info["height"]),
                         (1080, 1920))

    def test_thumbnail_and_png_output(self) -> None:
        thumb = media.thumbnail(self.jpeg, max_dimension=160)
        self.assertEqual((thumb.info["width"], thumb.info["height"]),
                         (160, 120))
        png = media.crop_jpeg(self.jpeg, (0, 0, 0.5, 0.5),
                              output_format="png")
        self.assertEqual(png.info["format"], "png")
        self.assertTrue(png.data.startswith(b"\x89PNG"))

    def test_media_action_dispatcher(self) -> None:
        zoom = media.media_action({"action": "zoom", "factor": 3},
                                  self.jpeg)
        self.assertEqual(zoom.info["action"], "zoom")
        info = media.media_action({"action": "export_info"}, self.jpeg)
        self.assertIn("social_presets", info.info)
        with self.assertRaises(media.MediaError):
            media.media_action({"action": "sconosciuta"}, self.jpeg)
        with self.assertRaises(media.MediaError):
            media.media_action({"action": "crop"}, self.jpeg)

    def test_export_info_warnings_and_presets(self) -> None:
        info = media.export_info(self.jpeg)
        self.assertTrue(info["social_presets"]["instagram_square"]
                        ["needs_upscale"])
        self.assertTrue(any("720" in warning
                            for warning in info["warnings"]))

    def test_invalid_inputs_typed_errors(self) -> None:
        with self.assertRaises(media.MediaError):
            media.social_export(self.jpeg, "preset_inventato")
        with self.assertRaises(media.MediaError):
            media.zoom_jpeg(self.jpeg, factor=50)
        with self.assertRaises(media.MediaError):
            media.normalize_box((0, 0, 1), 100, 100)


class MediaHonestyTest(unittest.TestCase):
    def test_capabilities_structure(self) -> None:
        caps = media.media_capabilities()
        self.assertTrue(caps["inspect_without_dependencies"])
        self.assertEqual(caps["audio_meter_supported"],
                         platform.system() == "Windows")
        self.assertIn("instagram_portrait", caps["social_presets"])

    @unittest.skipIf(platform.system() == "Windows",
                     "su Windows il meter WASAPI è reale")
    def test_audio_level_honest_off_windows(self) -> None:
        level = media.audio_level()
        self.assertFalse(level["supported"])
        self.assertFalse(level["available"])
        self.assertIsNone(level["peak"])  # mai un valore inventato
        self.assertIn("Windows", level["reason"])
        self.assertIn("non disponibile", level["reason"])
        self.assertEqual(level["error_code"],
                         "audio_unsupported_platform")

    def test_audio_payload_parser(self) -> None:
        payload = media._parse_audio_payload(
            'rumore\n{"peak":0.5,"channels":2,"muted":false}\n')
        self.assertEqual(payload["peak"], 0.5)
        self.assertIsNone(media._parse_audio_payload("niente json"))

    def test_add_type_path_never_with_language(self) -> None:
        # Regressione PC: Add-Type -Path x.cs -Language CSharp e' rifiutato
        # da Windows PowerShell (parametri incompatibili).
        source = (ROOT / "src" / "muse_media.py").read_text(encoding="utf-8")
        for line in source.splitlines():
            if line.strip().startswith("#"):
                continue
            if "Add-Type" in line and "-Path" in line:
                self.assertNotIn("-Language", line, line)
        self.assertNotIn("-Language CSharp", media._AUDIO_SCRIPT)
        self.assertIn("Add-Type -Path $env:MUSE_CONTROL_AUDIO_CS_FILE;",
                      media._AUDIO_SCRIPT)
        # L'altro Add-Type (AssemblyName) resta valido e senza -Language.
        self.assertIn("Add-Type -AssemblyName System.Drawing", source)

    def test_audio_script_uses_real_wasapi_interfaces(self) -> None:
        # Controllo statico: GUID e metodo veri di IAudioMeterInformation.
        self.assertIn("C02216F6-8C67-4B5B-9D00-D008E73E0064",
                      media._AUDIO_CSHARP)
        self.assertIn("GetPeakValue", media._AUDIO_CSHARP)
        self.assertIn("GetDefaultAudioEndpoint", media._AUDIO_CSHARP)

    def test_exif_orientation_parser(self) -> None:
        # APP1 sintetico: TIFF little-endian, un tag orientation=6.
        tiff = b"II" + struct.pack("<H", 42) + struct.pack("<I", 8)
        entry = struct.pack("<HHI", 0x0112, 3, 1) + struct.pack("<H", 6) \
            + b"\x00\x00"
        app1 = b"Exif\x00\x00" + tiff + struct.pack("<H", 1) + entry \
            + struct.pack("<I", 0)
        self.assertEqual(media._parse_exif_orientation(app1), 6)
        self.assertIsNone(media._parse_exif_orientation(b"Exif\x00\x00xx"))


@unittest.skipUnless(HAS_PIL, "Pillow assente: fixture JPEG non generabile")
class SocialExportDestinationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.jpeg = make_jpeg(640, 480)

    def test_preview_predeclares_destination_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "export"
            preview = media.social_export_preview(
                self.jpeg, folder, preset="instagram_square",
                filename="post.jpg")
            self.assertEqual(preview.data, b"")  # anteprima, non file
            self.assertTrue(preview.info["dry_run"])
            self.assertFalse(preview.info["written"])
            self.assertFalse(preview.info["would_overwrite"])
            self.assertEqual(
                preview.info["destination_path"],
                str(folder / "post.jpg"))
            self.assertTrue(preview.info["would_create_directory"])
            self.assertFalse(folder.exists())  # dry-run: niente su disco

    def test_export_never_overwrites_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            existing = folder / "post.jpg"
            existing.write_bytes(b"ORIGINALE-DA-NON-TOCCARE")
            preview = media.social_export_preview(
                self.jpeg, folder, preset="instagram_square",
                filename="post.jpg")
            declared = preview.info["destination_path"]
            self.assertNotEqual(declared, str(existing))
            self.assertTrue(preview.info["renamed_due_to_existing"])
            self.assertRegex(Path(declared).name,
                             r"^post-\d{8}-\d{6}-[0-9a-f]{8}\.jpg$")
            saved = media.social_export_to_file(
                self.jpeg, folder, preset="instagram_square",
                filename="post.jpg", planned_destination=declared)
            self.assertTrue(saved.info["written"])
            self.assertEqual(saved.info["destination_path"], declared)
            self.assertEqual(existing.read_bytes(),
                             b"ORIGINALE-DA-NON-TOCCARE")
            self.assertTrue(Path(declared).read_bytes().startswith(
                b"\xff\xd8"))
            # Secondo export stesso nome: altro percorso univoco.
            again = media.social_export_to_file(
                self.jpeg, folder, preset="instagram_square",
                filename="post.jpg")
            self.assertNotEqual(again.info["destination_path"], declared)
            self.assertEqual(existing.read_bytes(),
                             b"ORIGINALE-DA-NON-TOCCARE")

    def test_media_action_dry_run_and_crop_toggle_coherent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            preview = media.media_action(
                {"action": "social_export", "preset": "x_card",
                 "destination_dir": tmp, "filename": "card.jpg",
                 "dry_run": True, "crop_enabled": False}, self.jpeg)
            self.assertTrue(preview.info["dry_run"])
            self.assertFalse(preview.info["written"])
            self.assertFalse(preview.info["crop_enabled"])
            self.assertFalse(preview.info["crop_applied"])
            self.assertEqual(preview.info["fit"], "contain")
            self.assertEqual(preview.info["fit_requested"], "cover")
            self.assertEqual(list(Path(tmp).iterdir()), [])
        cover = media.social_export(self.jpeg, "instagram_square",
                                    crop_enabled=True)
        self.assertTrue(cover.info["crop_enabled"])
        self.assertTrue(cover.info["crop_applied"])
        self.assertIsNotNone(cover.info["crop_box"])
        off = media.media_action(
            {"action": "crop", "box": [0, 0, 0.5, 0.5],
             "crop_enabled": False}, self.jpeg)
        self.assertFalse(off.info["crop_applied"])
        self.assertEqual((off.info["width"], off.info["height"]),
                         (640, 480))
        on = media.crop_jpeg(self.jpeg, (0, 0, 0.5, 0.5))
        self.assertTrue(on.info["crop_enabled"])
        self.assertTrue(on.info["crop_applied"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
