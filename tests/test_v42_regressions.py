"""Regressioni v42: batteria v41."""
import hashlib
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
import agent
from muse_contract import ContractError, validate_payload
from muse_capture import FrameMetrics, Region, stitch_bgra
from muse_agent_apps import AppsMixin
from muse_workspace import Workspace

def test_version():
    assert agent.APP_VERSION == "v72"
    assert "PAGE_VERSION = 'v72'" in PAGE
    assert "CONTRACT_VERSION = 'v72.1'" in PAGE
    assert "v72" in README

def test_text_source_explicit_no_merge():
    assert 'id="wsTextSource"' in PAGE
    assert "choose a source" in PAGE
    assert "snapshotTextSource" in PAGE
    assert "confirmTextSnapshot" in PAGE
    assert "syncClipboardFields" not in PAGE
    assert "text:wsText.value" not in PAGE
    assert "clip || editor" not in PAGE
    assert "wsClipArea').value || $('wsClipText')" not in PAGE
    assert "type_source:'keyboard'" in PAGE
    assert "snapshot.type_source === 'keyboard'" in PAGE

def test_contract_hash_guard():
    text = "clipboard11"
    digest = hashlib.sha256(text.encode()).hexdigest()
    target = {"native_handle": 4242, "process_name": "notepad.exe",
              "title": "appunti.txt", "window_key": "hwnd:4242"}
    validate_payload("type", {"text": text, "type_source": "clipboard",
                              "text_length": len(text),
                              "text_sha256": digest,
                              "target_identity": target})
    for payload in (
        {"text": text},
        {"text": text, "type_source": "clipboard",
         "text_length": 803, "text_sha256": digest},
        {"text": text, "type_source": "clipboard",
         "text_length": len(text), "text_sha256": "0" * 64},
    ):
        try:
            validate_payload("type", payload)
        except ContractError:
            pass
        else:
            raise AssertionError(payload)
    validate_payload("clipboard", {"operation": "clear"})

def test_clipboard_clear_and_armed_export_loading():
    assert 'id="wsClipClear"' in PAGE
    assert "operation:'clear'" in PAGE
    assert "return 'Physical input: ARMED';" in PAGE
    assert "expires in ${left} s" in PAGE
    assert "confirm-armed" in PAGE
    assert "socialExportInFlight" in PAGE
    assert "beginWsLoading" in PAGE and "endWsLoading" in PAGE

def test_uia_owner_patterns_zoom():
    assert "owner_monitor" in PAGE
    assert "unknown patterns" in PAGE
    assert "outside zoom/crop: semantic fallback" in PAGE
    uia = (ROOT / "src" / "muse_uia.py").read_text(encoding="utf-8") + (ROOT / "src" / "muse_uia_worker.ps1").read_text(encoding="utf-8-sig")
    assert "patterns_known" in uia and "editable_unknown" in uia
    assert "SearchMenuExperienceHost' = 60" in uia

def test_git_header_exit(tmp_path=None):
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        result = Workspace(tmp).git_status(tmp)
        assert result["header"].startswith("Git status · exit ")
        assert result["exit_code"] == result["returncode"]
        diff = Workspace(tmp).git_diff(tmp)
        assert diff["header"].startswith("Git diff")
        assert "exit_code" in diff and "success" in diff

def test_discord_dedup():
    apps = [
        {"name": "Discord", "path": r"C:\Users\x\AppData\Local\Discord\Update.exe",
         "target_path": r"C:\Users\x\AppData\Local\Discord\Update.exe",
         "target_arguments": "--processStart Discord.exe",
         "sources": ["start-menu"]},
        {"name": "Discord", "path": r"C:\Users\x\AppData\Local\Discord\app-1.0.9012\Discord.exe",
         "sources": ["uninstall"]},
    ]
    merged, removed = AppsMixin._merge_app_entries(apps)
    assert len(merged) == 1 and removed >= 1, merged

def test_fps_implausible():
    metrics = FrameMetrics()
    for i in range(20):
        metrics.record(1, now=1000 + i * 0.001)
    snap = metrics.snapshot(now=1000.02)
    assert snap["fps"] is None
    assert snap["fps_invalid_reason"]
    assert "measured <= 120" in PAGE

def test_stitch_both_opaque_gap_no_pixel_loop():
    # Due monitor 2x1 con un pixel scoperto in mezzo: resta nero opaco.
    left = bytes([10, 20, 30, 255, 40, 50, 60, 255])
    right = bytes([70, 80, 90, 255, 100, 110, 120, 255])
    out = stitch_bgra(
        [(left, 2, 1, 0, 0), (right, 2, 1, 3, 0)],
        Region(0, 0, 5, 1),
    )
    assert out[8:12] == bytes([0, 0, 0, 255])
    assert out[:8] == left and out[12:] == right
    capture = (ROOT / "src" / "muse_capture.py").read_text(encoding="utf-8")
    assert "canvas[3::4]" in capture
    assert "for i in range(3, len(canvas), 4)" not in capture

def test_job_cancel_label():
    assert "refreshJobCancelLabel" in PAGE
    assert "no active job" in PAGE

if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_")]
    for test in tests:
        test()
    print(f"v42 regressions: {len(tests)} ok")
