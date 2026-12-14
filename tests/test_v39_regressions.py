#!/usr/bin/env python3
"""Regressioni v39: batteria v38 (context_menu stale, campo UIA,
scan instabile, AltTab, Porta qui/background, editor guard,
multi-job, Git diagnosi) + audit similari packaging."""
import inspect
import pathlib
import sys
import tempfile
import threading

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import agent  # noqa: E402
from muse_workspace import git_diagnosis  # noqa: E402

PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
UIA = (ROOT / "src" / "muse_uia.py").read_text(encoding="utf-8") + (ROOT / "src" / "muse_uia_worker.ps1").read_text(encoding="utf-8-sig")
AGENT = "\n".join(
    p.read_text(encoding="utf-8")
    for p in [*sorted((ROOT / "src").glob("muse_agent_*.py")), ROOT / "src" / "agent.py"])
README = (ROOT / "README.md").read_text(encoding="utf-8")
START_BAT = (ROOT / "START.bat").read_bytes().decode("utf-8")


def make_agent(tmp, **kw):
    return agent.LocalAgent(agent.Config(
        roots=[pathlib.Path(tmp)],
        runtime_dir=pathlib.Path(tmp) / "runtime",
        token="test-token-v39-0123456789abcdefX", **kw))


def test_version_contract_visible_everywhere():
    assert agent.APP_VERSION == "v80"
    assert "v50" in PAGE and "PAGE_VERSION = 'v80'" in PAGE
    assert "MUSE//CONTROL v80" in START_BAT
    assert "3,10" in START_BAT  # Python >= 3.10 check
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp)
        local.desktop_files = lambda: []
        local.list_windows = lambda: []
        status = local.status()
        assert status["app_version"] == "v80"
        assert status["build_hash"] == agent.BUILD_HASH
        assert status["disk_mismatch"] is False
        fast = local.fast_state()
        assert fast["app_version"] == "v80"
        assert fast["restart_required"] is False
    # Niente hot-reload pagina: processo e pagina atomici.
    assert "mtime != _PAGE_MTIME" not in AGENT
    assert "disk_mismatch" in PAGE
    assert "old process" in PAGE


def test_context_menu_signature_and_dispatch():
    sig = inspect.signature(agent.LocalAgent.context_menu)
    assert list(sig.parameters) == ["self", "x", "y", "monitor", "allow_physical"]
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp, enable_input=True)
        seen = {}
        local.context_menu = lambda x, y, monitor=None, allow_physical=False: seen.update(
            x=x, y=y, monitor=monitor, allow_physical=allow_physical) or {
                "context_menu": True, "verified": True,
                "mouse_used": True, "mouse_restored": True,
                "input_mode": "physical-sendinput"}
        local.perform({"action": "set_physical_input", "armed": True,
                       "ttl_seconds": 60, "client_id": "test"})
        out = local.perform({"action": "context_menu", "x": 10,
                             "y": 20, "monitor": "1",
                             "physical_armed": True, "client_id": "test"})
        assert out["ok"] and seen == {"x": 10, "y": 20, "monitor": "1",
                                      "allow_physical": True}


def test_bind_exclusive_second_server_fails():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp)
        config = agent.Config(roots=[pathlib.Path(tmp)],
                              runtime_dir=pathlib.Path(tmp) / "rt",
                              token="test-token-v39-0123456789abcdefX", host="127.0.0.1", port=0)
        server = agent.make_server(config, local)
        try:
            port = server.server_address[1]
            config2 = agent.Config(roots=[pathlib.Path(tmp)],
                                   runtime_dir=pathlib.Path(tmp) / "rt2",
                                   token="test-token-v39-0123456789abcdefX", host="127.0.0.1", port=port)
            try:
                agent.make_server(config2, local)
                raise AssertionError("secondo bind riuscito: co-bind")
            except OSError:
                pass
        finally:
            server.server_close()


def test_semantic_selection_explicit_only():
    # Hover/focus render non selezionano; Alt+clic e clic Edit sì.
    hover = PAGE.split("function noteSemanticHover", 1)[1].split(
        "function noteSemanticHoverLeave", 1)[0]
    assert "lastSemanticTarget =" not in hover
    assert "Alt+click, resolve verified" in PAGE
    assert "click on field, focus verified" in PAGE
    assert "clearSemanticTarget('resolve in progress')" in PAGE
    assert "freshSemanticTarget" in PAGE
    assert "Explicitly choose the text source" in PAGE
    assert "wsSemanticTarget" in PAGE


def test_semantic_set_value_exact_identity():
    # Worker: source/bounds vincoli, password prima, verifica valore.
    for marker in ("set_value", "focus_verified", "value_verified",
                   "IsPassword", "sourceScopes", "expected_width"):
        assert marker in UIA, marker
    # Agent: niente primo omonimo da root; client worker preferito.
    assert "$matches.Count -gt 1" in AGENT
    assert "$target=$item; break" not in AGENT
    assert "ambiguous" in AGENT
    assert "expected_bounds" in AGENT
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp, enable_input=True)
        # Ruolo non editabile / identità assente: rifiuto dichiarato
        # (su Linux il 501 piattaforma arriva prima: entrambi onesti).
        for args in (("Campo", "Button", "", "x"),
                     ("Campo", "Edit", "", "x")):
            try:
                local.semantic_set_value(*args)
                raise AssertionError("set_value doveva rifiutare")
            except agent.AgentError:
                pass


def test_scan_signature_stable_and_backoff():
    sig_block = PAGE.split("Firma STABILE", 1)[1].split(
        "desktopFiles.map", 1)[0]
    for volatile in ("item.value", "item.help_text", "element_age_ms",
                     "carried_over", "item.depth"):
        assert volatile not in sig_block, volatile
    assert "semanticSlowStreak" in PAGE
    assert "minGap" in PAGE


def test_scan_complete_stale_ages():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp)
        local.desktop_files = lambda: []
        local.list_windows = lambda: []
        for age_key in ("data_age_ms", "scan_age_ms", "cache_age_ms"):
            out = local._present_ui_tree({
                "supported": True, "elements": [], "truncated": False,
                "complete": True, "scan_complete": True,
                age_key: 9000}, stale=False)
            assert out["complete"] is False, age_key
            assert out["incomplete_reason"], age_key


def test_alt_tab_dedicated_and_key_variants():
    assert "def alt_tab" in AGENT
    assert "win32-foreground" in AGENT
    assert "sendinput-fallback" in AGENT
    assert "{action:'alt_tab'}" in PAGE
    for variant in ("shift+alt+tab", "lalt+tab", "ralt+tab"):
        assert variant in AGENT, variant
    assert "alt_tab" in agent.SUPPORTED_ACTIONS


def test_porta_qui_background_expected_identity():
    for marker in ("expected_title", "expected_process",
                   "expected_window_key", "handle riusato",
                   "foreground_before", "minimized_after"):
        assert marker in AGENT, marker
    assert "Bring here verified" in PAGE
    assert "Minimize selected window" in PAGE
    assert "expected_title:title" in PAGE
    sig = inspect.signature(agent.LocalAgent.move_window_to_monitor)
    assert "expected_title" in sig.parameters
    sig = inspect.signature(agent.LocalAgent.background_window)
    assert "expected_title" in sig.parameters


def test_editor_guard_token_snapshot():
    assert "editorSnapshotKey" in PAGE
    assert "editorSourcePaths.join(',')" in PAGE
    assert "read-many:' + wsPath.value.trim()" in PAGE
    # Guard con force per sorgenti non manuali anche se pulite.
    assert "!['manual', 'empty'].includes(editorSource)" in PAGE


def test_multi_job_unique_ids_concurrent_fallback():
    with tempfile.TemporaryDirectory() as tmp:
        local = make_agent(tmp, enable_scripts=True)
        local.workspace_service = None  # fallback sotto test
        results, errors = [], []

        def start():
            try:
                results.append(local.start_job("job_probe", tmp))
            except Exception as exc:  # limite 4 dichiarato ok
                errors.append(exc)

        threads = [threading.Thread(target=start) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        ids = [item["job_id"] for item in results]
        assert len(ids) == len(set(ids)), ids
        assert len(ids) >= 2, (ids, errors)
        listed = local.list_jobs()
        assert listed["total"] >= len(ids)


def test_page_multi_job_map():
    for marker in ("knownJobs", "muse-control-jobs", "pollJobOnce(others[0].job_id)",
                   "runningKnown >= 4"):
        assert marker in PAGE, marker
    assert "già in esecuzione: annullalo o attendi la fine prima" not in PAGE


def test_git_diagnosis_italian_and_new_cases():
    cases = {
        "fatal: non è un repository git": "not_a_repository",
        "fatal: repository non sicuro": "dubious_ownership",
        "fatal: Unable to create '.git/index.lock': File exists":
            "index_locked",
        "fatal: this operation must be run in a work tree":
            "bare_repository",
        "fatal: accesso negato": "permission",
        "fatal: bad object HEAD": "bad_revision",
        "fatal: configurazione non valida": "corrupt_or_config",
        "fatal: percorso: non è una directory": "path_missing",
    }
    for text, code in cases.items():
        out = git_diagnosis(text, 128, "C:/repo")
        assert out["error_code"] == code, (text, out)
    # Mai non-repo inventato per errori diversi.
    assert git_diagnosis("fatal: qualcosa", 128)["is_repository"] is None
    # Fallback e comandi progetto usano il classificatore unico.
    assert AGENT.count("git_diagnosis(") >= 2


def test_packaging_allowlist_no_runtime():
    make_release = ROOT / "release" / "make_release.py"
    assert make_release.is_file(), "make_release.py assente"
    text = make_release.read_text(encoding="utf-8")
    for marker in ("MANIFEST", "runtime", "__pycache__",
                   "muse-control-", "sha256"):
        assert marker in text, marker
    assert "v80" in README


def test_windowfrompoint_prototype_real_cause():
    shell = (ROOT / "src" / "muse_agent_shell.py").read_text(encoding="utf-8")
    assert '"WindowFromPoint": (vp, [_POINT])' in shell
    assert '"WindowFromPoint": (vp, [ctypes.c_long' not in shell
    assert '"IsIconic": (ctypes.c_bool, [vp])' in shell
    assert "ctypes.windll.dwmapi.DwmGetWindowAttribute" in shell
    assert "user32.DwmGetWindowAttribute" not in shell
    assert "move_window_to_monitor(\n            hwnd, selected" in shell


def test_read_many_alignment_and_base_error():
    from muse_workspace import Workspace
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        (root / "a.txt").write_text("A", encoding="utf-8")
        (root / "b.txt").write_text("B", encoding="utf-8")
        ws = Workspace([root])
        out = ws.read_many(
            ["a.txt", "a.txt", "missing.txt", "b.txt"],
            base_path=str(root))
        assert [f["path_input"] for f in out["files"]] == [
            "a.txt", "missing.txt", "b.txt"]
        assert out["files"][1]["path_absolute"] is None
        assert out["duplicates_removed"] == 1
        bad = ws.read_many(["a.txt"], base_path=str(root / "nope"))
        assert bad["base_path"] is None and bad["base_path_error"]
        assert bad["files"][0].get("error")


def test_scan_generation_and_ttl():
    uia = (ROOT / "src" / "muse_uia.py").read_text(encoding="utf-8") + (ROOT / "src" / "muse_uia_worker.ps1").read_text(encoding="utf-8-sig")
    assert "fresh_ttl: float = 1.8" in uia
    assert "_ui_generation" in AGENT
    assert "invalidated_during_scan" in AGENT
    assert "Boolean(ui.stale)" not in PAGE.split(
        "Firma STABILE", 1)[1].split("workspaceBottom()", 1)[0]
    assert "jobStartInFlight" in PAGE
    assert "merged.foreground = false" in PAGE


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
