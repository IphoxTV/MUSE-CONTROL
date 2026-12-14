#!/usr/bin/env python3
"""Linux tests for muse_uia: fake PowerShell worker over real pipes.

The fake worker is a small Python program speaking the same JSON-lines
protocol, with per-spawn behaviours (ok, crash, hang, garbage, ...).
Real Windows UIA behaviour is NOT proven here; see windows_smoke.py and
the module docstring for what still needs the physical PC.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from muse_uia import (  # noqa: E402
    UIAClient,
    UIAError,
    UIATimeoutError,
    annotate_windows,
    build_worker_script,
    classify_window,
    dedupe_elements,
    find_elements,
    merge_partial_tree,
)
from muse_uia import _parse_response_lines  # noqa: E402

FAKE_WORKER = r'''
import json, sys, time
mode = sys.argv[1]
counter_path = sys.argv[2] if len(sys.argv) > 2 else ""

def send(payload):
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()

def next_version():
    try:
        with open(counter_path) as fh:
            version = int(fh.read() or "0")
    except Exception:
        version = 0
    version += 1
    with open(counter_path, "w") as fh:
        fh.write(str(version))
    return version

if mode == "crash_start":
    sys.stderr.write("Add-Type esploso\n")
    sys.exit(3)
send({"id": 0, "ok": True, "result": {"pid": 4242, "protocol": 1}})
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    op = req.get("op")
    if mode == "crash_on_request":
        sys.exit(4)
    if mode == "hang":
        time.sleep(30)
        continue
    if mode == "die_on_invoke" and op == "invoke":
        sys.exit(5)
    if mode == "garbage":
        sys.stdout.write("riga diagnostica non json\n")
        sys.stdout.write('{"id": 9999, "ok": true, "result": {}}\n')
        sys.stdout.flush()
    if op == "ping":
        send({"id": req["id"], "ok": True, "result": {"pong": True, "pid": 4242}})
    elif op == "shutdown":
        send({"id": req["id"], "ok": True, "result": {"shutdown": True}})
        break
    elif op == "tree":
        version = next_version() if counter_path else 1
        if mode == "partial_seq":
            windows = [
                {"title": "Brave", "class_name": "Chrome_WidgetWin_1",
                 "native_handle": 111, "process_name": "brave",
                 "x": 1920, "y": 0, "width": 1200, "height": 800,
                 "foreground": True},
                {"title": "Impostazioni",
                 "class_name": "ApplicationFrameWindow",
                 "native_handle": 222, "process_name": "ApplicationFrameHost",
                 "x": 100, "y": 100, "width": 900, "height": 700,
                 "foreground": False},
            ]
            monitors = [
                {"left": 0, "top": 0, "width": 1920, "height": 1080,
                 "primary": True},
                {"left": 1920, "top": 0, "width": 1920, "height": 1080,
                 "primary": False},
            ]
            if version == 1:
                elements = [
                    {"id": f"m{i}", "name": f"Voce {i}", "role": "MenuItem",
                     "automation_id": "", "source": "popup",
                     "x": 100, "y": 100 + i * 30, "width": 220,
                     "height": 28, "enabled": True, "offscreen": True,
                     "patterns": ["Invoke"]}
                    for i in range(10)
                ]
                payload = {"truncated": False, "elements": elements,
                           "windows": windows}
            elif version == 2:
                payload = {"truncated": True,
                           "truncation_reasons": ["budget:popup"],
                           "elements": [
                               {"id": "w1", "name": "Desktop",
                                "role": "Window", "automation_id": "",
                                "source": "foreground", "x": 0, "y": 0,
                                "width": 1920, "height": 1080,
                                "enabled": True, "offscreen": False,
                                "patterns": []}],
                           "windows": []}
            elif version == 3:
                payload = {"truncated": False, "elements": [
                    {"id": "s1", "name": "Start", "role": "Button",
                     "automation_id": "StartButton", "source": "shell",
                     "x": 900, "y": 1030, "width": 48, "height": 48,
                     "enabled": True, "offscreen": True,
                     "patterns": []},
                    {"id": "s2", "name": "Brave", "role": "Button",
                     "automation_id": "", "source": "shell",
                     "x": 960, "y": 1030, "width": 48, "height": 48,
                     "enabled": True, "offscreen": False,
                     "patterns": ["Invoke"]}],
                    "windows": windows}
            else:
                payload = {"truncated": True,
                           "truncation_reasons": ["budget:shell"],
                           "elements": [], "windows": []}
            send({"id": req["id"], "ok": True, "result": dict(
                supported=True, platform="Windows", focused=None,
                debug=[], version=version, elapsed_ms=1200,
                monitors=monitors,
                virtual_screen={"left": 0, "top": 0, "width": 3840,
                                "height": 1080},
                **payload)})
            continue
        if mode == "slow_tree" and version > 1:
            time.sleep(0.4)
        if mode == "dup_tree":
            menu_item = {"name": "&Apri", "role": "MenuItem",
                         "automation_id": "", "x": 10, "y": 20,
                         "width": 180, "height": 24, "enabled": True,
                         "offscreen": False, "patterns": ["Invoke"]}
            send({"id": req["id"], "ok": True, "result": {
                "supported": True, "platform": "Windows", "focused": None,
                "truncated": True,
                "truncation_reasons": ["budget:foreground"],
                "debug": [], "version": version,
                "budget_ms": (req.get("params") or {}).get("budget_ms"),
                "elements": [
                    dict(menu_item, id="1.1", source="menu"),
                    dict(menu_item, id="2.2", source="popup"),
                    dict(menu_item, id="3.3", source="foreground"),
                    {"id": "4.4", "name": "Impostazioni", "role": "Window",
                     "automation_id": "", "source": "foreground",
                     "x": 0, "y": 0, "width": 1200, "height": 800,
                     "enabled": True, "offscreen": False, "patterns": []},
                    {"id": "5.5", "name": "", "role": "Text",
                     "automation_id": "", "source": "shell",
                     "x": 0, "y": 0, "width": 0, "height": 0,
                     "enabled": True, "offscreen": True, "patterns": []},
                ],
                "windows": [
                    {"title": "MUSE//CONTROL - Brave",
                     "class_name": "Chrome_WidgetWin_1",
                     "native_handle": 111, "process_name": "brave",
                     "x": 0, "y": 0, "width": 1200, "height": 800,
                     "foreground": True},
                    {"title": "Impostazioni",
                     "class_name": "ApplicationFrameWindow",
                     "native_handle": 222, "process_name": "ApplicationFrameHost",
                     "x": 100, "y": 100, "width": 900, "height": 700,
                     "foreground": False},
                    {"title": "Impostazioni (duplicata)",
                     "class_name": "ApplicationFrameWindow",
                     "native_handle": 222, "process_name": "ApplicationFrameHost",
                     "x": 100, "y": 100, "width": 900, "height": 700,
                     "foreground": False},
                ],
            }})
            continue
        send({"id": req["id"], "ok": True, "result": {
            "supported": True, "platform": "Windows", "focused": None,
            "truncated": False, "debug": [], "version": version,
            "budget_ms": (req.get("params") or {}).get("budget_ms"),
            "elements": [
                {"id": "1.2", "name": "Apri", "role": "MenuItem",
                 "automation_id": "", "source": "menu", "enabled": True,
                 "x": 10, "y": 20, "width": 180, "height": 24,
                 "offscreen": False, "patterns": ["Invoke"]},
                {"id": "3.4", "name": "Brave", "role": "Button",
                 "automation_id": "", "source": "shell", "enabled": True,
                 "offscreen": False, "patterns": ["Invoke"]},
            ],
            "windows": [
                {"title": "Impostazioni", "native_handle": 222,
                 "class_name": "ApplicationFrameWindow",
                 "process_name": "ApplicationFrameHost",
                 "x": 100, "y": 100, "width": 900, "height": 700,
                 "foreground": False},
            ],
        }})
    elif op == "invoke":
        params = req.get("params") or {}
        if mode == "error_invoke":
            send({"id": req["id"], "ok": False, "error": {
                "kind": "ambiguous", "message": "Piu controlli",
                "candidates": [{"name": params.get("name"), "role": "Button",
                                "scope": "foreground"}]}})
        else:
            send({"id": req["id"], "ok": True, "result": {
                "invoked": True, "acted": True,
                "name": params.get("name"), "role": params.get("role"),
                "automation_id": params.get("automation_id"),
                "method": "invoke", "scope": "menu",
                "params": params}})
    else:
        send({"id": req["id"], "ok": False, "error": {
            "kind": "invalid_request", "message": "op sconosciuta"}})
'''


class Harness:
    """UIAClient wired to fake workers with scripted per-spawn modes."""

    def __init__(self, tmp: Path, modes: list[str], **client_kwargs):
        self.fake = tmp / "fake_worker.py"
        self.fake.write_text(FAKE_WORKER, encoding="utf-8")
        self.counter = tmp / "counter.txt"
        self.modes = list(modes)
        self.spawns = 0
        self.one_shot_calls: list[dict] = []
        self.one_shot_result: dict | Exception = {
            "supported": True, "platform": "Windows", "focused": None,
            "elements": [{"name": "Start", "role": "Button",
                          "x": 0, "y": 1040, "width": 60, "height": 40,
                          "source": "shell", "patterns": ["Invoke"]}],
            "windows": [], "truncated": False, "debug": [],
            "version": 99, "invoked": True, "acted": True,
            "method": "invoke", "scope": "root",
        }
        self.now = [1000.0]
        client_kwargs.setdefault("is_windows", True)
        client_kwargs.setdefault("clock", lambda: self.now[0])
        client_kwargs.setdefault(
            "wall_clock", lambda: 1_700_000_000.0 + (self.now[0] - 1000.0))
        client_kwargs.setdefault("startup_timeout", 5.0)
        self.client = UIAClient(
            worker_factory=self._factory,
            one_shot_runner=self._one_shot,
            **client_kwargs,
        )

    def _factory(self, command, script):
        assert command[0] == "powershell.exe"  # real command shape preserved
        assert "Shell_SecondaryTrayWnd" in script
        mode = self.modes[min(self.spawns, len(self.modes) - 1)]
        self.spawns += 1
        return subprocess.Popen(
            [sys.executable, str(self.fake), mode, str(self.counter)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", bufsize=1,
        )

    def _one_shot(self, request, timeout):
        self.one_shot_calls.append(request)
        if isinstance(self.one_shot_result, Exception):
            raise self.one_shot_result
        return dict(self.one_shot_result)


def test_script_content() -> None:
    script = build_worker_script()
    for needle in (
        "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "#32768", "MenuItem",
        "NotifyIconOverflowWindow", "InvokePattern", "ExpandCollapsePattern",
        "SelectionItemPattern", "TogglePattern", "LegacyIAccessiblePattern",
        "already-expanded", "ambiguous", "[password]", "MUSE_CONTROL_UIA_ONESHOT",
        "ReadLine", "ConvertFrom-Json", "ConvertTo-Json -Compress",
    ):
        assert needle in script, needle
    # Constraints: no scroll pattern, no screenshot, no clipboard, no files.
    for forbidden in ("ScrollItemPattern", "CopyFromScreen", "Set-Clipboard",
                      "Out-File", "Remove-Item", "Start-Process"):
        assert forbidden not in script, forbidden
    # Menus/popups/shell are collected before foreground bulk.
    assert script.index("foreach ($menu in $top.menus)") < script.index(
        "Walk-Element $top.foreground"
    )
    assert script.index("foreach ($popup in $top.popups)") < script.index(
        "Walk-Element $top.foreground"
    )
    assert script.index("foreach ($shell in $top.shells)") < script.index(
        "Walk-Element $top.foreground"
    )
    # Popup enumeration by construction: classic menu class, XAML popup
    # bridge (Win11 context menu), owned windows (GW_OWNER=4), tool
    # windows, dialogs/tooltips -- not foreground-only.
    for needle in (
        "Microsoft.UI.Content.PopupWindowSiteBridge",
        "XamlExplorerHostIslandWindow", "ComboLBox", "#32770",
        "tooltips_class32", "GetWindow($handle, 4)", "IsWindowVisible",
        "budget_ms", "truncation_reasons", "phaseDeadlineMs",
        "is_control_browser", "Normalize-UiName", "background_windows",
        "foreground_is_control", "next_foreground",
    ):
        assert needle in script, needle
    # No uninterruptible desktop-root scan anywhere (tree or invoke):
    # that walked every app, Brave's DOM included, for seconds.
    # Start verification + safe coordinate fallback + geometry.
    for needle in (
        "StartButton", "Test-StartOpen", "Wait-StartToggle",
        "Invoke-CoordinateClick", "ClickAt", "SendInput",
        "WindowFromPoint", "GetAncestor", "MonitorList",
        "virtual_screen", "SetProcessDpiAwarenessContext",
        "coordinate-click", "attempts", "expected_width",
        "hit-test su altra finestra", "leafRoles", "shell = 16",
        "menu = 16", "StartMenuExperienceHost','ShellExperienceHost'",
    ):
        assert needle in script, needle
    # Shell walk order: Start/taskbar classes before Progman/WorkerW.
    assert script.index("'StartMenuExperienceHost','ShellExperienceHost'") < \
        script.index("'NotifyIconOverflowWindow','Progman','WorkerW'")
    assert "$script:root.FindAll" not in script
    assert "Add-Found" not in script
    assert "scope = 'root'" not in script


def test_parse_response_lines() -> None:
    lines = [
        "diagnostica",
        '{"id": 7, "ok": true, "result": {"pong": true}}',
    ]
    assert _parse_response_lines(lines, 7) == {"pong": True}
    try:
        _parse_response_lines(
            ['{"id": 7, "ok": false, "error": {"kind": "not_found",'
             ' "message": "niente"}}'], 7)
    except UIAError as exc:
        assert exc.kind == "not_found"
    else:
        raise AssertionError("errore strutturato non propagato")
    # Unknown kinds are coerced, message preserved, candidates sanitized.
    try:
        _parse_response_lines(
            ['{"id": 7, "ok": false, "error": {"kind": "C:\\boom",'
             ' "message": "C:\\boom|dettaglio", "candidates": "no"}}'], 7)
    except UIAError as exc:
        assert exc.kind == "error" and exc.candidates == []
        assert "dettaglio" in str(exc)
    else:
        raise AssertionError("kind sconosciuto non coercito")
    try:
        _parse_response_lines(["solo rumore"], 7)
    except UIAError as exc:
        assert exc.kind == "transport"
    else:
        raise AssertionError("risposta assente non rilevata")


def test_find_elements() -> None:
    tree = {"elements": [
        {"name": "Apri", "role": "MenuItem", "automation_id": "", "source": "menu"},
        {"name": "Apri con", "role": "MenuItem", "automation_id": "x", "source": "menu"},
        {"name": "Brave", "role": "Button", "automation_id": "", "source": "shell"},
    ]}
    assert len(find_elements(tree, name="apri")) == 1
    # Display-name lookup finds the raw "&Apri" form too.
    assert len(find_elements(
        {"elements": [{"name": "&Apri", "role": "MenuItem"}]},
        name="Apri")) == 1
    assert len(find_elements(tree, name="apri", contains=True)) == 2
    assert len(find_elements(tree, role="menuitem", source="menu")) == 2
    assert len(find_elements(tree, automation_id="X")) == 1
    assert find_elements({"elements": []}, name="x") == []


def test_non_windows() -> None:
    client = UIAClient(is_windows=False)
    tree = client.tree()
    assert tree["supported"] is False and tree["elements"] == []
    assert tree["source"] == "none"
    assert tree["freshness"] == "none" and tree["scanned_at_ms"] is None
    assert tree["age_ms"] is None and tree["is_partial"] is False
    try:
        client.invoke("Apri", "MenuItem")
    except UIAError as exc:
        assert exc.kind == "unavailable"
    else:
        raise AssertionError("invoke non-Windows non rifiutato")
    assert client.ping()["ok"] is False
    assert client.status()["worker_alive"] is False


def test_tree_cache_swr_and_invoke(tmp: Path) -> None:
    harness = Harness(tmp, ["slow_tree"], fresh_ttl=2.0, stale_ttl=15.0)
    client = harness.client
    first = client.tree()
    assert first["source"] == "worker" and first["version"] == 1
    assert first["stale"] is False and first["raw_count"] == 2
    assert first["freshness"] == "fresh" and first["is_partial"] is False
    assert first["scan_complete"] is True and first["scan_seq"] == 1
    assert first["scanned_at_ms"] == 1_700_000_000_000
    assert first["age_ms"] == 0 and first["data_age_ms"] >= 0
    assert first["refreshing"] is False
    first["elements"].append({"name": "mutazione"})  # must not poison cache

    harness.now[0] += 1.0  # inside fresh TTL
    cached = client.tree()
    assert cached["source"] == "cache" and cached["raw_count"] == 2
    assert cached["age_ms"] == 1000 and cached["freshness"] == "fresh"
    assert cached["scanned_at_ms"] == first["scanned_at_ms"]
    assert harness.spawns == 1

    harness.now[0] += 5.0  # stale window: immediate stale + background refresh
    started = time.monotonic()
    stale = client.tree()
    assert stale["stale"] is True and stale["version"] == 1
    assert stale["freshness"] == "stale" and stale["age_ms"] == 6000
    assert time.monotonic() - started < 0.35  # did not wait for slow refresh
    deadline = time.monotonic() + 3
    while client.status()["refreshing"] and time.monotonic() < deadline:
        time.sleep(0.05)
    refreshed = client.tree()
    assert refreshed["version"] == 2 and refreshed["stale"] is False

    result = client.semantic_invoke("Apri", "MenuItem")
    assert result["method"] == "invoke" and result["source"] == "worker"
    assert result["acted"] is True
    # Invoke invalidates the cache: next tree is a real fetch.
    assert client.status()["cache_age_ms"] is None
    assert client.tree()["version"] == 3
    assert harness.one_shot_calls == []
    client.close()
    assert client.status()["worker_alive"] is False
    assert client.ping()["ok"] is True  # reusable after close: restarts
    assert harness.spawns == 2
    client.close()


def test_restart_after_crash_and_garbage(tmp: Path) -> None:
    harness = Harness(tmp, ["crash_on_request", "garbage"])
    tree = harness.client.tree()
    assert tree["source"] == "worker" and harness.spawns == 2
    assert harness.client.status()["restarts"] >= 1
    assert harness.one_shot_calls == []
    harness.client.close()


def test_timeout_no_retry_no_one_shot(tmp: Path) -> None:
    # A tree timeout must fail fast with a typed error: retrying or
    # falling back to a one-shot PowerShell rescan is slower than the
    # scan that just timed out (the old multi-second lag multiplier).
    harness = Harness(tmp, ["hang"], tree_timeout=0.3)
    started = time.monotonic()
    tree = harness.client.tree()
    assert time.monotonic() - started < 1.5
    assert tree["supported"] is False and tree["error_kind"] == "timeout"
    assert harness.spawns == 0  # v43: residuo <0,6 s, worker mai avviato
    assert harness.one_shot_calls == []
    assert harness.client.status()["worker_alive"] is False
    harness.client.close()


def test_cooldown_skips_respawn(tmp: Path) -> None:
    harness = Harness(
        tmp, ["crash_start"], max_consecutive_failures=1,
        failure_cooldown=30.0,
    )
    assert harness.client.tree()["source"] == "one-shot"
    spawns_after_first = harness.spawns
    harness.client.invalidate_cache()
    assert harness.client.tree(force_refresh=True)["source"] == "one-shot"
    assert harness.spawns == spawns_after_first  # cooldown: no respawn storm
    assert harness.client.status()["worker_disabled_for_s"] > 0
    harness.client.close()


def test_invoke_fallback_only_before_send(tmp: Path) -> None:
    # Worker cannot start -> request provably unsent -> one-shot allowed.
    harness = Harness(tmp, ["crash_start"])
    result = harness.client.invoke("Apri", "MenuItem")
    assert result["source"] == "one-shot"
    assert len(harness.one_shot_calls) == 1
    harness.client.close()

    # Worker dies after receiving invoke -> ambiguous, never retried.
    harness = Harness(tmp, ["die_on_invoke"])
    try:
        harness.client.invoke("Elimina", "Button")
    except UIAError as exc:
        assert exc.ambiguous_action is True
    else:
        raise AssertionError("invoke ambiguo non segnalato")
    assert harness.one_shot_calls == []
    harness.client.close()


def test_invoke_deterministic_error_no_fallback(tmp: Path) -> None:
    harness = Harness(tmp, ["error_invoke"])
    try:
        harness.client.invoke("Chiudi", "Button")
    except UIAError as exc:
        assert exc.kind == "ambiguous"
        assert exc.candidates and exc.candidates[0]["scope"] == "foreground"
        assert exc.ambiguous_action is False
    else:
        raise AssertionError("errore ambiguo non propagato")
    assert harness.one_shot_calls == []
    assert harness.client.ping()["ok"] is True  # worker survived the error
    harness.client.close()


def test_invoke_validation_and_one_shot_timeout(tmp: Path) -> None:
    harness = Harness(tmp, ["crash_start"])
    try:
        harness.client.invoke("", "")
    except UIAError as exc:
        assert exc.kind == "invalid_request"
    else:
        raise AssertionError("invoke senza identificatore accettato")
    harness.one_shot_result = UIATimeoutError("lento")
    try:
        harness.client.invoke("Apri", "MenuItem")
    except UIATimeoutError as exc:
        assert exc.ambiguous_action is True
    else:
        raise AssertionError("timeout one-shot non ambiguo")
    harness.client.close()


def test_tree_failure_shape(tmp: Path) -> None:
    harness = Harness(tmp, ["crash_start"], enable_one_shot_fallback=False)
    tree = harness.client.tree()
    assert tree["supported"] is False and tree["elements"] == []
    assert tree["error"] and tree["source"] == "none"
    assert tree["error_kind"] in ("unavailable", "transport")
    harness.client.close()


def test_dedupe_elements() -> None:
    base = {"name": "&Apri", "role": "MenuItem", "automation_id": "",
            "x": 10, "y": 20, "width": 180, "height": 24,
            "enabled": True, "offscreen": False, "patterns": ["Invoke"]}
    elements = [
        dict(base, id="1", source="menu"),
        dict(base, id="2", source="popup"),
        dict(base, id="3", source="foreground", name="Apri"),
        dict(base, id="4", source="menu", y=48),          # other item
        dict(base, id="5", source="menu", automation_id="open"),
        # Zero bounds do not discriminate: distinct ids stay distinct.
        dict(base, id="6", source="menu", width=0, height=0),
        dict(base, id="7", source="menu", width=0, height=0),
    ]
    deduped, removed = dedupe_elements(elements)
    assert removed == 2 and len(deduped) == 5
    first = deduped[0]
    assert first["source"] == "menu"  # priority copy survives
    assert first["duplicate_count"] == 2
    assert first["sources"] == ["menu", "popup", "foreground"]
    assert first["display_name"] == "Apri"
    assert first["renderable"] is True and first["render_blockers"] == []
    zero = [e for e in deduped if e["width"] == 0]
    assert len(zero) == 2
    # Menu items with empty geometry render in list mode: semantic
    # invoke needs no rectangle, so zero bounds is a warning, and
    # render_blockers (hard failures only) stays empty.
    assert all(e["renderable"] and e["render_mode"] == "list" for e in zero)
    assert all("zero_bounds" in e["render_warnings"] for e in zero)
    assert all(e["render_blockers"] == [] for e in zero)
    assert all(e["bounds_valid"] is False and e["center_x"] is None
               for e in zero)
    assert dedupe_elements([]) == ([], 0)


def test_annotate_windows_keeps_brave_flagged() -> None:
    windows = annotate_windows([
        {"title": "MUSE//CONTROL - Brave", "native_handle": 1,
         "class_name": "Chrome_WidgetWin_1", "process_name": "brave"},
        {"title": "Una scheda qualsiasi", "native_handle": 2,
         "class_name": "Chrome_WidgetWin_1", "process_name": "brave"},
        {"title": "Impostazioni", "native_handle": 3,
         "class_name": "ApplicationFrameWindow",
         "process_name": "ApplicationFrameHost"},
        {"title": "Impostazioni bis", "native_handle": 3,
         "class_name": "ApplicationFrameWindow"},
        {"title": "", "native_handle": 4, "class_name": "#32768"},
    ])
    # Brave is present, explicitly flagged, not movable by default.
    # Order is deterministic (title, handle; untitled last), never
    # z-order, so "Porta qui" does not reshuffle between scans.
    assert [w["native_handle"] for w in windows] == [3, 1, 2, 4]
    by_handle = {w["native_handle"]: w for w in windows}
    brave, brave_tab = by_handle[1], by_handle[2]
    settings, menu = by_handle[3], by_handle[4]
    assert brave["is_control_browser"] is True
    assert brave["is_control_window"] is True
    assert brave["movable"] is False and brave["external"] is False
    assert brave["movable_reason"]
    assert brave_tab["is_brave"] is True and brave_tab["movable"] is True  # v43: Brave ordinario spostabile
    assert settings["movable"] is True and settings["external"] is True
    assert menu["is_popup"] is True and menu["movable"] is False
    assert classify_window({"title": "Blocco note"})["movable"] is True


def test_tree_postprocess_dedup_windows_budget(tmp: Path) -> None:
    harness = Harness(tmp, ["dup_tree"], tree_budget_ms=300)
    tree = harness.client.tree()
    assert tree["budget_ms"] == 300  # collection budget reaches worker
    assert tree["raw_count"] == 5           # pre-dedup
    assert tree["element_count"] == 3
    assert tree["duplicates_removed"] == 2
    menu_items = find_elements(tree, name="&Apri", role="MenuItem")
    assert len(menu_items) == 1
    assert menu_items[0]["duplicate_count"] == 2
    assert menu_items[0]["display_name"] == "Apri"
    diag = tree["diagnostics"]
    assert diag["renderable"] == 1
    assert diag["render_modes"] == {"overlay": 1, "none": 2}
    assert diag["by_source"]["menu"] == 1
    assert diag["render_blockers"]["zero_bounds"] == 1
    assert tree["freshness"] == "partial"  # truncated scan, declared
    assert tree["is_partial"] is True and tree["scan_complete"] is False
    assert diag["truncation_reasons"] == ["budget:foreground"]
    # Porta qui list: Brave included and flagged, duplicate handle gone.
    titles = [w["title"] for w in tree["windows"]]
    assert titles == ["Impostazioni", "MUSE//CONTROL - Brave"]
    brave_win = tree["windows"][1]
    assert brave_win["is_control_browser"] is True
    assert brave_win["movable"] is False
    assert brave_win["porta_qui_candidate"] is False
    assert tree["windows"][0]["movable"] is True
    assert tree["windows"][0]["porta_qui_candidate"] is True
    assert tree["windows"][0]["window_key"] == "hwnd:222"
    # Cached copy keeps pre-dedup raw_count too.
    cached = harness.client.tree()
    assert cached["source"] == "cache" and cached["raw_count"] == 5
    harness.client.close()



def test_render_modes_monitors_and_upgrade() -> None:
    virtual = {"left": 0, "top": 0, "width": 3840, "height": 1080}
    monitors = [
        {"left": 0, "top": 0, "width": 1920, "height": 1080, "primary": True},
        {"left": 1920, "top": 0, "width": 1920, "height": 1080,
         "primary": False},
    ]
    base = {"automation_id": "", "enabled": True, "patterns": ["Invoke"]}
    def el(eid, name, role, source, x, y, width, height, offscreen):
        return dict(base, id=eid, name=name, role=role, source=source,
                    x=x, y=y, width=width, height=height,
                    offscreen=offscreen)
    elements = [
        # Opening-menu shape: first copy offscreen, same rectangle.
        el("a", "Apri", "MenuItem", "popup", 100, 200, 220, 28, True),
        # Zero-bounds menu item: still listable, never merged away.
        el("z", "Zero", "MenuItem", "popup", 0, 0, 0, 0, True),
        # Same control, better copy from another scope: upgrade wins.
        el("b", "Apri", "MenuItem", "foreground", 100, 200, 220, 28, False),
        # Start button: no patterns, offscreen, identity is enough.
        {"id": "c", "name": "Start", "role": "Button",
         "automation_id": "StartButton", "source": "shell",
         "x": 900, "y": 1030, "width": 48, "height": 48,
         "enabled": True, "offscreen": True, "patterns": []},
        # Virtualized foreground row: stays hidden, hard blockers.
        el("d", "Riga", "Button", "foreground", 0, 0, 0, 0, True),
        # Second monitor: overlay, monitor_index points there.
        el("e", "Altrove", "Button", "shell", 2500, 100, 80, 40, False),
        # Outside the virtual screen entirely: menu item lists anyway.
        el("f", "Fuori", "MenuItem", "menu", 9000, 100, 200, 28, False),
        # Distinct runtime ids, same scope, identical placeholder
        # bounds and name: two controls, never merged.
        el("g1", "Uguale", "MenuItem", "popup", 0, 0, 200, 28, False),
        el("g2", "Uguale", "MenuItem", "popup", 0, 0, 200, 28, False),
    ]
    deduped, removed = dedupe_elements(
        elements, virtual_screen=virtual, monitors=monitors)
    assert removed == 1 and len(deduped) == 8
    by_name = {}
    for item in deduped:
        by_name.setdefault(item["display_name"], []).append(item)
    apri = by_name["Apri"][0]
    assert apri["source"] == "popup"  # priority scope survives...
    assert apri["sources"] == ["popup", "foreground"]
    assert apri["duplicate_count"] == 1
    # ...but geometry/state come from the better copy.
    assert (apri["x"], apri["y"], apri["width"]) == (100, 200, 220)
    assert apri["offscreen"] is False
    assert apri["render_mode"] == "overlay" and apri["monitor_index"] == 0
    assert apri["center_x"] == 210 and apri["inside_virtual_screen"] is True
    start = by_name["Start"][0]
    assert start["renderable"] is True and start["render_mode"] == "list"
    assert start["render_warnings"] == ["offscreen"]
    assert start["actionable"] is True
    riga = by_name["Riga"][0]
    assert riga["renderable"] is False and riga["render_mode"] == "none"
    assert "zero_bounds" in riga["render_blockers"]
    assert "offscreen" in riga["render_blockers"]
    altrove = by_name["Altrove"][0]
    assert altrove["render_mode"] == "overlay"
    assert altrove["monitor_index"] == 1
    fuori = by_name["Fuori"][0]
    assert fuori["render_mode"] == "list"
    assert fuori["inside_virtual_screen"] is False
    assert "outside_virtual_screen" in fuori["render_warnings"]
    assert len(by_name["Uguale"]) == 2
    zero = by_name["Zero"][0]
    assert zero["render_mode"] == "list"
    assert "zero_bounds" in zero["render_warnings"]



def test_annotate_windows_shell_popup_and_title_heuristic() -> None:
    windows = annotate_windows(
        [
            {"title": "Start", "native_handle": 10,
             "class_name": "StartMenuExperienceHost",
             "process_name": "StartMenuExperienceHost",
             "x": 700, "y": 400, "width": 600, "height": 600},
            {"title": "Menu", "native_handle": 11,
             "class_name": "Microsoft.UI.Content.PopupWindowSiteBridge",
             "x": 10, "y": 10, "width": 300, "height": 400},
            # Known non-Brave process: title mention must not disable it.
            {"title": "Guida a Brave - Blocco note", "native_handle": 12,
             "class_name": "Notepad", "process_name": "notepad",
             "x": 2500, "y": 100, "width": 800, "height": 600},
            {"title": "Barra delle applicazioni", "native_handle": 13,
             "class_name": "Shell_SecondaryTrayWnd",
             "x": 1920, "y": 1030, "width": 1920, "height": 50},
        ],
        virtual_screen={"left": 0, "top": 0, "width": 3840, "height": 1080},
        monitors=[
            {"left": 0, "top": 0, "width": 1920, "height": 1080},
            {"left": 1920, "top": 0, "width": 1920, "height": 1080},
        ],
    )
    by_handle = {w["native_handle"]: w for w in windows}
    assert by_handle[10]["is_shell"] is True
    assert by_handle[10]["movable"] is False
    assert by_handle[11]["is_popup"] is True
    assert by_handle[11]["movable"] is False
    assert by_handle[12]["is_brave"] is False
    assert by_handle[12]["movable"] is True
    assert by_handle[12]["porta_qui_candidate"] is True
    assert by_handle[12]["monitor_index"] == 1
    assert by_handle[12]["inside_virtual_screen"] is True
    assert by_handle[13]["movable"] is False
    # Same input, shuffled: identical output order.
    again = annotate_windows(list(reversed(windows)))
    assert [w["native_handle"] for w in again] == [
        w["native_handle"] for w in windows]


def _good_tree() -> dict:
    elements, _ = dedupe_elements([
        {"id": f"m{i}", "name": f"Voce {i}", "role": "MenuItem",
         "automation_id": "", "source": "popup", "x": 100,
         "y": 100 + i * 30, "width": 220, "height": 28,
         "enabled": True, "offscreen": False, "patterns": ["Invoke"]}
        for i in range(10)
    ])
    return {
        "supported": True, "elements": elements, "raw_count": 10,
        "scan_raw_count": 10, "truncated": False,
        "windows": annotate_windows([
            {"title": "Impostazioni", "native_handle": 222,
             "class_name": "ApplicationFrameWindow",
             "x": 0, "y": 0, "width": 900, "height": 700}]),
        "diagnostics": {"renderable": 10},
    }


def test_merge_partial_tree_hysteresis() -> None:
    previous = _good_tree()
    partial = {
        "supported": True, "elements": [], "raw_count": 0,
        "scan_raw_count": 0, "truncated": True,
        "truncation_reasons": ["budget:popup"], "windows": [],
        "diagnostics": {"renderable": 0},
    }
    merged = merge_partial_tree(partial, previous, previous_age_s=2.0)
    assert merged["is_partial"] is True
    assert len(merged["elements"]) == 10
    assert all(e["carried_over"] and e["element_age_ms"] == 2000
               for e in merged["elements"])
    assert len(merged["windows"]) == 1
    assert merged["windows"][0]["carried_over"] is True
    diag = merged["diagnostics"]
    assert diag["carried_elements"] == 10 and diag["carried_windows"] == 1
    assert "truncated" in diag["merge_reasons"]
    assert "windows_empty" in diag["merge_reasons"]

    # v40: uno scan vuoto non e' mai "complete" affidabile su desktop
    # interattivo: porta gli elementi precedenti e dichiara empty_scan.
    complete = dict(partial, truncated=False, truncation_reasons=[],
                    windows=previous["windows"])
    trusted = merge_partial_tree(complete, previous, previous_age_s=1.0)
    assert len(trusted["elements"]) == 10
    assert trusted["is_partial"] is True
    assert "empty_scan" in trusted["diagnostics"]["merge_reasons"]

    # Menu items stop carrying after the short menu window; windows
    # keep carrying longer (Porta qui stability).
    late = merge_partial_tree(partial, previous, previous_age_s=6.0)
    assert late["elements"] == [] and len(late["windows"]) == 1
    expired = merge_partial_tree(partial, previous, previous_age_s=20.0)
    assert expired["elements"] == [] and expired["windows"] == []

    # Repeated partial scans cannot keep a ghost alive forever: the
    # carried age accumulates across merges and then expires.
    chain = merge_partial_tree(partial, previous, previous_age_s=3.0)
    assert len(chain["elements"]) == 10
    chain2 = merge_partial_tree(partial, chain, previous_age_s=3.0)
    assert chain2["elements"] == []  # 3s + 3s > menu carry window
    assert len(chain2["windows"]) == 1


def test_partial_scan_never_zeroes_ui(tmp: Path) -> None:
    harness = Harness(tmp, ["partial_seq"], fresh_ttl=2.0, stale_ttl=15.0)
    client = harness.client
    first = client.tree()
    # 10 offscreen popup MenuItems: raw and renderable (list mode).
    assert first["raw_count"] == 10
    assert first["diagnostics"]["renderable"] == 10
    assert first["diagnostics"]["render_modes"] == {"list": 10}
    assert first["freshness"] == "fresh"
    assert [w["title"] for w in first["windows"]] == [
        "Brave", "Impostazioni"]
    assert first["windows"][1]["monitor_index"] == 0
    assert first["monitors"][1]["left"] == 1920

    harness.now[0] += 3.0
    second = client.tree(force_refresh=True)
    # Truncated scan with 0 renderable / no windows must not blank
    # the overlay or Porta qui: previous items carry, flagged.
    assert second["is_partial"] is True
    assert second["freshness"] == "partial"
    assert second["scan_raw_count"] == 1
    carried = [e for e in second["elements"] if e.get("carried_over")]
    assert len(carried) == 10
    assert all(e["element_age_ms"] == 3000 for e in carried)
    assert [w["title"] for w in second["windows"]] == [
        "Brave", "Impostazioni"]
    assert all(w["carried_over"] for w in second["windows"])
    assert second["diagnostics"]["carried_elements"] == 10
    assert second["scan_seq"] == 2
    assert second["data_age_ms"] == 1200  # age 0 + elapsed_ms
    assert second["scanned_at_ms"] == 1_700_000_003_000

    harness.now[0] += 3.0
    third = client.tree(force_refresh=True)
    # Complete scan: menu really closed, carried items drop at once.
    assert third["is_partial"] is False and third["freshness"] == "fresh"
    assert not [e for e in third["elements"] if e.get("carried_over")]
    start = find_elements(third, name="Start", role="Button")
    assert len(start) == 1 and start[0]["render_mode"] == "list"

    harness.now[0] += 3.0
    # Anche one-shot vuoto: empty_scan dichiarato, cache carried partial.
    harness.one_shot_result = {
        "supported": True, "platform": "Windows", "focused": None,
        "elements": [], "windows": [], "truncated": True, "debug": []}
    fourth = client.tree(force_refresh=True)
    # Empty truncated scan after that: shell + windows carry again.
    assert fourth["is_partial"] is True
    names = {e["display_name"] for e in fourth["elements"]}
    assert names == {"Start", "Brave"}
    assert len(fourth["windows"]) == 2
    status = client.status()
    assert status["scan_seq"] == 4 and status["is_partial"] is True
    assert status["freshness"] == "partial"
    client.close()


def test_invoke_expected_bounds_and_error_invalidation(tmp: Path) -> None:
    harness = Harness(tmp, ["ok"])
    client = harness.client
    client.tree()
    result = client.invoke("Apri", "MenuItem")
    params = result["params"]
    # Bounds seen in the tree travel with the invoke so the worker's
    # coordinate fallback can refuse if the control moved.
    assert params["expected_x"] == 10 and params["expected_y"] == 20
    assert params["expected_width"] == 180
    assert params["expected_height"] == 24
    client.close()

    # A deterministic invoke error still invalidates the cache: the
    # UI may have changed even though the invoke reported failure.
    harness = Harness(tmp, ["error_invoke"])
    harness.client.tree()
    assert harness.client.status()["cache_age_ms"] is not None
    try:
        harness.client.invoke("Chiudi", "Button")
    except UIAError as exc:
        assert exc.kind == "ambiguous"
    else:
        raise AssertionError("errore ambiguo non propagato")
    assert harness.client.status()["cache_age_ms"] is None
    harness.client.close()


def test_tree_failure_keeps_porta_qui_windows(tmp: Path) -> None:
    harness = Harness(
        tmp, ["ok", "crash_start"], enable_one_shot_fallback=False)
    client = harness.client
    client.tree()
    client.invoke("Apri", "MenuItem")  # invalidates elements, not windows
    client.close()
    harness.now[0] += 5.0
    failed = client.tree(force_refresh=True)
    assert failed["supported"] is False and failed["elements"] == []
    assert failed["freshness"] == "stale" and failed["is_partial"] is True
    assert failed["diagnostics"]["merge_reasons"] == ["scan_failed"]
    client.close()

def main() -> int:
    test_script_content()
    test_parse_response_lines()
    test_find_elements()
    test_dedupe_elements()
    test_annotate_windows_keeps_brave_flagged()
    test_render_modes_monitors_and_upgrade()
    test_annotate_windows_shell_popup_and_title_heuristic()
    test_merge_partial_tree_hysteresis()
    test_non_windows()
    with tempfile.TemporaryDirectory() as tmp:
        test_tree_cache_swr_and_invoke(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_restart_after_crash_and_garbage(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_timeout_no_retry_no_one_shot(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_cooldown_skips_respawn(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_invoke_fallback_only_before_send(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_invoke_deterministic_error_no_fallback(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_invoke_validation_and_one_shot_timeout(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_tree_failure_shape(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_tree_postprocess_dedup_windows_budget(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_partial_scan_never_zeroes_ui(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_invoke_expected_bounds_and_error_invalidation(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_tree_failure_keeps_porta_qui_windows(Path(tmp))
    print("test_uia_module: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
