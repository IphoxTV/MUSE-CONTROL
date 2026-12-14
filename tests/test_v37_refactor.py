#!/usr/bin/env python3
"""Regressioni v37: refactor manutenibilità senza cambio API."""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import agent  # noqa: E402
import muse_agent_common as common  # noqa: E402


def test_agent_core_shrunk_and_mixins_focused():
    assert len((ROOT / "src" / "agent.py").read_text(encoding="utf-8").splitlines()) < 3550  # v77 shared-session dispatch
    for path in sorted((ROOT / "src").glob("muse_agent_*.py")):
        limit = (3200 if path.name == "muse_agent_audit.py" else
                 2100 if path.name == "muse_agent_shell.py" else 1950)  # v62 audit command/macro
        assert len(path.read_text(encoding="utf-8").splitlines()) < limit, path.name


def test_mro_no_shadowed_methods():
    seen = {}
    for cls in agent.LocalAgent.__mro__[1:-1]:
        for name in vars(cls):
            if name.startswith("__"):
                continue
            assert name not in seen, (name, seen.get(name), cls)
            seen[name] = cls
    for name in ("click", "raise_taskbar", "semantic_hover", "app_catalog",
                 "ui_tree", "run_project_command", "write_text",
                 "capture_frame", "perform", "status"):
        assert callable(getattr(agent.LocalAgent, name)), name
    # Decoratori al confine dei blocchi estratti: _project_commands è
    # statico, set_capture_region resta metodo d'istanza.
    assert agent.LocalAgent._project_commands()["git_status"][0] == "git"
    assert not isinstance(
        vars(agent.SnapshotMixin)["set_capture_region"], staticmethod)


def test_reexports_are_same_objects():
    for name in ("Config", "AgentError", "list_monitors", "media_action",
                 "path_policy", "SUPPORTED_ACTIONS", "_win_mouse_input"):
        assert getattr(agent, name) is getattr(common, name), name


def test_mixins_use_explicit_imports():
    for path in sorted((ROOT / "src").glob("muse_agent_*.py")):
        if path.name == "muse_agent_common.py":
            continue
        source = path.read_text(encoding="utf-8")
        assert "import *" not in source, path.name
        assert "from __future__ import annotations" in source, path.name


def test_lazy_state_initialised(tmp_path=None):
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        local = agent.LocalAgent(agent.Config(
            roots=[pathlib.Path(tmp)],
            runtime_dir=pathlib.Path(tmp) / "runtime",
            token="x" * 40))
        assert local._ui_snapshot_generation == 0
        assert local._windows_cap == 80
        assert local._windows_total_seen is None
        assert local._capture_caps_cache is None
        assert local._clipboard_fallback == ""
        state = local.fast_state()
        assert state["windows_total"] == state["windows_shown"]


def test_avvia_checks_every_module():
    start_bat = (ROOT / "START.bat").read_bytes().decode()
    for path in sorted((ROOT / "src").glob("muse_*.py")):
        assert path.name in start_bat, path.name
    assert "\r\n" in start_bat


if __name__ == "__main__":
    test_agent_core_shrunk_and_mixins_focused()
    test_mro_no_shadowed_methods()
    test_reexports_are_same_objects()
    test_mixins_use_explicit_imports()
    test_lazy_state_initialised()
    test_avvia_checks_every_module()
    print("test_v37_refactor: OK")
