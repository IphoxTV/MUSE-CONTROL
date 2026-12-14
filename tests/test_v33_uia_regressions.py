#!/usr/bin/env python3
"""Regressioni v33 (batteria v32): hover Nuovo/sottomenu, Start stale,
voci Custom, dedup stabile, complete=false, Porta qui/Menu stale.

Windows reale non è provabile su Linux: qui logica Python simulata
(dedup/merge/trasporto) + ispezione del PowerShell embedded. La prova
sul PC fisico resta da fare (hover Nuovo, primo clic Start, pinnate).
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from muse_uia import (  # noqa: E402
    UIAClient,
    UIAError,
    annotate_windows,
    build_worker_script,
    dedupe_elements,
    merge_partial_tree,
)
from muse_uia import _parse_response_lines, _postprocess_tree  # noqa: E402

SCRIPT = build_worker_script()
UIA = (ROOT / "src" / "muse_uia.py").read_text(encoding="utf-8") + (ROOT / "src" / "muse_uia_worker.ps1").read_text(encoding="utf-8-sig")


def _el(**kw):
    base = {"name": "Nuovo", "role": "MenuItem", "automation_id": "",
            "source": "menu", "x": 100, "y": 200, "width": 220,
            "height": 28, "enabled": True, "offscreen": False,
            "patterns": ["Invoke", "ExpandCollapse"]}
    base.update(kw)
    return base


def test_dedup_bounds_jitter_merges_adjacent_stays() -> None:
    # Stesso Nuovo via menu+popup con jitter 2px: una copia sola,
    # conteggio stabile. L'adiacente omonimo disgiunto resta distinto.
    deduped, removed = dedupe_elements([
        _el(id="1", source="menu"),
        _el(id="2", source="popup", x=102, y=201),
        _el(id="3", source="menu", y=228),  # adiacente, stesso nome
    ])
    assert removed == 1 and len(deduped) == 2, deduped
    assert deduped[0]["duplicate_count"] == 1
    assert deduped[0]["sources"] == ["menu", "popup"]


def test_dedup_zero_bounds_strong_and_unique_identity() -> None:
    # Start: copia valida + gemella zero-bounds con stesso aid.
    deduped, removed = dedupe_elements([
        {"id": "a", "name": "Start", "role": "Button",
         "automation_id": "StartButton", "source": "shell",
         "x": 900, "y": 1030, "width": 48, "height": 48,
         "enabled": True, "offscreen": False, "patterns": []},
        {"id": "b", "name": "Start", "role": "Custom",
         "automation_id": "StartButton", "source": "shell",
         "x": 0, "y": 0, "width": 0, "height": 0,
         "enabled": True, "offscreen": True, "patterns": []},
    ])
    assert removed == 1 and len(deduped) == 1
    assert deduped[0]["bounds_valid"] is True
    # Identità unica cross-scope senza aid: merge.
    deduped, removed = dedupe_elements([
        _el(id="1", source="menu"),
        _el(id="2", source="popup", x=0, y=0, width=0, height=0,
            offscreen=True),
    ])
    assert removed == 1 and len(deduped) == 1
    # Più omonimi zero-bounds nella stessa scope: distinti.
    deduped, removed = dedupe_elements([
        _el(id="1", x=0, y=0, width=0, height=0),
        _el(id="2", x=0, y=0, width=0, height=0),
    ])
    assert removed == 0 and len(deduped) == 2


def test_dedup_counts_stable_across_scans() -> None:
    scan1 = [_el(id="1"), _el(id="2", source="popup", x=0, y=0,
                               width=0, height=0, offscreen=True)]
    scan2 = [_el(id="9", x=101), _el(id="8", source="popup", x=99, y=201)]
    first, removed1 = dedupe_elements(scan1)
    second, removed2 = dedupe_elements(scan2)
    assert len(first) == len(second) == 1
    assert removed1 == removed2 == 1
    assert first[0]["duplicate_count"] == second[0]["duplicate_count"] == 1


def test_custom_foreground_and_patterns_string() -> None:
    # Host Start misclassificato foreground + patterns collassati a
    # stringa da ConvertTo-Json: la voce Custom deve renderizzare.
    deduped, _ = dedupe_elements([
        {"id": "w", "name": "Word", "role": "Custom",
         "automation_id": "", "source": "foreground",
         "x": 0, "y": 0, "width": 0, "height": 0,
         "enabled": True, "offscreen": True, "patterns": "Invoke"},
    ])
    assert deduped[0]["patterns"] == ["Invoke"]
    assert deduped[0]["renderable"] is True
    assert deduped[0]["render_mode"] == "list"
    assert deduped[0]["actionable"] is True


def test_soft_truncation_not_incomplete() -> None:
    tree = _postprocess_tree({
        "supported": True, "elements": [_el(id="1")], "windows": [],
        "truncated": False,
        "soft_truncation_reasons": ["budget:foreground",
                                    "shell_reserve:Progman"],
    })
    assert tree["is_partial"] is False
    assert tree["diagnostics"]["soft_truncation_reasons"] == [
        "budget:foreground", "shell_reserve:Progman"]
    # Payload legacy che dichiara truncated: onorato, ragioni intere.
    legacy = _postprocess_tree({
        "supported": True, "elements": [_el(id="1")], "windows": [],
        "truncated": True, "truncation_reasons": "budget:foreground",
    })
    assert legacy["is_partial"] is True
    assert legacy["diagnostics"]["truncation_reasons"] == [
        "budget:foreground"]


def _previous_tree():
    elements, _ = dedupe_elements(
        [_el(id=f"m{i}", name=f"Voce {i}", y=100 + i * 30)
         for i in range(5)]
        + [{"id": "s", "name": "Start", "role": "Button",
            "automation_id": "StartButton", "source": "shell",
            "x": 900, "y": 1030, "width": 48, "height": 48,
            "enabled": True, "offscreen": False, "patterns": []}])
    return {
        "supported": True, "elements": elements, "raw_count": 6,
        "scan_raw_count": 6, "truncated": False,
        "windows": annotate_windows([
            {"title": "Impostazioni", "native_handle": 222,
             "class_name": "ApplicationFrameWindow",
             "x": 0, "y": 0, "width": 900, "height": 700}]),
        "diagnostics": {"renderable": 6},
    }


def test_merge_carry_scoped_to_truncated_surface() -> None:
    previous = _previous_tree()
    # Troncamento shell: niente fantasmi menu, niente finestre stale.
    shell_partial = {
        "supported": True, "elements": [], "raw_count": 0,
        "scan_raw_count": 0, "truncated": True,
        "truncation_reasons": ["budget:shell"],
        "windows": previous["windows"],
        "diagnostics": {"renderable": 0},
    }
    merged = merge_partial_tree(shell_partial, previous,
                                previous_age_s=1.0)
    names = {e["display_name"] for e in merged["elements"]}
    assert names == {"Start"}, names
    assert merged["diagnostics"]["carried_windows"] == 0
    assert merged["diagnostics"]["renderable"] == 1
    assert merged["element_count"] == 1
    # Troncamento menu + finestre vuote: menu e Porta qui portano.
    menu_partial = dict(shell_partial,
                        truncation_reasons=["budget:menu"], windows=[])
    merged = merge_partial_tree(menu_partial, previous,
                                previous_age_s=1.0)
    names = {e["display_name"] for e in merged["elements"]}
    assert "Voce 0" in names and "Start" not in names
    assert merged["diagnostics"]["carried_windows"] == 1
    # v40: scan vuoto/finestre vuote = empty_scan degradato, mai
    # complete affidabile; carry dichiarato invece di 0/0 cieco.
    complete = dict(shell_partial, truncated=False,
                    truncation_reasons=[], windows=[])
    merged = merge_partial_tree(complete, previous, previous_age_s=1.0)
    assert merged["elements"] and merged["windows"]
    assert merged["is_partial"] is True
    assert "empty_scan" in merged["diagnostics"]["merge_reasons"]


def test_merge_ghost_identity_jitter_not_carried() -> None:
    previous = _previous_tree()
    # Copia fresca di Voce 0 con jitter e rid nuovo: il fantasma
    # della stessa identità non deve affiancarla (dup instabile).
    fresh, _ = dedupe_elements([_el(id="new", name="Voce 0", x=101, y=101)])
    partial = {
        "supported": True, "elements": fresh, "raw_count": 1,
        "scan_raw_count": 1, "truncated": True,
        "truncation_reasons": ["budget:menu"],
        "windows": previous["windows"],
        "diagnostics": {"renderable": 1},
    }
    merged = merge_partial_tree(partial, previous, previous_age_s=1.0)
    voce0 = [e for e in merged["elements"]
             if e["display_name"] == "Voce 0"]
    assert len(voce0) == 1 and not voce0[0].get("carried_over")


def test_annotate_windows_geo_upgrade_and_disjoint() -> None:
    windows = annotate_windows([
        {"title": "Doc", "class_name": "App", "x": 0, "y": 0,
         "width": 0, "height": 0},
        {"title": "Doc", "class_name": "App", "x": 10, "y": 10,
         "width": 800, "height": 600},
        {"title": "Doc", "class_name": "App", "x": 2000, "y": 10,
         "width": 800, "height": 600},
    ])
    assert len(windows) == 2
    assert all(w["bounds_valid"] for w in windows)


def _client_with_cache(captured):
    def one_shot(request, timeout):
        captured.append(request)
        return {"invoked": False, "acted": True, "method": "hover-expand",
                "mode": "hover", "submenu_expanded": True,
                "params": request["params"]}

    def factory(command, script):
        raise OSError("niente worker nel test")

    client = UIAClient(is_windows=True, worker_factory=factory,
                       one_shot_runner=one_shot)
    payload = _postprocess_tree({
        "supported": True, "truncated": False, "windows": [],
        "elements": [
            {"id": "old-rid", "name": "Start", "role": "Button",
             "automation_id": "StartButton", "source": "shell",
             "x": 900, "y": 1030, "width": 48, "height": 48,
             "enabled": True, "offscreen": False, "patterns": []},
            _el(id="nuovo-rid"),
        ],
    })
    client._store_cache(payload, "worker")
    return client


def test_hover_transport_and_expected_bounds() -> None:
    captured = []
    client = _client_with_cache(captured)
    result = client.hover("Nuovo", "MenuItem")
    assert result["method"] == "hover-expand"
    assert result["submenu_expanded"] is True
    params = captured[-1]["params"]
    assert params["mode"] == "hover"
    assert params["expected_x"] == 100 and params["expected_width"] == 220
    # Hover invalida la cache come invoke (sottomenu aperto).
    assert client.status()["cache_age_ms"] is None
    client.close()


def test_expected_bounds_role_reclassified_start() -> None:
    captured = []
    client = _client_with_cache(captured)
    # Cache Button, chiamata Custom con rid stale: hint bounds presente.
    client.invoke("Start", "Custom", "StartButton",
                  element_id="rid-che-non-esiste-piu")
    params = captured[-1]["params"]
    assert params["mode"] == "invoke"
    assert params["expected_x"] == 900 and params["expected_width"] == 48
    client.close()


def test_stale_reference_kind() -> None:
    try:
        _parse_response_lines(
            ['{"id": 3, "ok": false, "error": '
             '{"kind": "stale_reference", "message": "ri-scansionare",'
             ' "candidates": {"name": "Start"}}}'], 3)
    except UIAError as exc:
        assert exc.kind == "stale_reference"
        assert exc.candidates == [{"name": "Start"}]
    else:
        raise AssertionError("stale_reference non propagato")


def test_ps_hover_expand_before_invoke() -> None:
    # Sottomenu: ExpandCollapse prima di Invoke per i ruoli espandibili.
    assert "@('expand','invoke','select','toggle','legacy')" in SCRIPT
    assert "hover-expand" in SCRIPT and "Invoke-CoordinateHover" in SCRIPT
    assert "MoveAt" in SCRIPT
    hover = SCRIPT[SCRIPT.index("if ($mode -eq 'hover')"):]
    hover = hover[:hover.index("if ($isStart) { $startWasOpen")]
    assert "Invoke-PatternOnce $target 'expand'" in hover
    assert "'invoke'" not in hover and "ClickAt" not in hover
    assert "already-expanded" in SCRIPT


def test_ps_coordinate_click_element_hit_test() -> None:
    assert "AutomationElement]::FromPoint" in SCRIPT
    assert "Test-PointHitsTarget" in SCRIPT
    assert "elemento coperto/adiacente" in SCRIPT
    assert "hit-test su altra finestra" in SCRIPT  # compatibilità
    assert "$px -lt $ex - 6" in SCRIPT  # niente tolleranza adiacente
    assert "@(0.25, 0.5)" in SCRIPT  # punti candidati nel rettangolo


def test_ps_start_stale_and_verification() -> None:
    assert "stale_reference" in SCRIPT
    assert "retry:fresh-root" in SCRIPT
    assert "Test-StaleError" in SCRIPT
    # element_id/role sono hint, non filtri duri.
    assert "if ($search.elementId -and $rid -ne $search.elementId) { continue }" \
        not in SCRIPT
    assert "compatibleRoles" in SCRIPT
    # Verifica: foreground non vetato da cloaked, focus per processo,
    # attesa minima prima del fallback, pattern successivo verificato.
    assert "if ($isForeground -and $w -ge 40" in SCRIPT
    assert "$focusedProcess -eq 'startmenuexperiencehost'" in SCRIPT
    assert "[Math]::Max(900" in SCRIPT
    assert "@('invoke','toggle','legacy','expand','select')" in SCRIPT  # v45 +select
    assert "verify-after-${kind}-stale" in SCRIPT
    # Cache processo: mai vuoti memorizzati.
    assert "if ($name -and $script:processNames.Count -lt 128)" in SCRIPT


def test_ps_custom_entries_and_soft_truncation() -> None:
    assert "Get-ChildLabel" in SCRIPT and "child-text" in SCRIPT
    assert "closed_shell_skipped" in SCRIPT
    assert "AutomationElement]::FromHandle" in SCRIPT
    assert "enum_merge" in SCRIPT
    assert "'StartMenuExperienceHost' = 180" in SCRIPT
    assert "Test-SoftTruncation" in SCRIPT
    assert "soft_truncation_reasons" in SCRIPT
    assert "Set-PhaseDeadline" in SCRIPT
    # Realize solo se non realizzato; Selection solo senza Invoke.
    assert "$current.IsOffscreen -or $width -le 0" in SCRIPT
    assert "$patterns -notcontains 'Invoke'" in SCRIPT
    # Bilanciamento graffe del worker e divieti storici.
    assert SCRIPT.count("{") == SCRIPT.count("}")
    for forbidden in ("ScrollItemPattern", "CopyFromScreen",
                      "Set-Clipboard", "Remove-Item"):
        assert forbidden not in SCRIPT, forbidden


def main() -> int:
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    for test in tests:
        test()
        print("ok", test.__name__)
    print(f"v33 uia regressions: {len(tests)} ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
