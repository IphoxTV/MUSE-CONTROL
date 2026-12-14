#!/usr/bin/env python3
"""Regressioni v45: contratto omitted/results, desktop.ini UTF-16,
run_script cwd deterministico.

Batteria v44 FAIL: snapshot/search omitted dict non int e results
assente; desktop.ini UTF-16 letto come binario; script con cwd
relativo falliva a seconda della cwd del server.
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import agent as agent_module  # noqa: E402
from muse_contract import validate_result  # noqa: E402
from muse_workspace import Workspace, decode_text_bytes  # noqa: E402

INI_TEXT = "[.ShellClassInfo]\r\nIconResource=ago,0\r\nInfoTip=prova\r\n"


def make_agent(tmp, runtime_dir=None):
    return agent_module.LocalAgent(agent_module.Config(
        roots=[pathlib.Path(tmp)],
        runtime_dir=runtime_dir or pathlib.Path(tmp) / "runtime",
        token="test-v45-" * 4, enable_input=True, enable_write=True,
        enable_scripts=True, enable_clipboard=True))


def search_result(**over):
    result = {
        "results": [{"path": "a.txt"}], "matches": [{"path": "a.txt"}],
        "shown": 1, "total": 1, "omitted": 0, "omitted_detail": {},
        "omitted_count": 0, "omitted_text": "0",
        "truncated": False, "complete": True}
    result.update(over)
    return result


class TestContractOmittedResults(unittest.TestCase):
    def test_omitted_type_every_action(self):
        base = {"app_version": "v45", "supported_actions": []}
        for bad in ({"x": 1}, "sconosciuti", True, -1, 1.5, ["x"]):
            self.assertTrue(
                validate_result("status", {**base, "omitted": bad}),
                bad)
        self.assertEqual(
            validate_result("status", {**base, "omitted": 0}), [])
        # null ammesso solo se dichiarato (truncated/complete=false)
        self.assertTrue(validate_result(
            "status", {**base, "omitted": None}))
        self.assertEqual(validate_result("status", {
            **base, "omitted": None, "truncated": True,
            "complete": False, "omitted_count": None,
            "omitted_text": "sconosciuti (troncata)",
            "omitted_detail": {"files_unscanned": None}}), [])

    def test_results_type_every_action(self):
        base = {"app_version": "v45", "supported_actions": []}
        for bad in ({"x": 1}, "x", None, 3, True):
            self.assertTrue(
                validate_result("status", {**base, "results": bad}),
                bad)
        self.assertEqual(
            validate_result("status", {**base, "results": []}), [])

    def test_omitted_detail_count_text_coherence(self):
        self.assertTrue(validate_result("search_text", search_result(
            omitted_detail={"files_unscanned": "sconosciuti"})))
        self.assertTrue(validate_result("search_text", search_result(
            omitted_count=2)))
        self.assertTrue(validate_result("search_text", search_result(
            omitted_text="2")))
        self.assertEqual(
            validate_result("search_text", search_result()), [])

    def test_search_snapshot_equations(self):
        # Troncata: total/omitted entrambi null dichiarati = ok.
        self.assertEqual(validate_result("search_text", search_result(
            total=None, omitted=None, omitted_count=None,
            omitted_text="sconosciuti (ricerca troncata)",
            truncated=True, complete=False)), [])
        # Uno solo null = incoerente.
        self.assertTrue(validate_result("search_text", search_result(
            omitted=None, omitted_count=None,
            omitted_text="sconosciuti", truncated=True,
            complete=False)))
        self.assertTrue(validate_result("search_text", search_result(
            total=None, truncated=True, complete=False)))
        # results non alias / lunghezza diversa da shown.
        self.assertTrue(validate_result("search_text", search_result(
            results=[{"path": "altro.txt"}])))
        self.assertTrue(validate_result("search_text", search_result(
            shown=2, total=2)))
        # complete con omessi = incoerente.
        self.assertTrue(validate_result("search_text", search_result(
            total=3, omitted=2, omitted_count=2, omitted_text="2")))
        # Snapshot cap albero: troncata ma omessi noti, equazione ok.
        snap = {
            "path": "/x", "path_absolute": "/x",
            "results": ["a.txt"], "tree": ["a.txt"], "shown": 1,
            "total": 4, "omitted": 3,
            "omitted_detail": {"tree_entries": 3,
                               "files_unscanned": 0},
            "omitted_count": 3, "omitted_text": "3",
            "truncated": True, "complete": False}
        self.assertEqual(validate_result("project_snapshot", snap), [])
        self.assertTrue(validate_result(
            "project_snapshot", {**snap, "omitted": {"tree_entries": 3}}))
        self.assertTrue(validate_result(
            "project_snapshot",
            {k: v for k, v in snap.items() if k != "results"}))

    def test_read_many_dup_equation_and_results(self):
        result = {"files": [{}, {}], "results": [{}, {}], "total": 4,
                  "shown": 2, "omitted": 1, "duplicates_removed": 1}
        self.assertEqual(validate_result("read_many", result), [])
        self.assertTrue(validate_result(
            "read_many", {**result, "omitted": 0}))


class TestWorkspaceSearchSnapshot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        for index in range(6):
            (self.root / f"file{index}.txt").write_text(
                "ago nel pagliaio\n", encoding="utf-8")
        self.ws = Workspace([self.root], enable_write=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_search_complete_and_truncated(self):
        result = self.ws.search("ago")
        self.assertIs(type(result["omitted"]), int)
        self.assertEqual(result["omitted"], 0)
        self.assertIs(result["results"], result["matches"])
        self.assertEqual(result["shown"], len(result["results"]))
        self.assertEqual(result["total"],
                         result["shown"] + result["omitted"])
        self.assertEqual(validate_result("search_text", result), [])
        capped = self.ws.search("ago", max_results=2)
        self.assertTrue(capped["truncated"])
        self.assertIsNone(capped["omitted"])
        self.assertIsNone(capped["total"])
        self.assertIsNone(capped["omitted_matches"])
        self.assertIsNone(capped["omitted_count"])
        self.assertIn("sconosciuti", capped["omitted_text"])
        self.assertTrue(all(
            value is None or type(value) is int
            for value in capped["omitted_detail"].values()))
        self.assertEqual(validate_result("search_text", capped), [])

    def test_snapshot_complete_tree_cap_scan_truncated(self):
        snap = self.ws.snapshot(".", include_git=False)
        self.assertIs(snap["results"], snap["tree"])
        self.assertEqual(snap["shown"], len(snap["tree"]))
        self.assertEqual(snap["total"], snap["shown"] + snap["omitted"])
        self.assertEqual(validate_result("project_snapshot", snap), [])
        capped = self.ws.snapshot(".", max_entries=2,
                                  include_git=False)
        self.assertTrue(capped["truncated"])
        self.assertIs(type(capped["omitted"]), int)
        self.assertGreater(capped["omitted"], 0)
        self.assertEqual(capped["total"],
                         capped["shown"] + capped["omitted"])
        self.assertEqual(
            validate_result("project_snapshot", capped), [])
        scanned = self.ws.snapshot(".", max_files=1,
                                   include_git=False)
        self.assertTrue(scanned["truncated"])
        self.assertIsNone(scanned["omitted"])
        self.assertIsNone(scanned["total"])
        self.assertEqual(
            validate_result("project_snapshot", scanned), [])

    def test_prune_omitted_int(self):
        for index in range(5):
            (self.root / f"a.txt.muse-control-backup-{index}").write_text(
                "x", encoding="utf-8")
        result = self.ws.prune_backups(
            ".", older_than_days=0, keep_newest=0, max_delete=2)
        self.assertIs(type(result["omitted"]), int)
        self.assertEqual(result["total"],
                         result["shown"] + result["omitted"])
        self.assertEqual(result["omitted_count"], result["omitted"])


class TestAgentBoundaryNormalization(unittest.TestCase):
    def test_agent_search_snapshot_contract_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "a.txt").write_text("ago\n", encoding="utf-8")
            local = make_agent(tmp)
            found = local.search_text(tmp, "ago")
            self.assertIs(type(found["omitted"]), int)
            self.assertIs(found["results"], found["matches"])
            self.assertEqual(validate_result("search_text", found), [])
            snap = local.project_snapshot(tmp)
            self.assertIs(type(snap["omitted"]), int)
            self.assertIs(snap["results"], snap["tree"])
            self.assertEqual(
                validate_result("project_snapshot", snap), [])
            many = local.read_many(["a.txt", "a.txt", "manca.txt"])
            self.assertIs(many["results"], many["files"])
            self.assertIs(type(many["omitted"]), int)
            self.assertEqual(validate_result("read_many", many), [])

    def test_old_workspace_dict_omitted_normalized_at_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = make_agent(tmp)

            class OldWorkspace:
                def search(self, query, path="."):
                    return {
                        "matches": [{"path": "a.txt", "line": 1}],
                        "shown": 1, "total": None, "truncated": True,
                        "complete": False, "scanned_files": 3,
                        "omitted": {"matches_beyond_limit": "sconosciuti",
                                    "files_unscanned": "sconosciuti"},
                        "omitted_count": None,
                        "omitted_text": "sconosciuti (ricerca troncata)"}

                def snapshot(self, path="."):
                    return {
                        "tree": ["a.txt"], "tree_total": None,
                        "files": 1, "dirs": 0, "git": {},
                        "truncated": True, "complete": False,
                        "omitted": {"tree_entries": 0,
                                    "files_unscanned": "sconosciuti"},
                        "omitted_count": None,
                        "omitted_text": "sconosciuti (scansione troncata)"}

            local.workspace_service = OldWorkspace()
            found = local.search_text(tmp, "ago")
            self.assertIsNone(found["omitted"])
            self.assertIs(found["results"], found["matches"])
            self.assertEqual(found["omitted_detail"],
                             {"matches_beyond_limit": None,
                              "files_unscanned": None})
            self.assertEqual(validate_result("search_text", found), [])
            snap = local.project_snapshot(tmp)
            self.assertIsNone(snap["omitted"])
            self.assertIsNone(snap["total"])
            self.assertIs(snap["results"], snap["tree"])
            self.assertEqual(
                validate_result("project_snapshot", snap), [])


class TestPerformEndToEnd(unittest.TestCase):
    def test_perform_search_snapshot_read_many_run_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "desktop.ini").write_bytes(
                b"\xff\xfe" + INI_TEXT.encode("utf-16-le"))
            (root / "script.py").write_text(
                "import os\nprint(os.getcwd())\n", encoding="utf-8")
            local = make_agent(tmp)
            for payload in (
                    {"action": "search_text", "path": tmp,
                     "query": "IconResource"},
                    {"action": "project_snapshot", "path": tmp},
                    {"action": "read_many", "paths": ["desktop.ini"]},
                    {"action": "read_text", "path": "desktop.ini"},
                    {"action": "run_script", "path": "script.py",
                     "args": []}):
                out = local.perform(payload)
                self.assertTrue(out["ok"], payload)
                self.assertEqual(
                    validate_result(payload["action"], out["result"]),
                    [], payload)
            found = local.perform(
                {"action": "search_text", "path": tmp,
                 "query": "IconResource"})["result"]
            self.assertEqual(len(found["results"]), 1)
            script = local.perform(
                {"action": "run_script", "path": "script.py",
                 "args": []})["result"]
            self.assertEqual(script["cwd"], str(root.resolve()))


class TestDesktopIniUtf16(unittest.TestCase):
    VARIANTS = {
        "bom_le": b"\xff\xfe" + INI_TEXT.encode("utf-16-le"),
        "le_no_bom": INI_TEXT.encode("utf-16-le"),
        "bom_be": b"\xfe\xff" + INI_TEXT.encode("utf-16-be"),
        "be_no_bom": INI_TEXT.encode("utf-16-be"),
    }

    def test_decode_helper_variants_and_binary(self):
        for name, data in self.VARIANTS.items():
            decoded = decode_text_bytes(data)
            self.assertIsNotNone(decoded, name)
            text, encoding, lossy = decoded
            self.assertIn("IconResource=ago,0", text, name)
            self.assertTrue(encoding.startswith("utf-16"), name)
            self.assertFalse(lossy, name)
        self.assertIsNone(decode_text_bytes(bytes(range(256)) * 4))
        self.assertIsNone(decode_text_bytes(
            b"\x01\x00\x02\x00\x03\x00\x04\x00" * 8))
        self.assertEqual(decode_text_bytes("ciao\n".encode()),
                         ("ciao\n", "utf-8", False))

    def test_read_text_search_read_many(self):
        for name, data in self.VARIANTS.items():
            with tempfile.TemporaryDirectory() as tmp:
                root = pathlib.Path(tmp)
                (root / "desktop.ini").write_bytes(data)
                local = make_agent(tmp)
                read = local.read_text("desktop.ini")
                self.assertIn("IconResource=ago,0", read["text"], name)
                self.assertTrue(
                    read["encoding"].startswith("utf-16"), name)
                self.assertFalse(read["lossy_decode"], name)
                self.assertFalse(read["editable"], name)
                found = local.search_text(tmp, "IconResource")
                content = [m for m in found["results"]
                           if m["kind"] == "content"]
                self.assertEqual(len(content), 1, name)
                self.assertIn("IconResource=ago,0",
                              content[0]["preview"], name)
                self.assertTrue(
                    content[0]["encoding"].startswith("utf-16"), name)
                many = local.read_many(["desktop.ini"])
                entry = many["files"][0]
                self.assertIn("IconResource=ago,0", entry["text"], name)
                self.assertTrue(
                    entry["encoding"].startswith("utf-16"), name)

    def test_true_binary_still_binary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "blob.txt").write_bytes(bytes(range(256)) * 4)
            (root / "blob2.txt").write_bytes(
                b"\x00\x01\x02\x00ago\x00\xff\xfe\x00\x03" * 16)
            local = make_agent(tmp)
            with self.assertRaises(agent_module.AgentError):
                local.read_text("blob.txt")
            found = local.search_text(tmp, "ago")
            self.assertEqual(
                [m for m in found["results"] if m["kind"] == "content"],
                [])
            self.assertGreaterEqual(
                found["skipped_by_reason"].get("binary_content", 0), 1)
            many = local.read_many(["blob.txt"])
            self.assertEqual(many["files"][0].get("error_detail", {})
                             .get("code"), "file_binary")

    def test_utf8_still_editable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "a.txt").write_text("ciao\n", encoding="utf-8")
            read = make_agent(tmp).read_text("a.txt")
            self.assertEqual(read["encoding"], "utf-8")
            self.assertTrue(read["editable"])


class TestRunScriptCwd(unittest.TestCase):
    def test_relative_script_path_and_cwd_declared(self):
        with tempfile.TemporaryDirectory() as tmp, \
                tempfile.TemporaryDirectory() as elsewhere:
            root = pathlib.Path(tmp)
            sub = root / "sub"
            sub.mkdir()
            (sub / "dati.txt").write_text("contenuto-dati",
                                          encoding="utf-8")
            (sub / "script.py").write_text(
                "import os\n"
                "print(os.getcwd())\n"
                "print(open('dati.txt', encoding='utf-8').read())\n",
                encoding="utf-8")
            local = make_agent(tmp)
            previous = os.getcwd()
            os.chdir(elsewhere)
            try:
                result = local.run_script("sub/script.py", [])
            finally:
                os.chdir(previous)
            self.assertTrue(result["success"], result)
            self.assertIn(str(sub.resolve()), result["stdout"])
            self.assertIn("contenuto-dati", result["stdout"])
            self.assertEqual(result["cwd"], str(sub.resolve()))
            self.assertEqual(result["cwd_absolute"], result["cwd"])
            self.assertEqual(result["cwd_source"], "script_directory")
            self.assertEqual(result["path_absolute"],
                             str((sub / "script.py").resolve()))
            self.assertEqual(result["base_root"], str(root.resolve()))
            self.assertEqual(result["resolved_from"], "base_root")
            self.assertEqual(validate_result("run_script", result), [])

    def test_editor_script_relative_runtime_declared(self):
        with tempfile.TemporaryDirectory() as tmp, \
                tempfile.TemporaryDirectory() as elsewhere:
            local = make_agent(
                tmp, runtime_dir=pathlib.Path("runtime-rel"))
            previous = os.getcwd()
            os.chdir(elsewhere)
            try:
                result = local.run_script(
                    "", [], text="import os\nprint(os.getcwd())\n",
                    language="python")
            finally:
                os.chdir(previous)
            expected = (pathlib.Path(tmp) / "runtime-rel").resolve()
            self.assertTrue(result["success"], result)
            self.assertEqual(result["cwd"], str(expected))
            self.assertEqual(result["cwd_source"],
                             "editor_runtime_directory")
            self.assertIn(str(expected), result["stdout"])
            self.assertFalse(
                (pathlib.Path(elsewhere) / "runtime-rel").exists())

    def test_relative_cwd_resolved_from_declared_base(self):
        with tempfile.TemporaryDirectory() as tmp, \
                tempfile.TemporaryDirectory() as elsewhere:
            sub = pathlib.Path(tmp) / "sub"
            sub.mkdir()
            local = make_agent(tmp)
            previous = os.getcwd()
            os.chdir(elsewhere)
            try:
                outcome = local._run_cancellable(
                    [sys.executable, "-c",
                     "import os; print(os.getcwd())"],
                    cwd="sub", timeout=10)
            finally:
                os.chdir(previous)
            self.assertEqual(outcome["returncode"], 0)
            self.assertIn(str(sub.resolve()), outcome["stdout"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
