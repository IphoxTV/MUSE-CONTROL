#!/usr/bin/env python3
"""v49 fronte audit/scan/start/workspace + discrepanze UI.

Fixture dal report reale 2026-12-13T18-09-31 (14 pass, 4 fail,
3 warn): scan budget:shell/foreground con 122 elementi
(foreground 75, shell 27, desktop-list 15, window 4, focused 1),
Start su due monitor con selezionato 1 bounds left=1920 top=-156,
snapshot/search su default muse-control-v47 inesistente.
UI: Desktop file 0/14 altro monitor ma UIA 15/15, controlli
0/132 omessi, Porta qui Netflix duplicato, Program Manager
disabilitato.
"""
from __future__ import annotations

import pathlib
import sys
import tempfile
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import muse_agent_audit as audit  # noqa: E402
import muse_uia  # noqa: E402

PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
WORKER = (ROOT / "src" / "muse_uia_worker.ps1").read_text(
    encoding="utf-8")


def _el(eid, name, role, source, x, y, width=80, height=30, **extra):
    item = {"id": eid, "name": name, "display_name": name,
            "role": role, "automation_id": "", "source": source,
            "native_handle": 0, "x": x, "y": y, "width": width,
            "height": height, "enabled": True, "patterns": []}
    item.update(extra)
    return item


class RealFixtureAgent(audit.AuditMixin):
    """Report reale: numeri/bounds copiati, nessun Windows vero."""

    def __init__(self, root):
        self.root = pathlib.Path(root)
        self.config = types.SimpleNamespace(
            roots=[self.root], monitor="1", enable_input=True,
            enable_write=True, enable_scripts=True,
            enable_clipboard=True)
        self.pressed_buttons = set()
        self.pressed_keys = set()
        self.snapshot_roots = []
        self.search_roots = []
        self.thin_scan = False
        self.hard_reason = None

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
        return {"app": "MUSE//CONTROL", "app_version": "v48",
                "contract_version": "v48.1", "build_hash": "859592b1",
                "disk_mismatch": False, "restart_required": False,
                "system": "Windows", "monitor": "1",
                "selected_monitor": "1",
                "base_root": str(self.root),
                "roots": [str(self.root)],
                "input_enabled": True, "write_enabled": True,
                "scripts_enabled": True, "clipboard_enabled": True,
                "supported_actions": ["audit_start", "direct_click", "direct_drag", "direct_scroll", "direct_type", "direct_key", "command", "macro", "command_catalog"], "primary_mode": "direct-invisible"}

    def monitor_bounds(self, monitor=None):
        if str(monitor) == "1":
            return {"left": 1920, "top": -156,
                    "width": 1920, "height": 1080}
        return {"left": 0, "top": 0, "width": 1920, "height": 1080}

    @staticmethod
    def _is_start_candidate(name, automation_id, source=""):
        aid = "".join(c for c in str(automation_id).lower()
                      if c.isalnum())
        return aid == "startbutton" or (
            str(name).strip().lower() in ("start", "avvio")
            and str(source) in ("", "shell", "taskbar"))

    @staticmethod
    def _filter_self_elements(elements, windows=None, **kwargs):
        kept, excluded = [], 0
        for item in elements:
            if item.get("is_control_window") or "muse//control" in str(
                    item.get("name") or "").lower():
                excluded += 1
            else:
                kept.append(item)
        return kept, excluded

    @staticmethod
    def _keyboard_target_forbidden(identity):
        title = str(identity.get("title") or "").lower()
        if "muse//control" in title or "chat" in title:
            return "target vietato"
        return ""

    def _find_semantic_element(self, name, role, automation_id="",
                               element_id="", native_handle=0):
        for item in self._elements():
            if element_id and item["id"] == element_id:
                return item
        return None

    def _elements(self):
        if self.thin_scan:
            return [
                _el("s1", "Start", "Button", "shell", 2682, 868,
                    45, 52, automation_id="StartButton",
                    owner_monitor=1),
                _el("f1", "Documento", "Edit", "foreground",
                    2200, 100, 300, 30, automation_id="doc"),
            ]
        elements = []
        # foreground 75 (primo = Edit risolvibile)
        elements.append(_el(
            "fg-edit", "Documento", "Edit", "foreground",
            2200, 100, 400, 30, automation_id="doc",
            editable=True, patterns=["Value"]))
        for i in range(74):
            elements.append(_el(
                f"fg-{i}", f"Controllo {i}", "Button", "foreground",
                2000 + (i % 10) * 90, 200 + (i // 10) * 40))
        # shell 27: Start esatti del report + riempimento taskbar
        elements.append(_el(
            "42.66254.4.23", "Start", "Button", "shell",
            762, 1024, 45, 52, automation_id="StartButton",
            owner_monitor=0, patterns=["Toggle"]))
        elements.append(_el(
            "42.66272.4.2", "Start", "Button", "shell",
            2682, 868, 45, 52, automation_id="StartButton",
            owner_monitor=1, patterns=["Toggle"]))
        for i in range(25):
            elements.append(_el(
                f"sh-{i}", f"Taskbar {i}", "Button", "shell",
                2000 + i * 50, 880, 45, 45, owner_monitor=1))
        # desktop-list 15 grezzi = 14 icone + contenitore
        elements.append(_el(
            "desk-list", "Desktop", "List", "desktop-list",
            1920, -156, 1920, 1080, class_name="SysListView32",
            owner_monitor=1))
        for i in range(14):
            elements.append(_el(
                f"desk-{i}", f"file-{i}.txt", "ListItem",
                "desktop-list", 1960, -100 + i * 60, 80, 50,
                owner_monitor=1))
        for i in range(4):
            elements.append(_el(
                f"win-{i}", f"Finestra {i}", "Window", "window",
                2100 + i * 100, 0, 90, 30))
        elements.append(_el(
            "focused", "Documento", "Edit", "focused",
            2200, 100, 400, 30, automation_id="doc"))
        assert len(elements) == 122, len(elements)
        return elements

    def desktop_files(self):
        return [{"name": f"file-{i}.txt",
                 "label": f"file-{i}.txt",
                 "path": str(self.root / "Desktop"
                             / f"file-{i}.txt"),
                 "duplicate_name": False, "name_count": 1}
                for i in range(14)]

    def ui_tree(self, force=False):
        elements = self._elements()
        shown = len(elements)
        by_source = {}
        for item in elements:
            by_source[item["source"]] = \
                by_source.get(item["source"], 0) + 1
        desktop = self.desktop_files()
        reason = self.hard_reason or "budget:shell, budget:foreground"
        return {
            "supported": True, "complete": False,
            "scan_complete": False, "stale": False,
            "truncated": True, "empty_scan": False,
            "incomplete_reason": reason,
            "hard_truncation_reasons": [
                part.strip() for part in reason.split(",")],
            "error": None, "error_kind": None, "source": "worker",
            "scan_schema": 48, "elements": elements,
            "windows": [
                {"title": "Netflix", "process_name": "netflix.exe",
                 "class_name": "ApplicationFrameWindow",
                 "native_handle": 501, "window_key": "hwnd:501",
                 "x": 200, "y": 100, "width": 1200, "height": 800,
                 "external": True, "movable": True,
                 "foreground": False},
                {"title": "Netflix", "process_name": "netflix.exe",
                 "class_name": "ApplicationFrameWindow",
                 "native_handle": 502, "window_key": "hwnd:502",
                 "x": 200, "y": 100, "width": 1200, "height": 800,
                 "external": True, "movable": True,
                 "foreground": False},
                {"title": "Program Manager",
                 "process_name": "explorer.exe",
                 "class_name": "Progman", "native_handle": 503,
                 "window_key": "hwnd:503", "x": 1920, "y": -156,
                 "width": 1920, "height": 1080, "external": True,
                 "movable": False, "is_shell": True,
                 "movable_reason": "Desktop (Program Manager): "
                                   "superficie shell",
                 "foreground": False},
                {"title": "Documento - Blocco note",
                 "process_name": "notepad.exe",
                 "class_name": "Notepad", "native_handle": 504,
                 "window_key": "hwnd:504", "x": 100, "y": 100,
                 "width": 800, "height": 600, "external": True,
                 "movable": True, "foreground": True},
                {"title": "MUSE//CONTROL", "process_name": "brave.exe",
                 "class_name": "Chrome_WidgetWin_1",
                 "native_handle": 999, "window_key": "hwnd:999",
                 "x": 1920, "y": -156, "width": 1200,
                 "height": 800, "external": False, "movable": False,
                 "foreground": False},
            ],
            "raw_count": shown + 13,
            "emitted_raw_count": shown + 13,
            "shown": shown, "element_count": shown,
            "presented_count": shown, "omitted": 13,
            "omitted_total": 13, "total": shown + 13,
            "known_total": shown + 13, "duplicates_removed": 0,
            "self_excluded": 13,
            "desktop_list_shown": 14, "desktop_list_omitted": 0,
            "desktop_list_total": 14,
            "desktop_files": desktop,
            "desktop_files_total": len(desktop),
            "desktop_files_shown": len(desktop),
            "desktop_files_omitted": 0,
            "desktop_total": len(desktop),
            "desktop_shown": len(desktop), "desktop_omitted": 0,
            "diagnostics": {"by_source": by_source,
                            "presented": shown},
        }

    def project_snapshot(self, raw_path):
        self.snapshot_roots.append(str(raw_path))
        if not pathlib.Path(raw_path).is_dir():
            raise RuntimeError(
                f"Percorso progetto non esiste: {raw_path}")
        return {"tree": [{"path": "a.txt"}], "shown": 1, "total": 1,
                "omitted": 0, "complete": True, "truncated": False,
                "truncated_reason": "", "files": 1, "dirs": 0,
                "scanned": 1, "tree_total": 1, "git": {}}

    def search_text(self, raw_path, query):
        self.search_roots.append(str(raw_path))
        if not pathlib.Path(raw_path).is_dir():
            raise RuntimeError(
                f"Percorso progetto non esiste: {raw_path}")
        return {"matches": [], "shown": 0, "total": 0, "omitted": 0,
                "complete": True, "truncated": False,
                "truncated_reason": "", "scanned": 1}


def _checks(report):
    return {c["id"]: c for c in report["checks"]}


def test_real_audit_fixture_no_fail():
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        current = root / "Downloads" / "muse-control-v48" \
            / "muse-control-v48"
        current.mkdir(parents=True)
        stale = root / "Downloads" / "muse-control-v47" \
            / "muse-control-v47"
        agent = RealFixtureAgent(root)
        report = agent.audit_run_sync({
            "checks": ["uia_scan", "uia_counts",
                       "self_scan_exclusion", "desktop_counts",
                       "windows_porta_qui", "start_resolve",
                       "edit_resolve_no_leak", "workspace_snapshot",
                       "workspace_search"],
            "workspace_path": str(stale)})
        checks = _checks(report)
        # Scan ricco da budget: WARN dichiarato, mai FAIL ne' PASS finto.
        assert checks["uia_scan"]["status"] == "warn", checks["uia_scan"]
        assert checks["uia_scan"]["details"]["partial_usable"] is True
        assert checks["uia_scan"]["details"]["by_source"] == {
            "foreground": 75, "shell": 27, "desktop-list": 15,
            "window": 4, "focused": 1}
        # PASS preservati.
        for cid in ("uia_counts", "self_scan_exclusion",
                    "desktop_counts", "windows_porta_qui",
                    "edit_resolve_no_leak"):
            assert checks[cid]["status"] == "pass", (cid, checks[cid])
        # Start: scelto quello sul monitor selezionato 1.
        start = checks["start_resolve"]
        assert start["status"] == "pass", start
        assert start["details"]["selected_monitor"] == "1"
        assert start["details"]["monitor_bounds"] == {
            "left": 1920, "top": -156, "width": 1920, "height": 1080}
        assert start["details"]["resolved_start"]["bounds"] == {
            "x": 2682, "y": 868, "width": 45, "height": 52}
        assert start["details"]["candidates_other_monitors"] == 1
        # Porta qui: Netflix una volta, Program Manager escluso.
        porta = checks["windows_porta_qui"]["details"]
        assert porta["duplicates_removed"] == 1, porta
        assert porta["candidate_titles"].count("Netflix") == 1
        assert [item["title"] for item in porta["shell_excluded"]] == \
            ["Program Manager"]
        assert "Program Manager" in \
            porta["shell_excluded"][0]["reason"]
        # Desktop: icone per monitor, contenitore fuori dai conti.
        desktop = checks["desktop_counts"]["details"]
        assert desktop["desktop_list_by_owner_monitor"] == {"1": 14}
        assert desktop["tree_counts"]["desktop_list_shown"] == 14
        # Workspace: default v47 inesistente migrato alla root v48.
        for cid in ("workspace_snapshot", "workspace_search"):
            assert checks[cid]["status"] == "pass", checks[cid]
            resolution = checks[cid]["details"]["root_resolution"]
            assert resolution["migrated"] is True
            assert resolution["root"] == str(current)
        assert agent.snapshot_roots == [str(current)]
        assert agent.search_roots == [str(current)]


def test_workspace_migration_fallback_base_and_explicit_kept():
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        agent = RealFixtureAgent(root)
        stale = root / "Downloads" / "muse-control-v47" \
            / "muse-control-v47"
        report = agent.audit_run_sync({
            "checks": ["workspace_snapshot", "workspace_search"],
            "workspace_path": str(stale)})
        checks = _checks(report)
        for cid in ("workspace_snapshot", "workspace_search"):
            assert checks[cid]["status"] == "pass", checks[cid]
            assert checks[cid]["details"]["root"] == str(root)
        # Percorso esplicito non versionato inesistente: non migrato,
        # FAIL onesto (mai sostituzione silenziosa di una scelta).
        agent2 = RealFixtureAgent(root)
        missing = root / "progetto-scelto-inesistente"
        report2 = agent2.audit_run_sync({
            "checks": ["workspace_snapshot"],
            "workspace_path": str(missing)})
        assert _checks(report2)["workspace_snapshot"]["status"] == \
            "fail"
        assert agent2.snapshot_roots == [str(missing)]


def test_scan_warn_only_when_rich_budget_only():
    with tempfile.TemporaryDirectory() as tmp:
        thin = RealFixtureAgent(tmp)
        thin.thin_scan = True
        report = thin.audit_run_sync({"checks": ["uia_scan"]})
        assert _checks(report)["uia_scan"]["status"] == "fail"
        hard = RealFixtureAgent(tmp)
        hard.hard_reason = "budget:menu"
        report = hard.audit_run_sync({"checks": ["uia_scan"]})
        assert _checks(report)["uia_scan"]["status"] == "fail"


def test_soft_budget_and_desktop_counts_units():
    assert muse_uia._is_soft_truncation_reason("budget:foreground")
    assert muse_uia._is_soft_truncation_reason(
        "budget:next-foreground")
    assert muse_uia._is_soft_truncation_reason(
        "budget:shell-secondary")
    assert not muse_uia._is_soft_truncation_reason("budget:shell")
    assert "'budget:foreground'" in WORKER
    assert "'budget:shell-secondary'" in WORKER
    assert "Test-BudgetExpired $source $surface" in WORKER
    assert "desktop-list" in WORKER.split(
        "function Test-BudgetExpired")[1].split("function ")[0]
    elements = [
        _el("list", "Desktop", "List", "desktop-list", 0, 0,
            class_name="SysListView32"),
        *[_el(f"d{i}", f"f{i}", "ListItem", "desktop-list", 0, i)
          for i in range(14)],
    ]
    shown, omitted, total = muse_uia._desktop_list_counts(
        elements, {"desktop_list_shown": 15,
                   "desktop_list_total": 15,
                   "desktop_list_omitted": 0})
    assert (shown, omitted, total) == (14, 0, 14)


def test_window_identity_and_program_manager_units():
    windows = muse_uia.annotate_windows([
        {"title": "Netflix", "process_name": "netflix.exe",
         "class_name": "ApplicationFrameWindow", "native_handle": 501,
         "x": 200, "y": 100, "width": 1200, "height": 800},
        {"title": "Netflix", "process_name": "netflix.exe",
         "class_name": "ApplicationFrameWindow", "native_handle": 502,
         "x": 200, "y": 100, "width": 1200, "height": 800,
         "foreground": True},
        {"title": "Netflix", "process_name": "netflix.exe",
         "class_name": "ApplicationFrameWindow", "native_handle": 503,
         "x": 2200, "y": 100, "width": 1200, "height": 800},
        {"title": "Program Manager", "process_name": "explorer.exe",
         "class_name": "", "native_handle": 504,
         "x": 0, "y": 0, "width": 1920, "height": 1080},
    ])
    netflix = [w for w in windows if w["title"] == "Netflix"]
    assert len(netflix) == 2, windows  # duplicata fusa, disjoint no
    assert any(w.get("foreground") for w in netflix)
    program = [w for w in windows
               if w["title"] == "Program Manager"][0]
    assert program["is_shell"] is True
    assert program["is_desktop_surface"] is True
    assert program["movable"] is False
    assert "Program Manager" in program["movable_reason"]
    assert program["porta_qui_candidate"] is False


def test_page_ui_discrepancies_static():
    # Desktop per monitor da evidenza UIA, non primario assunto.
    assert "desktopUiaIcons" in PAGE
    assert "desktopOwnerMonitor" in PAGE
    assert "owner_monitor" in PAGE
    assert "SysListView32" in PAGE
    # Controlli omessi: motivo visibile + tetto render dichiarato.
    assert "SEMANTIC_RENDER_CAP = 320" in PAGE
    assert "omission reason" in PAGE
    assert "render cap ${SEMANTIC_RENDER_CAP}" in PAGE
    assert "pile overlay" in PAGE
    # Porta qui render unico + shell/Program Manager esclusi.
    assert "sameWindowIdentity" in PAGE
    assert "dedupeWindowsForRender" in PAGE
    assert "windowsDuplicatesRemovedCount" in PAGE
    assert "windowsShellExcludedCount" in PAGE
    assert "program manager|shell_traywnd" in PAGE
    # Merge finestre: handle diversi ma stessa identita' geo.
    assert "sameWindowIdentity" in PAGE


if __name__ == "__main__":
    test_real_audit_fixture_no_fail()
    test_workspace_migration_fallback_base_and_explicit_kept()
    test_scan_warn_only_when_rich_budget_only()
    test_soft_budget_and_desktop_counts_units()
    test_window_identity_and_program_manager_units()
    test_page_ui_discrepancies_static()
    print("test_v49_audit: OK")
