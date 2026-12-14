#!/usr/bin/env python3
"""v50 fronte audit/selftest backend.

Report v49 reale: 17 pass / 0 fail / 4 warn con snapshot/search
troncati su root audit ``C:\\`` (search 8 s) e selftest assente.
Qui: root audit limitato dichiarato (mai drive root/enorme),
selftest quick generato server-side quando assente/stale con
scrittura solo nella cartella report dichiarata, conteggi audit da
un'unica fonte (check terminali) per summary/report JSON/Markdown.
"""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import time
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import muse_agent_audit as audit  # noqa: E402
import muse_contract  # noqa: E402
import muse_workspace  # noqa: E402


def _make_app(root: pathlib.Path) -> pathlib.Path:
    app = root / "muse-control-v50"
    (app / "src").mkdir(parents=True)
    (app / "src" / "agent.py").write_text("# agent\n", encoding="utf-8")
    (app / "src" / "muse_agent_audit.py").write_text(
        "# audit\n", encoding="utf-8")
    (app / "README.md").write_text("app\n", encoding="utf-8")
    return app


class FixtureAgent(audit.AuditMixin):
    """Agent duck-typed: base/workspace su C:\\, app limitata vera."""

    def __init__(self, root, *, base_root="C:\\",
                 report_dir=None):
        self.root = pathlib.Path(root)
        self.app = _make_app(self.root)
        self.base_root = base_root
        self.report_dir = pathlib.Path(report_dir) if report_dir \
            else self.root / "selftest-report" / "latest"
        self.config = types.SimpleNamespace(
            roots=[pathlib.Path(base_root)], monitor="1",
            enable_input=True, enable_write=True,
            enable_scripts=True, enable_clipboard=True)
        self.pressed_buttons = set()
        self.pressed_keys = set()
        self.last_input_at = 1000.0
        self.snapshot_roots = []
        self.search_roots = []
        self.snapshot_truncated = None
        self.search_truncated = False

    def physical_input_state(self):
        return {"physical_armed": False, "input_enabled": True,
                "physical_default": "semantic-api",
                "mouse_restore": True,
                "physical_expires_in_seconds": 0}

    def direct_state(self):
        return {"primary_mode": "direct-invisible",
                "hud_default": "closed-recovery-only",
                "hud_primary": False, "physical_recovery_only": False, "ui_single_control_dot_top_right": True, "ui_control_menu_compact": True, "ui_panel_max_width_px": 420, "ui_json_collapsed": True, "ui_fixed_labels_at_rest": False, "error_popup_min_ms": 10000, "hud_above_semantic_overlay": True,
                "direct_mouse_used": False,
                "direct_keyboard_used": False, "start_strategies": ["uia-toggle", "uia-expand", "uia-legacy", "uia-invoke", "syscommand-sc-tasklist-progman-wsmm", "syscommand-sc-tasklist-progman-wsmk", "syscommand-sc-tasklist-progman", "postmessage-tray-child", "syscommand-sc-tasklist-tray-wsmm", "syscommand-sc-tasklist-tray", "win-key-postmessage-progman", "ctrl-esc-postmessage-progman", "keyboard-sendinput-lwin", "keyboard-sendinput-ctrl-esc"], "start_keyboard_only_sendinput": True, "start_sc_lparams": ["WSMM", "WSMK", "0"], "start_detector": "foreground+cloaked+uia-toggle-state", "start_targeted_search": True, "dropdown_targeted_search": True, "targeted_near_margin_px": 32, "touch_pointer_fallback": False, "touch_normal_path": False, "touch_shell_forbidden": True, "pen_normal_path": False, "cursor_restore_on_promotion": True, "touch_cursor_verified": True, "sc_tasklist_target": "Progman", "dropdown_pattern_order": ["expand", "toggle", "legacy", "invoke", "select"], "dropdown_effect_verified": True, "start_effect_verified": True, "start_wait_ms": 800, "direct_deadline_ms": 18000, "direct_client_timeout_ms": 25000, "direct_progress": True, "targeted_search_cache": True, "audit_scan_budget_ms": 4500, "direct_toast": True, "direct_diagnostics": True, "direct_target": None}

    def status(self):
        return {"app": "MUSE//CONTROL", "app_version": "v50",
                "contract_version": muse_contract.CONTRACT_VERSION,
                "build_hash": "v50test", "disk_mismatch": False,
                "restart_required": False, "system": "Windows",
                "monitor": "1", "selected_monitor": "1",
                "base_root": self.base_root,
                "roots": [self.base_root],
                "app_root": str(self.app),
                "src_dir": str(self.app / "src"),
                "input_enabled": True, "write_enabled": True,
                "scripts_enabled": True, "clipboard_enabled": True,
                "supported_actions": ["audit_start", "selftest_status", "direct_click", "direct_drag", "direct_scroll", "direct_type", "direct_key", "command", "macro", "command_catalog"], "primary_mode": "direct-invisible"}

    def project_snapshot(self, raw_path):
        self.snapshot_roots.append(str(raw_path))
        if self.snapshot_truncated == "tree_cap":
            return {"tree": ["a.txt"], "shown": 1, "total": 3,
                    "omitted": 2, "complete": False,
                    "scan_complete": True, "truncated": True,
                    "truncated_reason": "limite 160 voci albero",
                    "files": 2, "dirs": 1, "scanned": 3,
                    "tree_total": 3, "git": {}}
        if self.snapshot_truncated == "scan":
            return {"tree": ["a.txt"], "shown": 1, "total": None,
                    "omitted": None, "complete": False,
                    "scan_complete": False, "truncated": True,
                    "truncated_reason": "limite tempo",
                    "files": 2, "dirs": 1, "scanned": 3,
                    "tree_total": None, "git": {}}
        return {"tree": ["README.md", "src/"], "shown": 2,
                "total": 2, "omitted": 0, "complete": True,
                "scan_complete": True, "truncated": False,
                "truncated_reason": "", "files": 3, "dirs": 1,
                "scanned": 4, "tree_total": 2, "git": {}}

    def search_text(self, raw_path, query):
        self.search_roots.append(str(raw_path))
        if self.search_truncated:
            return {"matches": [], "shown": 0, "total": None,
                    "omitted": None, "complete": False,
                    "scan_complete": False, "truncated": True,
                    "truncated_reason": "limite tempo",
                    "scanned": 10, "elapsed_ms": 8000}
        return {"matches": [], "shown": 0, "total": 0, "omitted": 0,
                "complete": True, "scan_complete": True,
                "truncated": False, "truncated_reason": "",
                "scanned": 3, "elapsed_ms": 12}

    def selftest_status(self, report_dir=""):
        return muse_workspace.selftest_status(
            report_dir or self.report_dir)

    def selftest_quick(self, report_dir=""):
        return muse_workspace.run_selftest_quick(
            report_dir or self.report_dir, app_version="v50",
            app_root=self.app, source="audit-test")


def _checks(report):
    return {c["id"]: c for c in report["checks"]}


def test_drive_root_workspace_falls_back_to_app_root():
    with tempfile.TemporaryDirectory() as tmp:
        agent = FixtureAgent(tmp)
        report = agent.audit_run_sync({
            "checks": ["workspace_snapshot", "workspace_search"],
            "workspace_path": "C:\\"})
        checks = _checks(report)
        for cid in ("workspace_snapshot", "workspace_search"):
            assert checks[cid]["status"] == "pass", checks[cid]
            details = checks[cid]["details"]
            assert details["audit_root"] == str(agent.app), details
            assert details["root"] == str(agent.app)
            assert "drive root" in details["audit_root_reason"]
            resolution = details["root_resolution"]
            assert resolution["fallback"] is True
            assert resolution["requested_root"] == "C:\\"
            assert details["check_timeout_seconds"] == 15.0
        # Mai snapshot/search sull'intero disco.
        assert agent.snapshot_roots == [str(agent.app)]
        assert agent.search_roots == [str(agent.app)]
        catalog = {c["id"]: c for c in agent.audit_catalog()["checks"]}
        assert catalog["workspace_snapshot"]["timeout_seconds"] == 15.0
        assert catalog["workspace_search"]["timeout_seconds"] == 15.0


def test_drive_root_base_and_huge_workspace_fallback():
    with tempfile.TemporaryDirectory() as tmp:
        # Nessun workspace_path: base_root C:\ non deve diventare
        # root di snapshot/search.
        agent = FixtureAgent(tmp)
        report = agent.audit_run_sync(
            {"checks": ["workspace_snapshot", "workspace_search"]})
        assert all(c["status"] == "pass" for c in report["checks"])
        assert agent.snapshot_roots == [str(agent.app)]
        assert agent.search_roots == [str(agent.app)]
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        agent = FixtureAgent(root)
        big = root / "workspace-enorme"
        big.mkdir()
        for index in range(60):
            (big / f"file-{index}.txt").write_text(
                "x", encoding="utf-8")
        original = audit.AUDIT_ROOT_MAX_ENTRIES
        audit.AUDIT_ROOT_MAX_ENTRIES = 20
        try:
            report = agent.audit_run_sync({
                "checks": ["workspace_snapshot", "workspace_search"],
                "workspace_path": str(big)})
        finally:
            audit.AUDIT_ROOT_MAX_ENTRIES = original
        checks = _checks(report)
        for cid in ("workspace_snapshot", "workspace_search"):
            assert checks[cid]["status"] == "pass", checks[cid]
            details = checks[cid]["details"]
            assert details["audit_root"] == str(agent.app)
            assert "troppo grande" in details["audit_root_reason"]
            assert details["root_resolution"]["fallback"] is True
        assert agent.snapshot_roots == [str(agent.app)]


def test_limited_explicit_project_kept_and_truncation_honesty():
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        agent = FixtureAgent(root)
        project = root / "progetto"
        project.mkdir()
        (project / "a.txt").write_text("ciao", encoding="utf-8")
        report = agent.audit_run_sync({
            "checks": ["workspace_snapshot", "workspace_search"],
            "workspace_path": str(project)})
        checks = _checks(report)
        for cid in ("workspace_snapshot", "workspace_search"):
            assert checks[cid]["status"] == "pass", checks[cid]
            assert checks[cid]["details"]["audit_root"] == \
                str(project)
            assert checks[cid]["details"]["root_resolution"][
                "fallback"] is False
        # Cap voci albero con scan completo e omessi noti: PASS
        # dichiarato; scan/search troncati: WARN, mai PASS finto.
        agent.snapshot_truncated = "tree_cap"
        report = agent.audit_run_sync({
            "checks": ["workspace_snapshot"],
            "workspace_path": str(project)})
        assert _checks(report)["workspace_snapshot"]["status"] == \
            "pass"
        agent.snapshot_truncated = "scan"
        agent.search_truncated = True
        report = agent.audit_run_sync({
            "checks": ["workspace_snapshot", "workspace_search"],
            "workspace_path": str(project)})
        checks = _checks(report)
        assert checks["workspace_snapshot"]["status"] == "warn"
        assert checks["workspace_search"]["status"] == "warn"


def test_selftest_absent_audit_generates_quick_report():
    with tempfile.TemporaryDirectory() as tmp:
        agent = FixtureAgent(tmp)
        # Hermetic: only the declared report dir is searched, never a
        # real report left in TEMP/LOCALAPPDATA by another run.
        original = muse_workspace.selftest_report_candidates
        muse_workspace.selftest_report_candidates = (
            lambda report_dir=None: [pathlib.Path(report_dir)]
            if report_dir else [agent.report_dir])
        try:
            _selftest_absent_body(agent)
        finally:
            muse_workspace.selftest_report_candidates = original


def _selftest_absent_body(agent):
        assert agent.selftest_status()["status"] == "absent"
        report = agent.audit_run_sync({
            "checks": ["selftest_report", "no_side_effects"]})
        checks = _checks(report)
        assert checks["selftest_report"]["status"] == "pass", \
            checks["selftest_report"]
        details = checks["selftest_report"]["details"]
        assert details["generated"] is True
        assert details["previous"]["status"] == "absent"
        assert details["terminal"] is True
        assert details["mode"] == "quick"
        assert checks["no_side_effects"]["status"] == "pass"
        # Report terminale json/html/txt nella sola cartella
        # dichiarata, rileggibile da selftest_status.
        for name in ("report.json", "report.html", "report.txt"):
            assert (agent.report_dir / name).is_file(), name
        state = json.loads((agent.report_dir / "report.json")
                           .read_text(encoding="utf-8"))
        assert state["status"] == "pass" and state["terminal"] is True
        assert state["mode"] == "quick"
        assert state["safety"]["input"] is False
        assert state["safety"]["chat_input"] is False
        assert state["safety"]["apps_opened"] is False
        reread = muse_workspace.selftest_status(agent.report_dir)
        assert reread["available"] is True
        assert reread["terminal"] is True and reread["ok"] is True
        assert reread["report_html"] and reread["report_txt"]
        # Side-effects onesti nel job.
        side = report["side_effects"]
        assert side["file_writes"] is True
        assert side["selftest_report_written"] is True
        assert side["selftest_report_dir"] == str(agent.report_dir)
        assert side["physical_input"] is False
        assert side["chat_input"] is False
        assert "selftest_quick" in report["invoked_methods"]
        assert report["forbidden_invoked"] == []


def test_selftest_stale_regenerated_terminal_fail_kept():
    with tempfile.TemporaryDirectory() as tmp:
        agent = FixtureAgent(tmp)
        agent.report_dir.mkdir(parents=True)
        stale = {"status": "running", "ok": None, "mode": "quick",
                 "steps": [], "current_step": "vecchio",
                 "heartbeat_at": time.time() - 3600,
                 "report_dir": str(agent.report_dir)}
        (agent.report_dir / "report.json").write_text(
            json.dumps(stale), encoding="utf-8")
        assert agent.selftest_status()["stale"] is True
        report = agent.audit_run_sync(
            {"checks": ["selftest_report", "no_side_effects"]})
        check = _checks(report)["selftest_report"]
        assert check["status"] == "pass", check
        assert check["details"]["generated"] is True
        assert check["details"]["previous"]["stale"] is True
    with tempfile.TemporaryDirectory() as tmp:
        agent = FixtureAgent(tmp)
        agent.report_dir.mkdir(parents=True)
        failed = {"status": "fail", "ok": False, "mode": "full",
                  "steps": [{"name": "x", "exit": 1}],
                  "current_step": None,
                  "heartbeat_at": time.time(),
                  "report_dir": str(agent.report_dir)}
        payload = json.dumps(failed)
        (agent.report_dir / "report.json").write_text(
            payload, encoding="utf-8")
        report = agent.audit_run_sync(
            {"checks": ["selftest_report", "no_side_effects"]})
        check = _checks(report)["selftest_report"]
        # FAIL terminale mai mascherato rigenerando un quick PASS.
        assert check["status"] == "fail", check
        assert check["details"]["generated"] is False
        assert (agent.report_dir / "report.json").read_text(
            encoding="utf-8") == payload
        assert report["side_effects"]["file_writes"] is False


def test_workspace_quick_direct_and_contract_flag():
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        app = _make_app(root)
        report_dir = root / "report"
        original = muse_workspace.selftest_report_candidates
        muse_workspace.selftest_report_candidates = (
            lambda declared=None: [pathlib.Path(declared or report_dir)])
        try:
            absent = muse_workspace.selftest_status(report_dir)
        finally:
            muse_workspace.selftest_report_candidates = original
        assert absent["status"] == "absent"
        result = muse_workspace.run_selftest_quick(
            report_dir, app_version="v50", app_root=app,
            source="test")
        assert result["generated"] is True
        assert result["terminal"] is True and result["ok"] is True
        assert result["side_effects"]["file_writes"] is True
        assert result["side_effects"]["report_dir"] == str(report_dir)
        assert sorted(p.name for p in report_dir.iterdir()) == [
            "report.html", "report.json", "report.txt"]
    # Contratto pulsante/action: flag esplicito, tipi validati.
    muse_contract.validate_payload("selftest_status", {
        "action": "selftest_status", "generate_quick": True,
        "report_dir": "C:\\report"})
    muse_contract.validate_payload("audit_start", {
        "action": "audit_start", "workspace_path": "C:\\",
        "selftest_report_dir": "C:\\report"})


def test_counts_single_source_summary_and_reports():
    # Fixture report v49: 17 pass / 4 warn. Un campo counts stale
    # 20/1 non deve mai vincere sui check dello stesso job.
    checks = ([{"id": f"p{i}", "title": f"P{i}", "status": "pass",
                "summary": "ok", "duration_ms": 1, "details": {}}
               for i in range(17)]
              + [{"id": f"w{i}", "title": f"W{i}", "status": "warn",
                  "summary": "warn", "duration_ms": 1, "details": {}}
                 for i in range(4)])
    markdown = audit.render_audit_markdown({
        "job_id": "audit-test", "status": "pass",
        "terminal_state": "completed", "verdict": "PASS",
        "created_at": "2026-12-13T18:00:00",
        "counts": {"pass": 20, "fail": 0, "warn": 1, "skip": 0},
        "progress": {"completed": 21, "total": 21,
                     "percent": 100.0},
        "checks": checks, "side_effects": {"note": "dichiarato"}})
    assert "17 pass, 0 fail, 4 warn, 0 skip" in markdown
    assert "20 pass" not in markdown
    with tempfile.TemporaryDirectory() as tmp:
        agent = FixtureAgent(tmp)
        report = agent.audit_run_sync({
            "checks": ["workspace_snapshot", "workspace_search",
                       "selftest_report", "no_side_effects"],
            "workspace_path": "C:\\"})
        computed = {name: sum(1 for c in report["checks"]
                               if c["status"] == name)
                    for name in ("pass", "fail", "warn", "skip")}
        for name, value in computed.items():
            assert report["counts"][name] == value
            assert f"{value} {name}" in report["summary"]
        assert report["progress"]["completed"] == len(
            report["checks"])
        status = agent.audit_status(report["job_id"])
        assert status["counts"] == report["counts"]
        assert status["summary"] == report["summary"]
        json_report = agent.audit_report(report["job_id"], "json")
        parsed = json.loads(json_report["content"])
        assert parsed["counts"] == report["counts"]
        assert parsed["summary"] == report["summary"]
        md_report = agent.audit_report(report["job_id"], "md")
        assert (f"{computed['pass']} pass, {computed['fail']} fail, "
                f"{computed['warn']} warn, {computed['skip']} skip"
                in md_report["content"])


def test_real_agent_selftest_action_and_audit_root():
    import agent as agent_module
    # Hermetic report search: declared dirs only (see above).
    original = muse_workspace.selftest_report_candidates
    muse_workspace.selftest_report_candidates = (
        lambda declared=None: [pathlib.Path(declared)]
        if declared else [])
    try:
        _real_agent_body(agent_module)
    finally:
        muse_workspace.selftest_report_candidates = original


def _real_agent_body(agent_module):
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        real = agent_module.LocalAgent(agent_module.Config(
            # Roots come sul PC reale (PC intero): includono la
            # cartella app, altrimenti snapshot/search la
            # rifiuterebbero fuori dalle cartelle consentite.
            roots=[root, ROOT], runtime_dir=root / "runtime",
            token="t" * 40, enable_input=True, enable_write=True,
            enable_scripts=True, enable_clipboard=True))
        try:
            status = real.status()
            assert pathlib.Path(status["app_root"]).is_dir()
            assert (pathlib.Path(status["app_root"]) / "src"
                    / "agent.py").is_file()
            report_dir = root / "selftest"
            envelope = real.perform({
                "action": "selftest_status", "generate_quick": True,
                "report_dir": str(report_dir)})
            produced = envelope.get("result") or envelope
            assert produced["terminal"] is True, produced
            assert produced["ok"] is True, produced
            assert (report_dir / "report.json").is_file()
            assert (report_dir / "report.html").is_file()
            assert (report_dir / "report.txt").is_file()
            # Audit reale snapshot/search con workspace C:\ : root
            # limitato = cartella app, conti coerenti, PASS.
            report = real.audit_run_sync({
                "checks": ["workspace_snapshot", "workspace_search",
                           "selftest_report", "no_side_effects"],
                "workspace_path": "C:\\",
                "selftest_report_dir": str(root / "selftest-audit")})
            checks = _checks(report)
            for cid in ("workspace_snapshot", "workspace_search",
                        "selftest_report", "no_side_effects"):
                assert checks[cid]["status"] == "pass", checks[cid]
            assert checks["workspace_snapshot"]["details"][
                "audit_root"] == status["app_root"]
            assert report["side_effects"][
                "selftest_report_written"] is True
        finally:
            real.close_services()


if __name__ == "__main__":
    test_drive_root_workspace_falls_back_to_app_root()
    test_drive_root_base_and_huge_workspace_fallback()
    test_limited_explicit_project_kept_and_truncation_honesty()
    test_selftest_absent_audit_generates_quick_report()
    test_selftest_stale_regenerated_terminal_fail_kept()
    test_workspace_quick_direct_and_contract_flag()
    test_counts_single_source_summary_and_reports()
    test_real_agent_selftest_action_and_audit_root()
    print("test_v50_audit: OK")
