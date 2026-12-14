#!/usr/bin/env python3
"""Regressioni batteria v33 -> v34."""
import pathlib, sys, time
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
AGENT = "\n".join(p.read_text(encoding="utf-8") for p in [*sorted((ROOT / "src").glob("muse_agent_*.py")), ROOT / "src" / "agent.py"])
PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
UIA = (ROOT / "src" / "muse_uia.py").read_text(encoding="utf-8") + (ROOT / "src" / "muse_uia_worker.ps1").read_text(encoding="utf-8-sig")
MEDIA = (ROOT / "src" / "muse_media.py").read_text(encoding="utf-8")

def test_legacy_pattern_lookup_by_id():
    assert "LookupById(10018)" in UIA
    assert "[System.Windows.Automation.LegacyIAccessiblePattern]::Pattern" not in UIA
    assert "UIAutomationProvider" in UIA

def test_scan_complete_honest_stale_timeout():
    assert 'result["complete"] = False' in AGENT
    assert "scan UI in corso" in AGENT
    assert "semanticComplete = false; // mai complete=true" in PAGE
    assert "acquire(timeout=max(0.8" in AGENT  # v72 capped probe wait

def test_start_cloaked_large_host_walked():
    # v38: host cloaked non-foreground saltato a qualsiasi dimensione
    # (prima solo piccolo: switcher/Start fantasma a grandezza piena).
    assert "closed-popup" in UIA and "cloakedClosed" in UIA

def test_wasapi_fresh_explicit_and_swr_cap():
    assert "read(force=True)" in AGENT
    assert "force:true" in PAGE
    assert "age <= self.min_interval * 4" in MEDIA
    assert "age_ms" in PAGE and "refresh_error" in PAGE

def test_keyboard_esc_alttab_type():
    assert "wsAltTab" in PAGE and "alt_tab" in PAGE  # v39 azione dedicata
    assert "wsQuery','wsAppQuery" in PAGE
    assert "file-truncated" in PAGE and "20000" in PAGE
    assert "chunks" in AGENT and "released_before_type" in AGENT
    assert '"ralt": 0xA5' in AGENT

def test_porta_job_script_tools_export():
    assert "byTitle" in PAGE and "zIndex = '70'" in PAGE
    assert "non spostata" in AGENT
    assert "editorSourcePath" in PAGE and "Running script" in PAGE
    assert "nessun test raccolto" in AGENT
    assert "package.json assente" in AGENT
    assert "export_recaptured_for_age" in AGENT
    assert "jobActionVisible" in PAGE

def test_audio_meter_old_cache_not_served():
    from muse_media import AudioMeter
    meter = AudioMeter(min_interval_seconds=0.5, timeout=2)
    meter._cached = {"available": True, "peak": 0.608,
                     "measured_at": time.time() - 660}
    meter._cached_started_at = time.monotonic() - 660
    meter._last_good = meter._cached
    meter._last_good_started_at = meter._cached_started_at
    # audio_level off-Windows returns unavailable quickly; read must
    # not return the 11-minute-old peak as a fresh available sample.
    result = meter.read()
    assert result.get("stale") is True or result.get("available") is False

def test_project_tool_diagnosis():
    import agent as agent_mod
    diag = agent_mod.LocalAgent._project_tool_diagnosis
    assert "nessun test raccolto" in diag("pytest", ROOT, 5, "", "")
    assert "package.json assente" in diag("npm_test", ROOT, 0, "", "")

def test_start_single_acted_no_double_toggle():
    assert "acted_unverified" in UIA
    assert "if (-not $verified -and $actedMethods.Count -eq 0)" in UIA
    assert "GetAncestor(hwnd, 2)" in AGENT
    assert "win.carried_over" in PAGE

if __name__ == "__main__":
    tests = [(k, v) for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    for name, fn in tests:
        fn(); print("ok", name)
    print(f"v34 regressions: {len(tests)} ok")
