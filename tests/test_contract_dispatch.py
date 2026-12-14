#!/usr/bin/env python3
"""Contratti condivisi: dispatch, firme, invarianti, fail-fast.

Causa sistemica regressioni: payload liberi JS/Python/PowerShell e
mock che accettano tutto. Qui ogni azione supportata ha contratto,
ogni chiamata self.* rispetta la firma reale (AST+inspect), e
perform() rifiuta payload malformati prima degli effetti.
"""
import ast
import inspect
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import agent  # noqa: E402
from muse_contract import (  # noqa: E402
    ACTION_CONTRACTS, CONTRACT_VERSION, ContractError,
    validate_payload, validate_result)

PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")

SAMPLES = {
    "direct_click": {"x": 1, "y": 2},
    "direct_drag": {"x": 1, "y": 2, "x2": 3, "y2": 4},
    "direct_scroll": {"x": 1, "y": 2},
    "direct_type": {"text": "x"},
    "direct_key": {"key": "enter"},
    "context_menu": {"x": 1, "y": 2},
    "semantic_click": {"x": 1, "y": 2},
    "semantic_set_value": {"text": "x", "name": "Cerca", "role": "Edit",
                            "type_source": "field", "text_length": 1,
                            "text_sha256": "2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a4881"},
    "background_window": {"native_handle": 1, "window_action": "minimize"},
    "semantic_invoke": {"name": "Start", "role": "Button"},
    "semantic_expand": {"name": "Nuovo", "role": "MenuItem"},
    "semantic_focus": {"name": "Cerca", "role": "Edit"},
    "semantic_select_field": {"name": "Cerca", "role": "Edit"},
    "semantic_context_menu": {"name": "Nuovo", "role": "MenuItem"},
    "set_physical_input": {"armed": False},
    "request_physical_input": {"reason": "OBS"},
    "decide_physical_input": {"approved": False},
    "move_window_to_monitor": {"native_handle": 1},
    "window_action": {"native_handle": 1, "window_action": "minimize"},
    "launch_app": {"app": "notepad"},
    "list_dir": {"path": "."}, "read_text": {"path": "a.txt"},
    "write_text": {"path": "a.txt", "text": "x"},
    "replace_text": {"path": "a.txt", "old_text": "a",
                     "new_text": "b"},
    "git_status": {"path": "."},
    "search_text": {"path": ".", "query": "x"},
    "read_many": {"paths": ["a.txt"]},
    "project_snapshot": {"path": "."},
    "run_project_command": {"command": "git_status", "path": "."},
    "start_job": {"command": "job_probe", "path": "."},
    "job_status": {"job_id": "job-x-1"},
    "cancel_job": {"job_id": "job-x-1"},
    "sequence": {"steps": [{"action": "heartbeat"}]},
    "command": {"verb": "status", "args": {}},
    "macro": {"steps": [{"verb": "status", "args": {}}]},
    "command_catalog": {},
    "click": {"x": 1, "y": 2}, "double_click": {"x": 1, "y": 2},
    "type": {"text": "x", "type_source": "keyboard", "target_identity": {"native_handle": 4242, "process_name": "notepad.exe", "title": "appunti.txt", "window_key": "hwnd:4242"}}, "key": {"key": "esc", "target_identity": {"native_handle": 4242, "process_name": "notepad.exe", "title": "appunti.txt", "window_key": "hwnd:4242"}}, "key_down": {"key": "a", "code": "KeyA", "target_identity": {"native_handle": 4242, "process_name": "notepad.exe", "title": "appunti.txt", "window_key": "hwnd:4242"}},
    "mouse_move": {"x": 1, "y": 2},
    "mouse_down": {"x": 1, "y": 2}, "mouse_up": {"x": 1, "y": 2},
    "delete": {"path": "a.txt"}, "delete_file": {"path": "a.txt"},
    "remove": {"path": "a.txt"}, "remove_file": {"path": "a.txt"},
    "trash": {"path": "a.txt"}, "trash_file": {"path": "a.txt"},
}


def make_agent(tmp):
    return agent.LocalAgent(agent.Config(
        roots=[pathlib.Path(tmp)],
        runtime_dir=pathlib.Path(tmp) / "runtime",
        token="test-token-v39-0123456789abcdefX",
        enable_input=True, enable_write=True, enable_scripts=True,
        enable_clipboard=True))


def test_contract_covers_all_supported_actions():
    assert set(ACTION_CONTRACTS) == set(agent.SUPPORTED_ACTIONS)
    assert len(ACTION_CONTRACTS) == 86
    for action in agent.SUPPORTED_ACTIONS:
        validate_payload(action, {"action": action,
                                  **SAMPLES.get(action, {})})
    assert CONTRACT_VERSION in PAGE
    assert "validateOutgoing" in PAGE


def test_dispatch_branches_cover_supported():
    source = (ROOT / "src" / "agent.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    dispatched = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and \
                isinstance(node.left, ast.Name) and \
                node.left.id == "action":
            for comp in node.comparators:
                if isinstance(comp, ast.Constant) and \
                        isinstance(comp.value, str):
                    dispatched.add(comp.value)
                elif isinstance(comp, ast.Name) and \
                        comp.id == "DELETE_ACTIONS":
                    dispatched |= set(agent.DELETE_ACTIONS)
                elif isinstance(comp, (ast.Set, ast.List, ast.Tuple)):
                    for elt in comp.elts:
                        if isinstance(elt, ast.Constant):
                            dispatched.add(elt.value)
    missing = set(agent.SUPPORTED_ACTIONS) - dispatched
    assert not missing, missing


def test_self_call_arity_matches_signatures():
    """Ogni self.metodo(...) in agent+mixin rispetta la firma reale.

    Avrebbe preso context_menu/WindowFromPoint-class di bug a
    livello Python prima della batteria PC.
    """
    problems = []
    for path in [ROOT / "src" / "agent.py",
                 *sorted((ROOT / "src").glob("muse_agent_*.py"))]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (isinstance(func, ast.Attribute)
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "self"):
                continue
            method = getattr(agent.LocalAgent, func.attr, None)
            if method is None or not callable(method):
                continue
            try:
                sig = inspect.signature(method)
            except (TypeError, ValueError):
                continue
            params = [p for p in sig.parameters.values()
                      if p.name != "self"]
            if any(p.kind == inspect.Parameter.VAR_POSITIONAL
                   for p in params):
                continue
            positional = [p for p in params if p.kind in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD)]
            required = [p for p in positional
                        if p.default is inspect.Parameter.empty]
            kwonly_required = [
                p for p in params
                if p.kind == inspect.Parameter.KEYWORD_ONLY
                and p.default is inspect.Parameter.empty]
            n_args = len(node.args)
            keywords = {kw.arg for kw in node.keywords if kw.arg}
            if n_args > len(positional):
                problems.append(
                    f"{path.name}:{node.lineno} {func.attr} "
                    f"{n_args} args > {len(positional)} params")
            supplied = {p.name for p in positional[:n_args]} | keywords
            for param in required + kwonly_required:
                if param.name not in supplied and not any(
                        kw.arg is None for kw in node.keywords):
                    problems.append(
                        f"{path.name}:{node.lineno} {func.attr} "
                        f"manca {param.name}")
    assert not problems, problems[:20]


def test_fail_fast_before_effects():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp)
        for payload in (
                {"action": "azione_inventata"},
                {"action": "click", "x": "uno", "y": 2},
                {"action": "click", "x": True, "y": 2},
                {"action": "write_text", "path": "a.txt"},
                {"action": "sequence", "steps": [
                    {"action": "click", "x": 1}]},
        ):
            try:
                local.perform(payload)
                raise AssertionError(f"doveva rifiutare {payload}")
            except agent.AgentError as exc:
                assert (exc.details or {}).get("kind") == \
                    "contract_violation", (payload, exc.details)
        assert not (pathlib.Path(tmp) / "a.txt").exists()


def test_result_invariants_verified_required():
    assert validate_result("alt_tab", {"verified": True, "method": "x", "mouse_used": False, "keyboard_used": False, "input_mode": "win32-api"}) == []
    assert validate_result("alt_tab", {"method": "x"})
    assert validate_result("status", {
        "app_version": "v40", "supported_actions": []}) == []
    assert validate_result("read_many", {
        "files": [], "total": 1, "shown": 2})
    assert validate_result("sequence", {
        "sequence": [], "complete": True, "truncated": True})


def test_perform_safe_actions_contract_ok():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp)
        for action in ("heartbeat", "status", "capabilities",
                       "list_monitors", "list_jobs",
                       "virtual_workspace", "release_all"):
            out = local.perform({"action": action})
            assert out["ok"] and out["action"] == action, action
        status = local.perform({"action": "status"})["result"]
        assert status["contract_version"] == CONTRACT_VERSION
        caps = local.perform({"action": "capabilities"})["result"]
        assert caps["contract"]["contract_version"] == \
            CONTRACT_VERSION
        assert set(caps["contract"]["actions"]) == \
            set(agent.SUPPORTED_ACTIONS)


def test_contract_error_type():
    try:
        validate_payload("click", {"action": "click", "x": 1})
        raise AssertionError("doveva sollevare")
    except ContractError:
        pass


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"OK {name}")
            except Exception as exc:
                failures += 1
                print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    raise SystemExit(1 if failures else 0)
