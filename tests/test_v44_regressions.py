"""Regressioni v44 (batteria v43): job time/seq, countdown, dedup
prefissi ruolo, Porta qui registro, conti Desktop, chiusura scheda,
audit AST nomi non definiti."""
from __future__ import annotations

import ast
import builtins
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")


class TestJobTimeImport(unittest.TestCase):
    def test_start_job_client_request_id_dedup(self):
        import agent as agent_module
        with tempfile.TemporaryDirectory() as tmp:
            agent = agent_module.LocalAgent(
                agent_module.Config(
                    roots=[pathlib.Path(tmp)],
                    runtime_dir=pathlib.Path(tmp) / "runtime",
                    token="t"*40, enable_scripts=True))
            try:
                first = agent.start_job("job_probe", tmp,
                                        client_request_id="req-v44")
                second = agent.start_job("job_probe", tmp,
                                         client_request_id="req-v44")
                self.assertEqual(first["job_id"], second["job_id"])
                self.assertTrue(second.get("deduplicated"))
            finally:
                try:
                    agent.cancel_job(first["job_id"])
                except Exception:
                    pass

    def test_no_undefined_names_ast(self):
        # Audit AST permanente: avrebbe intercettato `time` mancante.
        problems = []
        for path in sorted((ROOT / "src").glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            defined = set(dir(builtins)) | {"__file__", "__name__",
                                            "__doc__", "__all__"}
            star = False
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        defined.add((alias.asname or alias.name)
                                    .split(".")[0])
                elif isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        if alias.name == "*":
                            star = True
                        else:
                            defined.add(alias.asname or alias.name)
                elif isinstance(node, (ast.FunctionDef,
                                       ast.AsyncFunctionDef,
                                       ast.ClassDef, ast.Lambda)):
                    if hasattr(node, 'name'):
                        defined.add(node.name)
                    for arg in getattr(node, "args", ast.arguments(
                            posonlyargs=[], args=[], kwonlyargs=[],
                            kw_defaults=[], defaults=[])).args:
                        defined.add(arg.arg)
                    args = getattr(node, "args", None)
                    if args:
                        for group in (args.posonlyargs, args.kwonlyargs):
                            for arg in group:
                                defined.add(arg.arg)
                        if args.vararg:
                            defined.add(args.vararg.arg)
                        if args.kwarg:
                            defined.add(args.kwarg.arg)
                elif isinstance(node, ast.Name) and isinstance(
                        node.ctx, ast.Store):
                    defined.add(node.id)
                elif isinstance(node, ast.comprehension):
                    for sub in ast.walk(node.target):
                        if isinstance(sub, ast.Name):
                            defined.add(sub.id)
                elif isinstance(node, ast.ExceptHandler) and node.name:
                    if hasattr(node, 'name'):
                        defined.add(node.name)
                elif isinstance(node, (ast.Global, ast.Nonlocal)):
                    defined.update(node.names)
            if star:
                continue  # star-import maschera: dichiarato
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and isinstance(
                        node.ctx, ast.Load) \
                        and node.id not in defined:
                    problems.append(f"{path.name}:{node.lineno} {node.id}")
        self.assertEqual(problems, [])


class TestCountdownPage(unittest.TestCase):
    def test_tick_render_pure_no_rebase(self):
        self.assertIn("renderPhysicalLabel(now)", PAGE)
        self.assertNotIn(
            "physical_expires_in_seconds:Math.max(0,", PAGE)
        self.assertIn("physical_expires_in_seconds=null", PAGE)

    def test_label_tick_finally_reschedules(self):
        self.assertIn("finally { try { renderLabels(); }", PAGE)

    def test_job_seq_single_increment(self):
        self.assertIn("'-' + seq", PAGE)
        self.assertNotIn("(++jobStartSeq)", PAGE)

    def test_already_gone_and_legacy(self):
        self.assertIn("result.already_gone", PAGE)
        self.assertIn("removeJob(askedJob)", PAGE)

    def test_close_tab_no_beforeunload_prompt(self):
        self.assertIn('id="wsCloseTab"', PAGE)
        self.assertIn("Close tab", PAGE)
        self.assertNotIn("addEventListener('beforeunload'", PAGE)
        self.assertIn("pagehide", PAGE)

    def test_meta_start_semantic_disarmed(self):
        self.assertIn("automation_id:'StartButton'", PAGE)

    def test_desktop_counts_single_source(self):
        self.assertIn("desktopShownCount", PAGE)
        self.assertNotIn("Math.min(desktopFiles.length, 10)", PAGE)
        self.assertNotIn("desktopFiles.length - 10", PAGE)


class TestDedupPrefixes(unittest.TestCase):
    def test_strip_recursive(self):
        import muse_uia
        self.assertEqual(
            muse_uia.strip_role_prefixes("Button: Button: Start",
                                         "Button"), "Start")
        self.assertEqual(
            muse_uia._display_name("Menu: impostazioni", "Button"),
            "Menu: impostazioni")
        self.assertEqual(
            muse_uia._display_name("Edit: Edit: Cerca", "Edit"),
            "Cerca")

    def test_dedupe_prefixed_plain_same_aid(self):
        import muse_uia
        base = {"role": "Button", "automation_id": "StartButton",
                "x": 0, "y": 0, "width": 50, "height": 50,
                "source": "shell"}
        items = [dict(base, name="Start", id="1"),
                 dict(base, name="Button: Start", id="2")]
        deduped, removed = muse_uia.dedupe_elements(items)
        self.assertEqual(len(deduped), 1)
        self.assertGreaterEqual(removed, 1)


class TestWindowRegistry(unittest.TestCase):
    def test_transient_never_porta_qui(self):
        import agent as agent_module
        with tempfile.TemporaryDirectory() as tmp:
            agent = agent_module.LocalAgent(
                agent_module.Config(
                    roots=[pathlib.Path(tmp)],
                    runtime_dir=pathlib.Path(tmp) / "runtime",
                    token="t"*40))
            win_a = {"native_handle": 11, "title": "A", "x": 0, "y": 0,
                     "width": 100, "height": 100}
            win_b = {"native_handle": 22, "title": "B", "x": 0, "y": 0,
                     "width": 100, "height": 100}
            seq = [[win_a], [win_a, win_b], [win_a], [win_a]]
            agent._windows_enumeration_ok = True
            agent._windows_total_seen = 2
            results = []
            for windows in seq:
                agent.list_windows = lambda w=windows: [dict(x) for x in w]
                results.append(agent._merge_windows([]))
            titles = [[w["title"] for w in r] for r in results]
            self.assertNotIn("B", titles[1])   # transitoria mai promossa
            self.assertNotIn("B", titles[2])
            self.assertIn("A", titles[3])      # stabile dopo 2 enum


if __name__ == "__main__":
    unittest.main()
