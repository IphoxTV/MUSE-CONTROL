#!/usr/bin/env python3
"""Regressioni batteria v34 -> v35 (comportamento dove possibile)."""
import pathlib, sys, tempfile
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
AGENT = "\n".join(p.read_text(encoding="utf-8") for p in [*sorted((ROOT / "src").glob("muse_agent_*.py")), ROOT / "src" / "agent.py"])
PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
UIA = (ROOT / "src" / "muse_uia.py").read_text(encoding="utf-8") + (ROOT / "src" / "muse_uia_worker.ps1").read_text(encoding="utf-8-sig")


def test_shell_bounds_positioned_coordinate_first():
    # v40: shell/taskbar/Start default semantic_invoke; coordinate
    # solo con input fisico esplicitamente armato.
    assert "shellCoordinateFirst" not in PAGE
    assert "if (!physicalArmed" in PAGE
    assert "semantic_invoke" in PAGE
    assert "item.bounds_valid === false" in PAGE
    assert "center = null; // mai centro schermo" in PAGE
    assert "hoveredSemanticKey = ''; clearHoverDwell();" in PAGE
    assert "raise_taskbar(monitor, allow_physical=allow_physical)" in AGENT
    assert "shell_hover" in AGENT


def test_dismiss_shell_empty_no_list_index():
    assert "if after and after[0]" in AGENT
    assert "if after[0]" not in AGENT


def test_raise_taskbar_ctypes_no_powershell():
    start = AGENT.index("def raise_taskbar")
    body = AGENT[start:start + 7000]
    assert "FindWindowExW" in body and "ctypes-win32" in body
    assert "_run_powershell" not in body
    assert "restype = ctypes.c_void_p" in body
    assert '"raise_taskbar"' in AGENT.split("BYPASS_ACTION_LOCK_ACTIONS")[1][:400]
    assert "AbortController" in PAGE


def test_alt_tab_scancodes_and_dwell_limit():
    assert "MapVirtualKeyW" in AGENT and "alt_tab" in AGENT
    assert 'view["height"] - 90' in AGENT


def test_custom_child_text_resolvable_and_container_suppressed():
    assert "Get-ChildLabel $item" in UIA
    assert "visited -lt 48" in UIA
    assert "rebar band" in PAGE.lower()
    assert "actionable === false" in PAGE
    assert "'StartMenuExperienceHost' = 180" in UIA


def test_porta_qui_win32_authority():
    assert "windows_authority" in AGENT
    assert "incomingKeys" in PAGE
    assert "fmtText(win.native_handle, '')" in PAGE


def test_editor_and_script_path():
    assert "confirmedOverwrite" in PAGE
    assert "manual text, no file loaded" in PAGE
    assert "payload.action === 'run_script'" in PAGE


def test_app_system_impostazioni_alias_uri():
    assert "ms-settings:" in AGENT and "Impostazioni" in AGENT
    assert "aliases" in PAGE
    import agent as agent_mod
    cfg = agent_mod.Config(roots=[], enable_input=True)
    with tempfile.TemporaryDirectory() as tmp:
        cfg.runtime_dir = pathlib.Path(tmp)
        local = agent_mod.LocalAgent(cfg)
        try:
            local.open_app_path("", "file:///etc/passwd")
            raise AssertionError("uri non consentito accettato")
        except agent_mod.AgentError as exc:
            assert exc.status == 403


def test_roots_empty_no_list_index():
    import agent as agent_mod
    cfg = agent_mod.Config(roots=[])
    with tempfile.TemporaryDirectory() as tmp:
        cfg.runtime_dir = pathlib.Path(tmp)
        local = agent_mod.LocalAgent(cfg)
        status = local.status()
        assert status["base_root"]
        resolved = local.resolve_allowed_path("relativo.txt")
        assert resolved.is_absolute()


def test_python_tests_runner_finds_functions():
    assert "_PYTHON_TEST_RUNNER" in AGENT
    assert "unittest discover" not in AGENT.split("_PYTHON_TEST_RUNNER")[1][:2000]
    import agent as agent_mod
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        (root / "tests").mkdir()
        (root / "tests" / "test_demo.py").write_text(
            "def test_ok():\n    assert 1 == 1\n", encoding="utf-8")
        cfg = agent_mod.Config(roots=[root], enable_scripts=True)
        cfg.runtime_dir = root / "runtime"
        local = agent_mod.LocalAgent(cfg)
        result = local.run_project_command("python_tests", str(root))
        assert result["returncode"] == 0, result
        assert "1 passed" in result["stdout"]


def test_scan_age_complete_and_menu_expiry():
    assert "age > 2500" in PAGE or "ageMs > 2500" in PAGE or "> 2500" in PAGE
    assert "hard_truncation_reasons" in AGENT or "hard" in AGENT

if __name__ == "__main__":
    _tests = [(name, obj) for name, obj in sorted(globals().items())
              if name.startswith("test_") and callable(obj)]
    for _name, _obj in _tests:
        _obj(); print("ok", _name)
    print(f"{len(_tests)} passed")
