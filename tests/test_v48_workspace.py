#!/usr/bin/env python3
"""Regressioni v48 backend workspace/selftest (batteria v47).

- selftest assente -> report/stato backend leggibile, BAT e Python
  sulla stessa cartella, niente report stale spacciati per correnti;
- Test Python >96 s con cancel ambiguo -> timeout sincrono cappato
  a 90 s dichiarato, cancel con albero verificato e stato terminale
  unico (cancelled XOR timed_out);
- export destinazione cambia -> preview token hash + destinazione
  congelata: occupata/contenuto cambiato = errore, niente rinomina;
- salva senza sha -> warning strutturato requires_confirmation,
  niente scritto finche' non arriva sha o token di conferma legato
  a percorso+sha corrente+contenuto proposto.
"""
import hashlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))
from agent import Config, LocalAgent  # noqa: E402
import muse_agent_project as project_module  # noqa: E402
import muse_media as media  # noqa: E402
import muse_workspace as workspace_module  # noqa: E402
from muse_workspace import JobManager, Workspace  # noqa: E402

try:
    from PIL import Image
    HAS_PIL = True
except ImportError:  # pragma: no cover
    HAS_PIL = False


def make_agent(root: pathlib.Path, tmp: str) -> LocalAgent:
    return LocalAgent(Config(
        roots=[root], runtime_dir=pathlib.Path(tmp) / "runtime",
        token="x" * 32, enable_write=True, enable_scripts=True))


def make_jpeg(width=640, height=480, color=(200, 40, 40)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, "JPEG")
    return buffer.getvalue()


class PythonTestTimeoutCancelTest(unittest.TestCase):
    def test_python_test_timeout_capped_below_96_declared(self):
        self.assertLess(project_module.PYTHON_TEST_TIMEOUT_SECONDS, 96)
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "project"
            (root / "tests").mkdir(parents=True)
            (root / "tests" / "test_ok.py").write_text(
                "import unittest\n"
                "class Ok(unittest.TestCase):\n"
                "    def test_ok(self): self.assertTrue(True)\n",
                encoding="utf-8")
            agent = make_agent(root, tmp)
            self.assertEqual(agent._project_command_timeout, 300.0)
            result = agent.run_project_command("pytest", str(root))
            self.assertTrue(result["success"], result["summary"])
            self.assertLess(result["timeout_seconds"], 96)
            self.assertEqual(result["configured_timeout_seconds"], 300.0)
            self.assertTrue(result["timeout_capped"])
            self.assertEqual(result["terminal_state"], "completed")
            self.assertTrue(result["process_terminated"])
            self.assertFalse(result["timed_out"])
            self.assertFalse(result["cancelled"])
            self.assertEqual(result["progress"]["terminal_state"],
                             "completed")
            self.assertLessEqual(
                result["progress"]["progress_percent"], 100.0)

    def test_start_job_python_timeout_capped_and_terminal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "project"
            (root / "tests").mkdir(parents=True)
            (root / "tests" / "test_ok.py").write_text(
                "import unittest\n"
                "class Ok(unittest.TestCase):\n"
                "    def test_ok(self): self.assertTrue(True)\n",
                encoding="utf-8")
            agent = make_agent(root, tmp)
            started = agent.start_job("python_tests", str(root))
            self.assertLess(started["timeout_seconds"], 96)
            self.assertEqual(started["terminal_state"], "running")
            deadline = time.time() + 30
            status = {}
            while time.time() < deadline:
                status = agent.job_status(started["job_id"])
                if not status["running"]:
                    break
                time.sleep(0.1)
            self.assertFalse(status["running"], status)
            self.assertEqual(status["terminal_state"], "completed")
            self.assertTrue(status["process_terminated"])
            self.assertLess(status["timeout_seconds"], 96)

    def test_cancel_command_verified_terminal_unambiguous(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "project"
            root.mkdir()
            agent = make_agent(root, tmp)
            holder = {}
            thread = threading.Thread(
                target=lambda: holder.update(
                    agent.run_project_command("job_probe", str(root))),
                daemon=True)
            thread.start()
            deadline = time.time() + 10
            while time.time() < deadline:
                if agent.command_progress()["running"]:
                    break
                time.sleep(0.05)
            progress = agent.command_progress()
            self.assertTrue(progress["running"], progress)
            self.assertEqual(progress["terminal_state"], "running")
            cancelled = agent.cancel_command()
            self.assertTrue(cancelled["cancelled"], cancelled)
            self.assertTrue(cancelled["verified"])
            self.assertTrue(cancelled["process_terminated"])
            self.assertFalse(cancelled["running"])
            self.assertEqual(cancelled["terminal_state"], "cancelled")
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())
            self.assertTrue(holder["cancelled"])
            self.assertFalse(holder["timed_out"])
            self.assertEqual(holder["terminal_state"], "cancelled")
            self.assertTrue(holder["process_terminated"])
            self.assertTrue(holder["process_tree_killed"])

    @unittest.skipIf(os.name == "nt", "verifica PID figlio POSIX")
    def test_cancel_kills_whole_process_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            agent = make_agent(root, tmp)
            holder = {}
            command = [sys.executable, "-u", "-c",
                       "import subprocess,sys,time;"
                       "p=subprocess.Popen([sys.executable,'-c',"
                       "'import time;time.sleep(60)']);"
                       "print(p.pid,flush=True);time.sleep(60)"]
            thread = threading.Thread(
                target=lambda: holder.update(agent._run_cancellable(
                    command, cwd=str(root), timeout=60)),
                daemon=True)
            thread.start()
            deadline = time.time() + 10
            while time.time() < deadline and \
                    not agent.command_progress()["running"]:
                time.sleep(0.05)
            time.sleep(1.0)  # figlio avviato e pid stampato
            cancelled = agent.cancel_command()
            self.assertTrue(cancelled["cancelled"], cancelled)
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())
            child_pid = int(holder["stdout"].strip().splitlines()[0])
            with self.assertRaises(ProcessLookupError):
                os.kill(child_pid, 0)

    def test_timeout_terminal_unambiguous(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            agent = make_agent(root, tmp)
            outcome = agent._run_cancellable(
                [sys.executable, "-c", "import time;time.sleep(60)"],
                cwd=str(root), timeout=0.3)
            self.assertTrue(outcome["timed_out"])
            self.assertFalse(outcome["cancelled"])
            self.assertEqual(outcome["terminal_state"], "timed_out")
            self.assertTrue(outcome["process_terminated"])
            self.assertLess(outcome["elapsed_seconds"], 10)

    def test_workspace_job_cancel_verified(self):
        jobs = JobManager()
        started = jobs.start(
            [sys.executable, "-c", "import time;time.sleep(60)"],
            cwd=str(ROOT), timeout=60, label="sleep")
        status = jobs.status(started["job_id"])
        self.assertEqual(status["terminal_state"], "running")
        self.assertIn("progress_percent", status["progress"])
        cancelled = jobs.cancel(started["job_id"])
        self.assertTrue(cancelled["cancelled"], cancelled)
        self.assertTrue(cancelled["verified"])
        self.assertFalse(cancelled["running"])
        self.assertEqual(cancelled["terminal_state"], "cancelled")
        deadline = time.time() + 10
        while time.time() < deadline:
            status = jobs.status(started["job_id"])
            if not status["running"]:
                break
            time.sleep(0.05)
        self.assertEqual(status["terminal_state"], "cancelled")
        self.assertTrue(status["process_terminated"])


class WriteWithoutShaTest(unittest.TestCase):
    def test_write_existing_without_sha_warns_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "project"
            root.mkdir()
            target = root / "a.txt"
            target.write_text("originale\n", encoding="utf-8")
            agent = make_agent(root, tmp)
            result = agent.write_text(str(target), "nuovo\n")
            self.assertFalse(result["success"])
            self.assertFalse(result["written"])
            self.assertTrue(result["requires_confirmation"])
            self.assertEqual(result["warning"]["code"],
                             "missing_expected_sha256")
            self.assertIsNone(result["sha256"])
            self.assertEqual(
                result["current_sha256"],
                hashlib.sha256(b"originale\n").hexdigest())
            self.assertEqual(target.read_text(encoding="utf-8"),
                             "originale\n")
            self.assertEqual(
                list(root.glob("*.muse-control-backup-*")), [])
            # Token legato a questo contenuto: conferma esatta scrive.
            confirmed = agent.write_text(
                str(target), "nuovo\n",
                confirmation_token=result["confirmation_token"])
            self.assertTrue(confirmed["written"])
            self.assertEqual(target.read_text(encoding="utf-8"),
                             "nuovo\n")

    def test_confirmation_token_invalid_after_external_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "project"
            root.mkdir()
            target = root / "a.txt"
            target.write_text("uno\n", encoding="utf-8")
            agent = make_agent(root, tmp)
            warning = agent.write_text(str(target), "due\n")
            target.write_text("cambiato fuori\n", encoding="utf-8")
            result = agent.write_text(
                str(target), "due\n",
                confirmation_token=warning["confirmation_token"])
            self.assertTrue(result["requires_confirmation"])
            self.assertFalse(result["written"])
            self.assertEqual(target.read_text(encoding="utf-8"),
                             "cambiato fuori\n")

    def test_replace_without_sha_warns_with_sha_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "project"
            root.mkdir()
            target = root / "a.txt"
            target.write_text("uno due\n", encoding="utf-8")
            agent = make_agent(root, tmp)
            result = agent.replace_text(str(target), "due", "tre")
            self.assertTrue(result["requires_confirmation"])
            self.assertFalse(result["written"])
            self.assertEqual(result["replacements"], 0)
            self.assertEqual(target.read_text(encoding="utf-8"),
                             "uno due\n")
            sha = agent.read_text(str(target))["sha256"]
            done = agent.replace_text(
                str(target), "due", "tre", expected_sha256=sha)
            self.assertTrue(done["written"])
            self.assertEqual(done["replacements"], 1)
            self.assertEqual(target.read_text(encoding="utf-8"),
                             "uno tre\n")

    def test_new_file_write_without_sha_still_creates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "project"
            root.mkdir()
            agent = make_agent(root, tmp)
            result = agent.write_text(str(root / "nuovo.txt"), "ciao\n")
            self.assertTrue(result["written"])
            self.assertFalse(result["requires_confirmation"])

    def test_workspace_patch_without_sha_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "a.txt").write_text("uno\n", encoding="utf-8")
            ws = Workspace([root], enable_write=True)
            changes = [
                {"path": "a.txt", "old": "uno", "new": "UNO"},
                {"path": "nuovo.txt", "content": "creato\n"},
            ]
            dry = ws.apply_patch(changes, dry_run=True)
            self.assertTrue(dry["requires_confirmation"])
            self.assertFalse(dry["written"])
            self.assertEqual(dry["warnings"][0]["code"],
                             "missing_expected_sha256")
            result = ws.apply_patch(changes)
            self.assertFalse(result["success"])
            self.assertFalse(result["written"])
            self.assertTrue(result["requires_confirmation"])
            self.assertEqual((root / "a.txt").read_text(
                encoding="utf-8"), "uno\n")
            self.assertFalse((root / "nuovo.txt").exists())
            token = result["warnings"][0]["confirmation_token"]
            confirmed = ws.apply_patch([
                {"path": "a.txt", "old": "uno", "new": "UNO",
                 "confirmation_token": token},
                {"path": "nuovo.txt", "content": "creato\n"},
            ])
            self.assertTrue(confirmed["written"])
            self.assertEqual((root / "a.txt").read_text(
                encoding="utf-8"), "UNO\n")
            self.assertTrue((root / "nuovo.txt").exists())
            # Con expected_sha256 diretto: nessuna conferma richiesta.
            sha = hashlib.sha256(b"UNO\n").hexdigest()
            done = ws.apply_patch([{
                "path": "a.txt", "content": "fine\n",
                "expected_sha256": sha}])
            self.assertTrue(done["written"])
            self.assertFalse(done["requires_confirmation"])


@unittest.skipUnless(HAS_PIL, "Pillow assente: fixture JPEG non generabile")
class ExportFreezeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.jpeg = make_jpeg()

    def test_preview_token_freezes_destination_and_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = pathlib.Path(tmp) / "export"
            preview = media.social_export_preview(
                self.jpeg, folder, preset="instagram_square",
                filename="post.jpg")
            self.assertTrue(preview.info["destination_frozen"])
            self.assertRegex(preview.info["preview_token"],
                             r"^[0-9a-f]{64}$")
            self.assertEqual(preview.info["preview_token"],
                             preview.info["preview_token_sha256"])
            saved = media.social_export_to_file(
                self.jpeg, folder, preset="instagram_square",
                filename="post.jpg",
                planned_destination=preview.info["destination_path"],
                preview_token=preview.info["preview_token"],
                expected_output_sha256=preview.info[
                    "expected_output_sha256"])
            self.assertTrue(saved.info["written"])
            self.assertTrue(saved.info["destination_frozen"])
            self.assertTrue(saved.info["preview_token_verified"])
            self.assertEqual(saved.info["destination_path"],
                             preview.info["destination_path"])

    def test_occupied_frozen_destination_no_silent_rename(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = pathlib.Path(tmp)
            preview = media.social_export_preview(
                self.jpeg, folder, preset="instagram_square",
                filename="post.jpg")
            declared = pathlib.Path(preview.info["destination_path"])
            declared.write_bytes(b"OCCUPANTE")
            with self.assertRaises(media.MediaError) as ctx:
                media.social_export_to_file(
                    self.jpeg, folder, preset="instagram_square",
                    filename="post.jpg",
                    planned_destination=str(declared),
                    preview_token=preview.info["preview_token"])
            self.assertEqual(ctx.exception.code, "destination_changed")
            self.assertFalse(ctx.exception.details["written"])
            self.assertTrue(
                ctx.exception.details["requires_new_preview"])
            self.assertEqual(declared.read_bytes(), b"OCCUPANTE")
            # Nessun file rinominato in silenzio nella cartella.
            self.assertEqual([p.name for p in folder.iterdir()],
                             ["post.jpg"])

    def test_preview_token_mismatch_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = pathlib.Path(tmp)
            preview = media.social_export_preview(
                self.jpeg, folder, preset="instagram_square",
                filename="post.jpg")
            with self.assertRaises(media.MediaError) as ctx:
                media.social_export_to_file(
                    make_jpeg(color=(10, 200, 10)), folder,
                    preset="instagram_square", filename="post.jpg",
                    planned_destination=preview.info[
                        "destination_path"],
                    preview_token=preview.info["preview_token"])
            self.assertEqual(ctx.exception.code,
                             "preview_token_mismatch")
            self.assertEqual(list(folder.iterdir()), [])
            with self.assertRaises(media.MediaError) as ctx:
                media.media_action(
                    {"action": "social_export",
                     "preset": "instagram_square",
                     "destination_dir": tmp, "filename": "post.jpg",
                     "planned_destination": preview.info[
                         "destination_path"],
                     "expected_output_sha256": "0" * 64},
                    self.jpeg)
            self.assertEqual(ctx.exception.code,
                             "preview_token_mismatch")
            self.assertEqual(list(folder.iterdir()), [])


class SelftestStatusTest(unittest.TestCase):
    def test_selftest_report_and_backend_status_readable(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, MUSE_SELFTEST_REPORT_DIR=tmp)
            proc = subprocess.run(
                [sys.executable,
                 str(ROOT / "tools" / "selftest_windows.py")],
                capture_output=True, text=True, env=env, timeout=120)
            self.assertIn(proc.returncode, (0, 1))
            report = json.loads(
                (pathlib.Path(tmp) / "report.json").read_text(
                    encoding="utf-8"))
            self.assertTrue(report["terminal"], report)
            self.assertFalse(report["running"])
            self.assertIn("summary", report)
            self.assertIn("heartbeat_at", report)
            self.assertEqual(report["steps_total"],
                             report["steps_passed"]
                             + report["steps_failed"])
            self.assertTrue(
                (pathlib.Path(tmp) / "report.html").is_file())
            self.assertTrue(
                (pathlib.Path(tmp) / "report.txt").is_file())
            status = workspace_module.selftest_status(tmp)
            self.assertTrue(status["available"], status)
            self.assertEqual(status["status"], report["status"])
            self.assertTrue(status["terminal"])
            self.assertIn("Self-test", status["summary"])
            self.assertEqual(status["report_dir"], tmp)

    def test_selftest_absent_and_stale_are_explicit(self):
        with tempfile.TemporaryDirectory() as tmp:
            absent = workspace_module.selftest_status(
                pathlib.Path(tmp) / "mai-esistita")
            # La cartella richiesta e' cercata per prima; se un report
            # reale esiste altrove puo' risultare available, ma lo
            # stato resta sempre dichiarato con le cartelle cercate.
            self.assertIn("searched_dirs", absent)
            self.assertIn("summary", absent)
            folder = pathlib.Path(tmp) / "latest"
            folder.mkdir()
            (folder / "report.json").write_text(json.dumps({
                "status": "running", "ok": None,
                "app_version": "v48", "current_step": "suite x.py",
                "heartbeat_at": time.time() - 3600,
                "steps": [{"name": "a", "exit": 0},
                          {"name": "b", "exit": 1}],
            }), encoding="utf-8")
            stale = workspace_module.selftest_status(folder)
            self.assertTrue(stale["available"])
            self.assertTrue(stale["running"])
            self.assertTrue(stale["stale"])
            self.assertEqual(stale["current_step"], "suite x.py")
            self.assertEqual(stale["steps_passed"], 1)
            self.assertEqual(stale["failed_steps"], ["b"])

    def test_selftest_bat_pins_report_dir_and_drops_stale(self):
        bat = (ROOT / "tools" / "SELFTEST.bat").read_text(
            encoding="utf-8", errors="replace")
        self.assertIn(
            'set "MUSE_SELFTEST_REPORT_DIR=%REPORTDIR%"', bat)
        self.assertIn('del /q "%REPORTDIR%\\report.html"', bat)
        self.assertIn("bootstrap.txt", bat)


if __name__ == "__main__":
    unittest.main(verbosity=2)
