#!/usr/bin/env python3
"""Audit tecnico one-click v48: backend con fake agent (no Windows).

Verifica: job async id/stato/progresso/cancel/dedup, ogni check
isolato con timeout, report PASS/FAIL JSON+MD scaricabile, zero
input/chat/scritture/export reale, nessun leak (clipboard, valori
Edit, preview_id, frame) nel report.
"""
import json
import pathlib
import sys
import tempfile
import time
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import muse_agent_audit as audit  # noqa: E402

CLIPBOARD_SECRET = "segreto-clipboard-non-deve-uscire"
EDIT_VALUE = "testo-chat-non-deve-uscire"
PREVIEW_ID = "preview-id-segreto"


class FakeAudioMeter:
    def read(self, force=False):
        return {"supported": True, "available": True, "peak": 0.25,
                "level_percent": 25, "peak_dbfs": -12.0, "muted": False,
                "volume_percent": 50, "channels": 2, "source": "wasapi",
                "device_name": "Altoparlanti (Realtek)",
                "device_state_label": "attivo", "stale": False,
                "cached": False, "age_ms": 10, "error_code": None,
                "reason": None, "metadata_ok": True}


class FakeAgent(audit.AuditMixin):
    """Superficie LocalAgent usata dall'audit, tutta in memoria."""

    def __init__(self, root):
        self.root = pathlib.Path(root)
        self.config = types.SimpleNamespace(
            roots=[self.root], monitor="1", enable_input=True,
            enable_write=True, enable_scripts=True,
            enable_clipboard=True)
        self.audio_meter = FakeAudioMeter()
        self.pressed_buttons = set()
        self.pressed_keys = set()
        self.last_input_at = 1000.0
        self._export_previews = {}
        self.forbidden_calls = []
        self.slow_search = False
        self.ui_tree_error = False
        self.broken_counts = False
        self.no_start = False
        self.no_edit = False
        self.armed = False
        self.selftest = {"available": True, "status": "pass",
                         "ok": True, "terminal": True, "running": False,
                         "stale": False, "steps_total": 9,
                         "steps_passed": 9, "steps_failed": 0,
                         "current_step": None,
                         "report_dir": str(self.root / "selftest"),
                         "report_json": str(self.root / "report.json"),
                         "summary": "Self-test PASS"}

    # -- metodi vietati: se l'audit li chiama, il test lo vede --------
    def __getattr__(self, name):
        if name in audit.FORBIDDEN_AGENT_METHODS:
            def forbidden(*args, **kwargs):
                self.forbidden_calls.append(name)
                raise AssertionError(f"audit ha chiamato {name}")
            return forbidden
        raise AttributeError(name)

    # -- superficie read-only ------------------------------------------
    def physical_input_state(self):
        return {"physical_armed": self.armed, "input_enabled": True,
                "physical_default": "semantic-api", "mouse_restore": True,
                "physical_expires_in_seconds": 60 if self.armed else 0}

    def direct_state(self):
        return {"primary_mode": "direct-invisible",
                "hud_default": "closed-recovery-only",
                "hud_primary": False, "physical_recovery_only": False, "ui_single_control_dot_top_right": True, "ui_control_menu_compact": True, "ui_panel_max_width_px": 420, "ui_json_collapsed": True, "ui_fixed_labels_at_rest": False, "error_popup_min_ms": 10000, "hud_above_semantic_overlay": True,
                "direct_mouse_used": False,
                "direct_keyboard_used": False, "start_strategies": ["uia-toggle", "uia-expand", "uia-legacy", "uia-invoke", "syscommand-sc-tasklist-progman-wsmm", "syscommand-sc-tasklist-progman-wsmk", "syscommand-sc-tasklist-progman", "postmessage-tray-child", "syscommand-sc-tasklist-tray-wsmm", "syscommand-sc-tasklist-tray", "win-key-postmessage-progman", "ctrl-esc-postmessage-progman", "keyboard-sendinput-lwin", "keyboard-sendinput-ctrl-esc"], "start_keyboard_only_sendinput": True, "start_sc_lparams": ["WSMM", "WSMK", "0"], "start_detector": "foreground+cloaked+uia-toggle-state", "start_targeted_search": True, "dropdown_targeted_search": True, "targeted_near_margin_px": 32, "touch_pointer_fallback": False, "touch_normal_path": False, "touch_shell_forbidden": True, "pen_normal_path": False, "cursor_restore_on_promotion": True, "touch_cursor_verified": True, "sc_tasklist_target": "Progman", "dropdown_pattern_order": ["expand", "toggle", "legacy", "invoke", "select"], "dropdown_effect_verified": True, "start_effect_verified": True, "start_wait_ms": 800, "direct_deadline_ms": 18000, "direct_client_timeout_ms": 25000, "direct_progress": True, "targeted_search_cache": True, "audit_scan_budget_ms": 4500, "direct_toast": True, "direct_diagnostics": True, "direct_toast": True, "last_direct": None, "direct_target": None, "command_bar_outside_hud": True, "command_structured_json_dom": True, "command_suggest_templates": True, "command_dry_run": True, "command_idempotency": True, "command_undo_write": True, "command_honest_verification": True, "command_launch_catalog_entry_verified": True, "command_launch_candidates_on_error": True, "command_launch_verify_default_timeout_ms": 20000, "command_launch_verify_existing_window": True, "command_launch_verify_process_title_match": True, "command_launch_slow_or_tray_declared": True, "macro_launch_recheck": True, "physical_consent_request": True, "physical_consent_user_approval": True, "physical_consent_dom_json": True, "physical_consent_target_lock": True, "physical_consent_no_expiry": True,
            "physical_startup_armed": True,
            "physical_disarmable_by_user": True, "physical_consent_cursor_restore": True, "physical_right_click_atomic": True, "physical_double_click_atomic": True}

    def status(self):
        return {"app": "MUSE//CONTROL", "app_version": "v48",
                "contract_version": 48, "build_hash": "abc123",
                "disk_mismatch": False, "restart_required": False,
                "system": "Windows", "platform": "Windows-11",
                "monitor": "1", "selected_monitor": "1",
                "base_root": str(self.root), "roots": [str(self.root)],
                "input_enabled": True, "write_enabled": True,
                "scripts_enabled": True, "clipboard_enabled": True,
                "supported_actions": ["audit_start", "direct_click", "direct_drag", "direct_scroll", "direct_type", "direct_key", "command", "macro", "command_catalog", "request_physical_input", "decide_physical_input"], "primary_mode": "direct-invisible"}

    def _elements(self):
        elements = [
            {"id": "e-start", "name": "Start", "display_name": "Start",
             "role": "Button", "automation_id": "StartButton",
             "source": "shell", "native_handle": 111,
             "x": 10, "y": 1040, "width": 48, "height": 40,
             "enabled": True, "patterns": ["Invoke"]},
            {"id": "e-restart", "name": "Riavvia", "role": "Button",
             "automation_id": "RestartButton", "source": "shell",
             "native_handle": 112, "x": 100, "y": 100,
             "width": 80, "height": 30, "enabled": True,
             "patterns": ["Invoke"]},
            {"id": "e-desk", "name": "file.txt", "role": "ListItem",
             "automation_id": "", "source": "desktop-list",
             "native_handle": 113, "x": 20, "y": 20,
             "width": 80, "height": 80, "enabled": True, "patterns": []},
        ]
        if not self.no_edit:
            elements.append(
                {"id": "e-edit", "name": "Documento", "role": "Edit",
                 "automation_id": "doc", "source": "foreground",
                 "native_handle": 222, "x": 300, "y": 300,
                 "width": 400, "height": 30, "enabled": True,
                 "editable": True, "password": False,
                 "value": EDIT_VALUE, "patterns": ["Value"]})
        if self.no_start:
            elements = [e for e in elements if e["id"] != "e-start"]
        return elements

    def ui_tree(self, force=False):
        if self.ui_tree_error:
            raise RuntimeError("worker UIA morto")
        elements = self._elements()
        shown = len(elements)
        duplicates, self_excluded, desktop_omitted = 2, 3, 1
        omitted = duplicates + self_excluded + desktop_omitted
        raw = shown + omitted + (5 if self.broken_counts else 0)
        desktop = self.desktop_files()
        return {
            "supported": True, "complete": True, "scan_complete": True,
            "stale": False, "truncated": False, "error": None,
            "source": "worker", "scan_schema": 48,
            "elements": elements,
            "windows": [
                {"title": "Documento - Blocco note",
                 "process_name": "notepad.exe", "native_handle": 222,
                 "window_key": "222", "x": 200, "y": 200,
                 "width": 800, "height": 600, "external": True,
                 "movable": True, "foreground": True},
                {"title": "MUSE//CONTROL", "process_name": "brave.exe",
                 "native_handle": 999, "window_key": "999",
                 "x": 0, "y": 0, "width": 900, "height": 700,
                 "external": False, "movable": False,
                 "foreground": False},
            ],
            "raw_count": raw, "emitted_raw_count": shown + duplicates
            + self_excluded, "shown": shown, "element_count": shown,
            "presented_count": shown, "omitted": omitted,
            "omitted_total": omitted, "total": raw, "known_total": raw,
            "duplicates_removed": duplicates,
            "self_excluded": self_excluded,
            "desktop_list_shown": 1,
            "desktop_list_omitted": desktop_omitted,
            "desktop_list_total": 1 + desktop_omitted,
            "desktop_files": desktop,
            "desktop_files_total": len(desktop),
            "desktop_files_shown": len(desktop),
            "desktop_files_omitted": 0,
            "desktop_total": len(desktop),
            "desktop_shown": len(desktop), "desktop_omitted": 0,
            "diagnostics": {"by_source": {"shell": 2, "desktop-list": 1,
                                          "foreground": shown - 3},
                            "presented": shown},
        }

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
    def _is_start_candidate(name, automation_id, source=""):
        aid = "".join(c for c in str(automation_id).lower()
                      if c.isalnum())
        if aid in ("start", "startbutton") or (
                aid.endswith("startbutton") and "restart" not in aid):
            return True
        return str(name).strip().lower() in ("start", "avvio") and \
            str(source) in ("", "shell", "taskbar")

    @staticmethod
    def _keyboard_target_forbidden(identity):
        title = str(identity.get("title") or "").lower()
        if "muse//control" in title:
            return "finestra MUSE//CONTROL vietata"
        if "chat" in title:
            return "chat vietata"
        return ""

    def _find_semantic_element(self, name, role, automation_id="",
                               element_id="", native_handle=0):
        for item in self._elements():
            if element_id and item["id"] == element_id:
                return item
        return None

    def desktop_files(self):
        return [
            {"name": "a.txt", "label": "a.txt (Desktop)", "path": str(
                self.root / "Desktop" / "a.txt"), "is_dir": False,
                "duplicate_name": True, "name_count": 2},
            {"name": "a.txt", "label": "a.txt (OneDrive/Desktop)",
             "path": str(self.root / "OneDrive" / "Desktop" / "a.txt"),
             "is_dir": False, "duplicate_name": True, "name_count": 2},
            {"name": "b.txt", "label": "b.txt", "path": str(
                self.root / "Desktop" / "b.txt"), "is_dir": False,
             "duplicate_name": False, "name_count": 1},
        ]

    def list_windows(self):
        return self.ui_tree()["windows"]

    def capture_capabilities(self):
        return {"engine": "dxgi-desktop-duplication",
                "engine_label": "DXGI", "wgc_available": True,
                "wgc_active": False, "fallback_used": False,
                "fps": 30, "latency_ms": 12}

    def capture_frame(self, monitor=None):
        data = b"\xff\xd8" + b"\x00" * 2048 + b"\xff\xd9"
        return data, {"capture_engine": "dxgi-desktop-duplication",
                      "engine_label": "DXGI", "dxgi_active": True,
                      "fallback_used": False, "fallback_reason": None,
                      "width": 1920, "height": 1080, "latency_ms": 9.5,
                      "fps": 30, "frame_cached": False,
                      "frame_age_ms": 40,
                      "monitor_bounds": {"left": 0, "top": 0,
                                         "width": 1920, "height": 1080},
                      "crop_enabled": False}

    def list_monitors_action(self, refresh=True):
        return {"monitors": self.available_monitors(),
                "selected_monitor": "1"}

    def available_monitors(self, refresh=False):
        return [
            {"number": 1, "value": "1", "label": "Monitor 1",
             "primary": True, "left": 0, "top": 0,
             "width": 1920, "height": 1080},
            {"number": 2, "value": "2", "label": "Monitor 2",
             "primary": False, "left": 1920, "top": 0,
             "width": 1920, "height": 1080},
        ]

    @staticmethod
    def normalize_monitor(monitor):
        value = str(monitor or "primary").strip().lower()
        return value if value in ("all", "primary") else value

    def monitor_bounds(self, monitor=None):
        selected = self.normalize_monitor(monitor)
        if selected == "all":
            return {"left": 0, "top": 0, "width": 3840, "height": 1080}
        for item in self.available_monitors():
            if str(item["number"]) == selected or (
                    selected == "primary" and item["primary"]):
                return {k: item[k] for k in
                        ("left", "top", "width", "height")}
        raise ValueError("monitor ignoto")

    @staticmethod
    def search_apps(apps, query):
        needle = str(query).lower()
        ranked = []
        for app in apps:
            name = str(app.get("name") or "").lower()
            path = str(app.get("path") or "").lower()
            if name == needle:
                rank = 0
            elif name.startswith(needle):
                rank = 1
            elif needle in name:
                rank = 2
            elif needle in path:
                rank = 3
            else:
                continue
            ranked.append((rank, name, app))
        return [app for _r, _n, app in sorted(ranked)]

    def app_catalog(self, refresh=False, query=""):
        apps = [{"name": "Blocco note", "path": "C:/Windows/notepad.exe"},
                {"name": "Calcolatrice", "path": "C:/Apps/calc.exe"}]
        shown = self.search_apps(apps, query) if query else apps
        return {"apps": shown, "query": query, "total": len(apps),
                "raw_total": len(apps) + 1, "shown": len(shown),
                "total_matches": len(shown), "duplicates_removed": 1,
                "counts_consistent": True, "sources_complete": True,
                "sources": {"start_menu": 2}, "cache_age_ms": 5}

    def project_snapshot(self, raw_path):
        tree = [{"path": "a.txt"}, {"path": "b.txt"}]
        return {"tree": tree, "shown": 2, "total": 2, "omitted": 0,
                "complete": True, "truncated": False,
                "truncated_reason": "", "files": 2, "dirs": 0,
                "scanned": 2, "tree_total": 2, "git": {}}

    def search_text(self, raw_path, query):
        if self.slow_search:
            time.sleep(5)
        return {"matches": [], "shown": 0, "total": 0, "omitted": 0,
                "complete": True, "truncated": False,
                "truncated_reason": "", "scanned": 2}

    def clipboard(self, operation, text=""):
        assert operation == "get", "audit non deve scrivere clipboard"
        return {"operation": "get", "clipboard": CLIPBOARD_SECRET,
                "has_text": True, "empty": False,
                "total_chars": len(CLIPBOARD_SECRET),
                "shown_chars": len(CLIPBOARD_SECRET),
                "omitted_chars": 0, "cap_chars": 100000,
                "truncated": False, "complete": True,
                "encoding": "utf-8-base64"}

    def list_jobs(self):
        return {"total": 1, "shown": 1, "omitted": 0, "complete": True,
                "jobs": [{"job_id": "job-1", "running": False,
                          "returncode": 0, "terminal_state": "completed"}]}

    def job_status(self, job_id, offset=0):
        return {"job_id": job_id, "running": False, "complete": True,
                "terminal_state": "completed", "returncode": 0}

    def resolve_allowed_path(self, raw_path, write=False):
        text = str(raw_path)
        if write and ("System32" in text or text.startswith("/etc")):
            raise PermissionError("scrittura bloccata in cartella "
                                  "di sistema (lettura consentita)")
        if write and len(text) > 1 and text[1] == ":" and \
                text[2:3] not in ("\\", "/"):
            raise ValueError("path drive-relative ambiguo rifiutato")
        return pathlib.Path(text)

    def _plan_export_path(self, requested, preset):
        target = pathlib.Path(requested)
        renamed = False
        if target.exists():
            target = target.with_name(target.stem + "-2" + target.suffix)
            renamed = True
        return target, renamed

    def media_action(self, payload):
        assert payload.get("preview") and payload.get("dry_run"), \
            "export audit deve essere preview dry-run"
        planned, renamed = self._plan_export_path(
            payload["save_path"], payload.get("preset", ""))
        self._export_previews[PREVIEW_ID] = {
            "destination_path": str(planned)}
        return {"preview": True, "dry_run": True, "written": False,
                "saved_path": None, "would_overwrite": False,
                "overwritten": False,
                "planned_destination": str(planned),
                "destination_path": str(planned),
                "destination_is_absolute": True,
                "renamed_due_to_existing": renamed,
                "preview_id": PREVIEW_ID,
                "preview_image_base64": "QUJDREVGRw==",
                "image_bytes": 12345, "image_sha256": "f" * 64}

    def selftest_status(self, report_dir=""):
        return dict(self.selftest)


def check_map(report):
    return {c["id"]: c for c in report["checks"]}


def wait_terminal(agent, job_id, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = agent.audit_status(job_id)
        if status["status"] not in ("queued", "running"):
            return status
        time.sleep(0.02)
    raise AssertionError("audit non terminato in tempo")


def test_full_audit_pass_no_leak_no_side_effects():
    with tempfile.TemporaryDirectory() as tmp:
        agent = FakeAgent(tmp)
        report = agent.audit_run_sync()
        assert report["verdict"] == "PASS", json.dumps(
            [(c["id"], c["status"], c["summary"])
             for c in report["checks"]], ensure_ascii=False)
        assert report["progress"] == {
            **report["progress"], "completed": len(audit.CHECK_IDS),
            "total": len(audit.CHECK_IDS), "percent": 100.0,
            "current_check": None}
        checks = check_map(report)
        assert set(checks) == set(audit.CHECK_IDS)
        for required in ("uia_scan", "uia_counts",
                         "self_scan_exclusion", "desktop_counts",
                         "windows_porta_qui", "start_resolve",
                         "edit_resolve_no_leak", "capture_dxgi",
                         "monitor_switch_dry_run", "wasapi_audio",
                         "workspace_snapshot", "workspace_search",
                         "clipboard_readonly", "jobs_readonly",
                         "policy_dry_run", "export_dry_run",
                         "selftest_report"):
            assert checks[required]["status"] == "pass", (
                required, checks[required])
        assert agent.forbidden_calls == []
        assert report["forbidden_invoked"] == []
        assert not (pathlib.Path(tmp) / "exports"
                    / "muse-audit-dry-run.jpg").exists()
        assert agent._export_previews == {}, "preview non rimossa"
        blob = json.dumps(report, ensure_ascii=False)
        for secret in (CLIPBOARD_SECRET, EDIT_VALUE, PREVIEW_ID,
                       "QUJDREVGRw=="):
            assert secret not in blob, secret
        # Report scaricabili JSON + MD
        job_id = report["job_id"]
        json_report = agent.audit_report(job_id, "json")
        assert json_report["filename"].endswith(".json")
        assert "attachment" in json_report["content_disposition"]
        assert json.loads(json_report["content"])["verdict"] == "PASS"
        md_report = agent.audit_report(job_id, "md")
        assert md_report["filename"].endswith(".md")
        assert "# Audit tecnico" in md_report["content"]
        assert "**PASS**" in md_report["content"]
        assert CLIPBOARD_SECRET not in md_report["content"]


def test_async_progress_dedup_and_cancel():
    with tempfile.TemporaryDirectory() as tmp:
        agent = FakeAgent(tmp)
        agent.slow_search = True
        started = agent.audit_start(
            {"timeouts": {"workspace_search": 30}})
        job_id = started["job_id"]
        assert started["status"] in ("queued", "running")
        again = agent.audit_start()
        assert again["job_id"] == job_id and again["deduplicated"]
        # Attendi che arrivi al check lento, poi cancella.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            status = agent.audit_status(job_id)
            if status["progress"]["current_check"] == "workspace_search":
                break
            time.sleep(0.02)
        assert status["progress"]["completed"] > 0
        cancelled = agent.audit_cancel(job_id)
        assert cancelled["cancel_requested"] is True
        final = wait_terminal(agent, job_id, timeout=5)
        assert final["status"] == "cancelled"
        assert final["verdict"] == "CANCELLED"
        assert final["counts"]["skip"] >= 1
        # Cancel idempotente su job finito e su id ignoto.
        assert agent.audit_cancel(job_id)["status"] == "cancelled"
        missing = agent.audit_cancel("audit-inesistente")
        assert missing["found"] is False
        assert missing["status_code"] == 404
        assert agent.audit_status("audit-inesistente")["found"] is False


def test_check_timeout_isolated():
    with tempfile.TemporaryDirectory() as tmp:
        agent = FakeAgent(tmp)
        agent.slow_search = True
        started_at = time.monotonic()
        report = agent.audit_run_sync(
            {"timeouts": {"workspace_search": 0.2}})
        elapsed = time.monotonic() - started_at
        assert elapsed < 4, f"timeout check non isolato: {elapsed:.1f}s"
        checks = check_map(report)
        assert checks["workspace_search"]["status"] == "fail"
        assert checks["workspace_search"]["details"]["reason"] == \
            "check_timeout"
        # I check successivi girano comunque.
        assert checks["clipboard_readonly"]["status"] == "pass"
        assert checks["no_side_effects"]["status"] == "pass"
        assert report["verdict"] == "FAIL"


def test_failure_isolation_and_invariants():
    with tempfile.TemporaryDirectory() as tmp:
        agent = FakeAgent(tmp)
        agent.broken_counts = True
        report = agent.audit_run_sync()
        checks = check_map(report)
        assert checks["uia_counts"]["status"] == "fail"
        assert "invarianti" in checks["uia_counts"]["summary"].lower()
        assert checks["capture_dxgi"]["status"] == "pass"
        assert report["verdict"] == "FAIL"
    with tempfile.TemporaryDirectory() as tmp:
        agent = FakeAgent(tmp)
        agent.ui_tree_error = True
        report = agent.audit_run_sync()
        checks = check_map(report)
        # ui_tree giu': dipendenti SKIP dichiarati, resto eseguito.
        assert checks["uia_scan"]["status"] == "skip"
        assert checks["start_resolve"]["status"] == "skip"
        assert checks["wasapi_audio"]["status"] == "pass"
        assert checks["export_dry_run"]["status"] == "pass"
        assert report["verdict"] == "PASS"  # skip != fail, dichiarato
        assert report["counts"]["skip"] >= 4


def test_missing_start_edit_clipboard_selftest_states():
    with tempfile.TemporaryDirectory() as tmp:
        agent = FakeAgent(tmp)
        agent.no_start = True
        agent.no_edit = True
        agent.config.enable_clipboard = False
        agent.selftest = {"available": False, "status": "absent",
                          "ok": None, "terminal": False,
                          "running": False, "stale": False,
                          "steps_total": 0, "steps_passed": 0,
                          "steps_failed": 0, "current_step": None,
                          "searched_dirs": [tmp],
                          "summary": "nessun report"}
        # status() del fake dichiara clipboard_enabled True: allinea.
        original_status = agent.status
        agent.status = lambda: {**original_status(),
                                "clipboard_enabled": False}
        report = agent.audit_run_sync()
        checks = check_map(report)
        assert checks["start_resolve"]["status"] == "fail"
        assert checks["edit_resolve_no_leak"]["status"] == "skip"
        assert checks["clipboard_readonly"]["status"] == "skip"
        assert checks["selftest_report"]["status"] == "warn"
        assert report["verdict"] == "FAIL"


def test_armed_warns_and_catalog_and_bad_options():
    with tempfile.TemporaryDirectory() as tmp:
        agent = FakeAgent(tmp)
        agent.armed = True
        report = agent.audit_run_sync({"checks": ["safety_no_input",
                                                 "no_side_effects"]})
        checks = check_map(report)
        assert checks["safety_no_input"]["status"] == "warn"
        assert report["verdict"] == "PASS"
        catalog = agent.audit_catalog()
        assert catalog["total"] == len(audit.CHECK_IDS)
        assert {c["id"] for c in catalog["checks"]} == \
            set(audit.CHECK_IDS)
        for bad in ({"checks": ["inesistente"]}, {"checks": []},
                    {"timeouts": []}):
            try:
                agent.audit_start(bad)
                raise AssertionError(f"opzioni invalide accettate: {bad}")
            except ValueError:
                pass
        try:
            agent.audit_report(report["job_id"], "pdf")
            raise AssertionError("formato pdf accettato")
        except ValueError:
            pass


if __name__ == "__main__":
    test_full_audit_pass_no_leak_no_side_effects()
    test_async_progress_dedup_and_cancel()
    test_check_timeout_isolated()
    test_failure_isolation_and_invariants()
    test_missing_start_edit_clipboard_selftest_states()
    test_armed_warns_and_catalog_and_bad_options()
    print("test_v48_audit: OK")
