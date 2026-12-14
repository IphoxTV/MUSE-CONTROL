"""Regressioni v43: batteria v42 (regressione 5,8/10)."""
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
UIA = (ROOT / "src" / "muse_uia.py").read_text(encoding="utf-8") + (ROOT / "src" / "muse_uia_worker.ps1").read_text(encoding="utf-8-sig")
import agent
from muse_contract import validate_result
from muse_uia import _is_actionable, classify_window
from muse_agent_apps import AppsMixin
from muse_workspace import JobManager


def test_version():
    assert agent.APP_VERSION == "v72"
    assert "PAGE_VERSION = 'v72'" in PAGE
    assert "CONTRACT_VERSION = 'v72.1'" in PAGE
    assert "v72" in README


def test_label_state_machine_timer_unico():
    for needle in ("confirmState", "armConfirm", "disarmConfirm",
                   "renderLabels", "labelTick", "scheduleLabelTick",
                   "syncDropdownLabels", "Confirmation expired",
                   "expires in ${left} s"):
        assert needle in PAGE, needle
    assert "expires in 10:00" not in PAGE
    assert "Math.min(physicalExpiresAt, candidate)" not in PAGE
    assert "ARMED with no expiry" in PAGE


def test_scan_budget_ripartito():
    assert "Set-PhaseDeadline $budget 900 $foregroundReserve" in UIA
    assert "Set-PhaseDeadline $budget 600 100" in UIA
    assert "surfaceSliceMs" in UIA
    assert "shell = 320" in UIA and "foreground = 230" in UIA
    assert "remaining() <= 0.6" in UIA
    assert "remaining() > 1.5" in UIA


def test_edit_actionable_e_brave_ordinario():
    assert _is_actionable({"role": "Edit", "patterns": ["Value"]})
    assert _is_actionable({"role": "Document", "patterns": ["Text"]})
    assert _is_actionable({"role": "ComboBox", "editable_unknown": True})
    brave = classify_window({"title": "YouTube - Brave",
                             "process_name": "brave.exe",
                             "class_name": "Chrome_WidgetWin_1"})
    assert brave["is_brave"] and not brave["is_control_window"]
    assert brave["movable"]
    control = classify_window({"title": "MUSE//CONTROL v43",
                               "process_name": "brave.exe",
                               "class_name": "Chrome_WidgetWin_1"})
    assert control["is_control_window"] and not control["movable"]


def test_dedup_blocco_note_e_squirrel():
    apps = [
        {"name": "Blocco note", "path": r"C:\Windows\System32\notepad.exe",
         "source": "system", "sources": ["system"], "uri": ""},
        {"name": "Blocco note", "path": "", "source": "start-apps",
         "sources": ["start-apps"],
         "uri": r"shell:AppsFolder\Microsoft.WindowsNotepad_8wekyb3d8bbwe!App",
         "app_id": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"},
        {"name": "Impostazioni", "path": "", "source": "system",
         "sources": ["system"], "uri": "ms-settings:"},
        {"name": "Impostazioni", "path": "", "source": "start-apps",
         "sources": ["start-apps"],
         "uri": r"shell:AppsFolder\Microsoft.Windows.ImmersiveControlPanel_cw5n1h2txyewy!App",
         "app_id": "Microsoft.Windows.ImmersiveControlPanel_cw5n1h2txyewy!App"},
    ]
    merged, removed = AppsMixin._merge_app_entries(apps)
    assert len(merged) == 2 and removed == 2, merged
    discord = [
        {"name": "Discord",
         "path": r"C:\Users\x\AppData\Local\Discord\Update.exe",
         "target_path": r"C:\Users\x\AppData\Local\Discord\Update.exe",
         "target_arguments": "--processStart Discord.exe",
         "source": "start-menu-user", "sources": ["start-menu-user"]},
        {"name": "Discord",
         "path": r"C:\Users\x\AppData\Local\Discord\app-1.0\Discord.exe",
         "target_path": r"C:\Users\x\AppData\Local\Discord\app-1.0\Discord.exe",
         "target_arguments": "",
         "source": "desktop", "sources": ["desktop"]},
    ]
    merged, removed = AppsMixin._merge_app_entries(discord)
    assert len(merged) == 1 and removed == 1, merged


def test_conteggi_fail_fast():
    bad = {"apps": [{}] * 212, "total": 212, "shown": 212,
           "omitted": 0, "raw_total": 253, "duplicates_removed": 44,
           "counts_consistent": False}
    assert validate_result("app_catalog", bad)
    good = {"apps": [{}] * 212, "total": 212, "shown": 212,
            "omitted": 0, "raw_total": 256, "duplicates_removed": 44,
            "counts_consistent": True}
    assert validate_result("app_catalog", good) == []
    assert validate_result("list_dir", {"entries": [], "total": True,
                                        "shown": 0, "omitted": 0})
    assert "voci_grezze" in PAGE and "appartenenze_per_fonte" in PAGE


def test_job_cancel_idempotente_e_label():
    manager = JobManager()
    first = manager.cancel("job-mai-esistito")
    second = manager.cancel("job-mai-esistito")
    assert first["already_gone"] and second["already_gone"]
    for needle in ("removeJob", "reconcileJobs", "scheduleJobPoll",
                   "client_request_id", "jobCancelling",
                   "Cancel job (no active job)"):
        assert needle in PAGE, needle


def test_zoom_clamp_riscritto():
    assert "$(id).value = String(applied)" in PAGE
    assert "applied center" in PAGE


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_")]
    for test in tests:
        test()
    print(f"v43 regressions: {len(tests)} ok")
