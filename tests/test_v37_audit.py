#!/usr/bin/env python3
"""Regressioni audit v37 (similari + Windows fixture)."""
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import agent  # noqa: E402
import muse_capture  # noqa: E402
import muse_media  # noqa: E402
import muse_uia  # noqa: E402


def make_agent(tmp, **kw):
    return agent.LocalAgent(agent.Config(
        roots=[pathlib.Path(tmp)],
        runtime_dir=pathlib.Path(tmp) / "runtime",
        token="x" * 40, **kw))


def test_restart_button_is_not_start_everywhere():
    assert muse_uia._is_start_element(
        {"automation_id": "RestartButton", "class_name": "RestartButton",
         "name": "Riavvia", "source": "shell", "role": "Button"}) is False
    source = (ROOT / "src" / "muse_uia.py").read_text(encoding="utf-8")
    assert source.count("restart") >= 5


def test_expand_nested_state_and_expand_only_propagation():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp, enable_input=True)
        local._ui_tree_cache = {"elements": [{
            "id": "e1", "name": "Nuovo", "role": "TreeItem",
            "automation_id": "new", "state": {"expand_collapse": "Expanded"},
        }]}
        import time
        local._ui_tree_cached_at = time.monotonic()
        result = local.semantic_expand("Nuovo", "TreeItem", "new", "e1")
        assert result["method"] == "already-expanded" and not result["acted"]
        seen = {}

        class FakeUIA:
            def semantic_invoke(self, *args, **kwargs):
                seen.update(kwargs)
                return {"invoked": True, "acted": True, "method": "expand"}

        local.uia_client = FakeUIA()
        local.semantic_invoke("Nuovo", "TreeItem", "new", expand_only=True)
        assert seen["expand_only"] is True


def test_tool_preflight_uses_resolved_executable():
    preflight = agent.LocalAgent._tool_preflight("git_status")
    if preflight["available"]:
        assert pathlib.Path(preflight["command"][0]).is_absolute()


def test_child_env_never_carries_token():
    os.environ["MUSE_CONTROL_AGENT_TOKEN"] = "secret-token"
    try:
        for module in (muse_uia, muse_media, muse_capture):
            assert "MUSE_CONTROL_AGENT_TOKEN" not in module._child_env()
    finally:
        os.environ.pop("MUSE_CONTROL_AGENT_TOKEN", None)


def test_export_dangling_symlink_renames():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp, enable_write=True)
        target = pathlib.Path(tmp) / "shot.jpg"
        try:
            target.symlink_to(pathlib.Path(tmp) / "missing.jpg")
        except OSError:
            return
        planned, renamed = local._plan_export_path(str(target), "instagram_story")
        assert renamed and planned.name == "shot-2.jpg"


def test_sequence_wait_with_spaces_and_clipboard_cap():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp, enable_input=True, enable_clipboard=True)
        result = local.perform({"action": "sequence", "steps": [
            {"action": " wait", "ms": 1}]})["result"]
        assert result["complete"] is True
        try:
            local.clipboard("set", "x" * 100_001)
            raise AssertionError("cap clipboard non applicato")
        except agent.AgentError as exc:
            assert exc.status == 413


def test_ci_test_files_have_main_runner():
    for name in ("test_v35_regressions.py", "test_v35_deep_regressions.py",
                 "test_v36_windows_fixtures.py"):
        assert '__main__' in (ROOT / "tests" / name).read_text(encoding="utf-8"), name


if __name__ == "__main__":
    test_restart_button_is_not_start_everywhere()
    test_expand_nested_state_and_expand_only_propagation()
    test_tool_preflight_uses_resolved_executable()
    test_child_env_never_carries_token()
    test_export_dangling_symlink_renames()
    test_sequence_wait_with_spaces_and_clipboard_cap()
    test_ci_test_files_have_main_runner()
    print("test_v37_audit: OK")
