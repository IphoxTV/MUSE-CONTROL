#!/usr/bin/env python3
"""Regressioni v31: coda input, shell processo, dedup, WASAPI, app."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent import LocalAgent  # noqa: E402
import muse_media  # noqa: E402
from muse_uia import dedupe_elements  # noqa: E402

PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
AGENT = "\n".join(p.read_text(encoding="utf-8") for p in [*sorted((ROOT / "src").glob("muse_agent_*.py")), ROOT / "src" / "agent.py"])
UIA = (ROOT / "src" / "muse_uia.py").read_text(encoding="utf-8") + (ROOT / "src" / "muse_uia_worker.ps1").read_text(encoding="utf-8-sig")
MEDIA = (ROOT / "src" / "muse_media.py").read_text(encoding="utf-8")


def test_send_queue_not_poisoned() -> None:
    assert "queue.catch(() => {}).then" in PAGE
    assert "queue = run.catch(() => {})" in PAGE


def test_geometry_unlock_timeout() -> None:
    assert "setGeometryStale" in PAGE
    assert "6000" in PAGE
    assert "controls unlocked" in PAGE
    assert PAGE.count("geometryStale = true; geometryStaleReason") == 1  # solo helper


def test_page_custom_and_no_center_click() -> None:
    assert "'Custom'" in PAGE
    assert "LegacyIAccessible" in PAGE
    assert "cand.noPosition ||" in PAGE
    assert "menuStack >= menuCap" in PAGE


def test_job_polling() -> None:
    assert "pollJobOnce" in PAGE
    assert "scheduleJobPoll(1500)" in PAGE
    assert "currentJobStdoutText" in PAGE


def test_shell_classify_process_based() -> None:
    classify = LocalAgent._classify_shell_window
    # Start Win11: classe generica, processo affidabile.
    assert classify("Windows.UI.Core.CoreWindow",
                    "StartMenuExperienceHost.exe", True, 800, 700) == "start"
    assert classify("Microsoft.UI.Content.PopupWindowSiteBridge",
                    "explorer.exe", True, 300, 400) == "menu"
    assert classify("#32768", "explorer.exe", True, 300, 400) == "menu"
    # Host cloaked/piccolo = in attesa, non menu aperto.
    assert classify("Windows.UI.Core.CoreWindow",
                    "StartMenuExperienceHost.exe", True, 800, 700,
                    cloaked=True) is None
    assert classify("ShellExperienceHost", "ShellExperienceHost.exe",
                    True, 200, 100) is None
    assert classify("Chrome_WidgetWin_1", "brave.exe",
                    True, 1200, 800) is None


def test_dismiss_always_escape_unverified() -> None:
    assert "escape-unverified" in AGENT
    assert '"none-open"' not in AGENT
    assert 'w["surface"] == "start"' in AGENT  # Win solo se Start aperto


def test_virtual_desk_normalization_extremes() -> None:
    norm = LocalAgent._normalize_virtual_desk
    # Virtual screen con offset negativo (monitor a sinistra).
    assert norm(-1920, -156, -1920, -156, 3840, 1236) == (0, 0)
    assert norm(1919, 1079, -1920, -156, 3840, 1236) == (65535, 65535)
    assert norm(0, 0, 0, 0, 1920, 1080) == (0, 0)
    assert norm(1919, 1079, 0, 0, 1920, 1080) == (65535, 65535)


def test_atomic_sendinput() -> None:
    assert "ABSOLUTE | VIRTUALDESK" in AGENT or "0x8000 | 0x4000" in AGENT
    assert "per-monitor-v2" in AGENT
    assert "keybd_event" not in AGENT
    assert "mouse_event(" not in AGENT
    assert "last_input_diag" in AGENT
    assert "Physical input DISARMED" in PAGE and "user mouse protected" in PAGE


def test_dedupe_shell_family_and_custom() -> None:
    elements = [
        {"role": "Text", "name": "19:30", "source": "shell",
         "x": 1800, "y": 1040, "width": 80, "height": 40, "id": "a"},
        {"role": "Button", "name": "19:30", "source": "shell",
         "x": 1801, "y": 1040, "width": 80, "height": 40, "id": "b",
         "patterns": ["Invoke"]},
        {"role": "Custom", "name": "Word", "source": "shell",
         "x": 0, "y": 0, "width": 0, "height": 0, "offscreen": True},
        {"role": "Custom", "name": "Excel", "source": "shell",
         "x": 0, "y": 0, "width": 0, "height": 0, "offscreen": True},
    ]
    deduped, removed = dedupe_elements(elements)
    names = [e["name"] for e in deduped]
    assert names.count("19:30") == 1, names
    assert "Word" in names and "Excel" in names, names
    word = next(e for e in deduped if e["name"] == "Word")
    assert word["render_mode"] == "list", word
    assert removed == 1


def test_agent_dedup_tolerance_counts() -> None:
    elements = [
        {"role": "Button", "name": "Start", "x": 100, "y": 1040,
         "width": 48, "height": 40, "duplicate_count": 2},
        {"role": "Custom", "name": "Start", "x": 101, "y": 1040,
         "width": 48, "height": 40, "duplicate_count": 1},
        {"role": "Button", "name": "Start", "x": 1900, "y": 1040,
         "width": 48, "height": 40},
    ]
    deduped, removed = LocalAgent._dedup_semantic_elements(elements)
    assert len(deduped) == 2 and removed == 1
    assert deduped[0]["duplicate_count"] == 2 + 1 + 1


def test_wasapi_ctypes_and_breaker() -> None:
    assert "_AUDIO_CTYPES_SCRIPT" in MEDIA
    assert "ctypes-com" in MEDIA
    assert "_audio_breaker_until" in MEDIA
    assert "circuit breaker" in MEDIA
    # Vtable documentate nel sorgente.
    assert "GetDefaultAudioEndpoint=4" in MEDIA
    script = muse_media._AUDIO_CTYPES_SCRIPT
    compile(script, "wasapi_ctypes", "exec")


def test_app_dedup_unresolved_lnk_and_counts() -> None:
    apps = [
        {"name": "Brave", "path": r"C:\Start\Brave.lnk",
         "source": "start-menu-all", "sources": ["start-menu-all"]},
        {"name": "Brave", "path": r"C:\Desktop\Brave.lnk",
         "source": "desktop", "sources": ["desktop"]},
        {"name": "Altro", "path": r"C:\Desktop\Altro.lnk",
         "source": "desktop", "sources": ["desktop"]},
    ]
    merged, removed = LocalAgent._merge_app_entries(apps)
    assert [a["name"] for a in merged].count("Brave") == 1
    assert removed >= 1
    assert "sources_raw" in AGENT
    assert "range(0, len(paths), 40)" in AGENT


def test_pytest_preflight() -> None:
    assert "pytest non installato" in AGENT
    assert "tool_available" in AGENT


def test_uia_start_process_and_custom() -> None:
    assert "startmenuexperiencehost" in UIA
    assert "custom_without_aid_identity_weak" in UIA
    assert "snapshot" in AGENT


def main() -> int:
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    for test in tests:
        test()
        print("ok", test.__name__)
    print(f"v31 regressions: {len(tests)} ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
