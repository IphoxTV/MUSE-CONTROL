"""Regressioni v41: batteria v40 (UIA ParserError, mouse origin,
Start/taskbar, AltTab, Git/test counts, apps, crop, Digita)."""
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import agent
from muse_contract import validate_result

PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
UIA = (ROOT / "src" / "muse_uia.py").read_text(encoding="utf-8") + (ROOT / "src" / "muse_uia_worker.ps1").read_text(encoding="utf-8-sig")
README = (ROOT / "README.md").read_text(encoding="utf-8")


def test_version_and_ps():
    assert agent.APP_VERSION == "v71"
    assert "PAGE_VERSION = 'v71'" in PAGE
    assert "CONTRACT_VERSION = 'v71.1'" in PAGE
    assert "${targetRole}:" in UIA
    assert "$targetRole:" not in UIA
    assert "utf-8-sig" in UIA
    assert "v71" in README


def test_mouse_origin_not_poisoned():
    src = (ROOT / "src" / "muse_agent_input.py").read_text(encoding="utf-8")
    assert "_cursor_origin_acquire" in src
    assert "cursor_restore_pending" in src
    assert "restore_attempts" in src
    assert "menuLike ||" in PAGE  # hover fisico solo menu
    assert "isPopupEvidenceItem" in PAGE  # v48 menu vero, non falso


def test_test_counts_skipped():
    counts = agent.LocalAgent._test_counts(
        "python_tests: 3 passed, 12 failed, 1 skipped, 16 ran\n", "")
    assert counts["tests_failed"] == 12
    assert counts["tests_skipped"] == 1
    assert counts["tests_ran"] == 16
    common = (ROOT / "src" / "muse_agent_common.py").read_text(encoding="utf-8")
    assert '"FAIL " + label' in common
    assert "TemporaryDirectory" in common


def test_git_contract():
    bad = {"returncode": "0", "success": "yes", "summary": ""}
    problems = validate_result("run_project_command", bad)
    assert len(problems) >= 3, problems
    project = (ROOT / "src" / "muse_agent_project.py").read_text(encoding="utf-8")
    assert 'result.get("git_complete") is not False' in project


def test_input_deadline_dedup():
    config = agent.Config(roots=[ROOT], runtime_dir=ROOT / "runtime",
                          token="t" * 32, enable_input=True)
    local = agent.LocalAgent(config)
    old = time.time() * 1000 - 20000
    try:
        local.perform({"action": "type", "text": "x", "type_source": "keyboard", "target_identity": {"native_handle": 4242, "process_name": "notepad.exe", "title": "appunti.txt", "window_key": "hwnd:4242"},
                       "sent_at_ms": old, "command_id": "v41-old"})
        raise AssertionError("scaduto eseguito")
    except agent.AgentError as exc:
        assert exc.details.get("kind") == "input_expired"


def test_page_digita_editor_clipboard():
    assert "wsTypeInFlight" in PAGE
    assert "type_source:snap.source" in PAGE
    assert "restored-unknown" in PAGE
    assert "clipTruncated" in PAGE
    assert "$('wsClipArea').value || $('wsClipText').value" not in PAGE
    assert "sent_at_ms:Date.now()" in PAGE


def test_crop_scale_fields():
    shell = (ROOT / "src" / "agent.py").read_text(encoding="utf-8")
    assert "output_width" in shell and "coordinate_scale" in shell
    media = (ROOT / "src" / "muse_media.py").read_text(encoding="utf-8")
    assert "center_applied_source_pixels" in media
    assert "center_applied_output_pixels" in media


def test_apps_dedup_fields():
    apps = (ROOT / "src" / "muse_agent_apps.py").read_text(encoding="utf-8")
    assert "duplicates_counted" in apps
    assert "args:unknown" in apps
    assert "len(siblings) == 1" in apps


if __name__ == "__main__":
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_")]
    for test in tests:
        test()
    print(f"v41 regressions: {len(tests)} ok")
