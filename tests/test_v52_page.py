#!/usr/bin/env python3
"""Regressioni v53: difetti UI reali v51 (audit PASS 21/21).

- App chip sovrapponeva placeholder Desktop (testo tagliato,
  barra 320px vuota): slot solver sequenziale + larghezza testo.
- Status "overlay nascosto" stale dopo toggle on: nota derivata
  dallo stato corrente + scan fresco al toggle.
- Chip Menu dichiarata ma assente: descrizioni oneste (solo voci
  extra oltre tetto).
- Selftest report v50 stale in pagina v51: version-stale server/
  pagina/audit con trigger quick.
- Status bar nella fascia taskbar: offset sopra la fascia
  scalata dell'immagine.
"""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
SCRIPT = re.search(r"<script>(.*)</script>", PAGE, re.S).group(1)

import muse_agent_audit as audit  # noqa: E402
import muse_workspace  # noqa: E402


def _function_source(name: str) -> str:
    i = SCRIPT.index(f"function {name}(")
    paren = SCRIPT.index("(", i)
    depth_paren = 0
    k = paren
    while k < len(SCRIPT):
        if SCRIPT[k] == "(":
            depth_paren += 1
        elif SCRIPT[k] == ")":
            depth_paren -= 1
            if depth_paren == 0:
                break
        k += 1
    j = SCRIPT.index("{", k)
    depth = 0
    k = j
    while k < len(SCRIPT):
        char = SCRIPT[k]
        nxt = SCRIPT[k + 1] if k + 1 < len(SCRIPT) else ""
        if char in "'\"`":
            quote = char
            k += 1
            while k < len(SCRIPT):
                if SCRIPT[k] == "\\":
                    k += 2
                    continue
                if SCRIPT[k] == quote:
                    break
                k += 1
        elif char == "/" and nxt == "/":
            while k < len(SCRIPT) and SCRIPT[k] != "\n":
                k += 1
            continue
        elif char == "/" and nxt == "*":
            k = SCRIPT.index("*/", k) + 1
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return SCRIPT[i:k + 1]
        k += 1
    raise AssertionError(f"funzione {name} non chiusa")


def test_version_and_honest_menu_descriptions() -> None:
    assert "<title>MUSE//CONTROL v80</title>" in PAGE
    assert "PAGE_VERSION = 'v80'" in PAGE
    assert "CONTRACT_VERSION = 'v80.1'" in PAGE
    # v55: HUD solo recupero, overlay off di default; chip Menu
    # resta solo-extra quando l'overlay recupero e' acceso.
    assert "Menu only extra items over the cap" in PAGE
    assert "recovery dot only" in PAGE or "Recovery dot" in PAGE
    render = _function_source("renderSemantic")
    assert "if (menuCapOmitted && overlayEnabled" in render


def test_chip_slot_and_placeholder_wiring() -> None:
    render = _function_source("renderSemantic")
    assert "chipSlotLayout(leftStackTop" in render
    assert "appSlotTop" in render
    assert "desktopSlotTop" in render
    assert "stackPlaceholder" in render
    # Niente barra fissa 320px vuota sul placeholder.
    assert "placeholder.style.width = 'min(320px" not in PAGE
    assert "#semantic button.chip.stackPlaceholder" in PAGE
    assert "width:auto; max-width:min(320px" in PAGE


def test_status_taskbar_and_toggle_wiring() -> None:
    render = _function_source("renderSemantic")
    assert "taskbarBandTop(window.innerHeight, imageBottom" in render
    assert "statusBottomOffset(window.innerHeight, imageBottom" in render
    assert "statusEl.style.bottom" in render
    status = _function_source("setStatus")
    assert "overlay nascosto" not in status
    assert "counts from last fresh scan; overlay off" in status
    assert "semantic controls waiting for a fresh scan" in status
    assert "overlay on" in status
    # Toggle on: status immediato + scan fresco.
    assert "if (overlayEnabled) refreshSemantic(true)" in PAGE
    assert "semanticSignature = '';\n  renderSemantic();\n  setStatus();" in PAGE


def test_selftest_version_stale_page_wiring() -> None:
    assert "function selftestVersionState(" in PAGE
    assert "function maybeTriggerSelftestQuick(" in PAGE
    assert "maybeTriggerSelftestQuick(info)" in PAGE
    assert "STALE for" in PAGE
    assert "selftestQuickTriggerKey" in PAGE


def test_node_v53_behavior() -> None:
    node = shutil.which("node") or shutil.which("nodejs")
    if not node:
        print("skip: node non disponibile")
        return
    functions = [
        "finiteOrNull", "asObject", "asObjectArray", "fmtText",
        "fmtCount", "chipSlotLayout", "taskbarBandTop",
        "statusBottomOffset", "selftestVersionState",
    ]
    harness = "\n".join(_function_source(name) for name in functions)
    harness += r"""
const assert = require('node:assert');
// Placeholder Desktop + App: slot sequenziali, mai sovrapposti.
let slots = chipSlotLayout(54, [
  {id:'desktop', height:24}, {id:'app', height:20}]);
assert.strictEqual(slots.desktop.top, 54);
assert.strictEqual(slots.app.top, 82);
assert.ok(slots.app.top >= slots.desktop.bottom);
// Desktop espanso con pannello: App sotto il pannello.
slots = chipSlotLayout(54, [
  {id:'desktop', height:24 + 180 + 4}, {id:'app', height:20}]);
assert.strictEqual(slots.app.top, 54 + 208 + 4);
// Senza Desktop: App primo slot, nessun buco.
slots = chipSlotLayout(54, [
  {id:'desktop', height:0}, {id:'app', height:20}]);
assert.strictEqual(slots.app.top, 54);
// Fascia taskbar: viewport 768, immagine piena 1920x1080
// scalata 0.711 -> fascia ~40px, status sopra (bottom 48).
assert.strictEqual(taskbarBandTop(768, 768, 768/1080), 728);
assert.strictEqual(statusBottomOffset(768, 768, 768/1080), 48);
// Letterbox: immagine finisce a 700, status sopra fascia e
// sopra il bordo viewport con margine.
assert.ok(statusBottomOffset(800, 700, 0.65) >= 800 - 700 + 40);
// Selftest altra versione = stale anche se PASS.
let state = selftestVersionState(
  {status:'pass', app_version:'v50'}, 'v53');
assert.strictEqual(state.versionStale, true);
assert.strictEqual(state.stale, true);
state = selftestVersionState(
  {status:'pass', app_version:'v53'}, 'v53');
assert.strictEqual(state.versionStale, false);
state = selftestVersionState(
  {status:'pass', app_version:'v53', version_stale:true}, 'v53');
assert.strictEqual(state.versionStale, true);
console.log('node harness v53 ok');
"""
    with tempfile.TemporaryDirectory() as tmp:
        script = pathlib.Path(tmp) / "v53.js"
        script.write_text(harness, encoding="utf-8")
        result = subprocess.run(
            [node, str(script)], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "node harness v53 ok" in result.stdout


def test_selftest_version_stale_server_and_audit() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        report_dir = root / "latest"
        report_dir.mkdir()
        old = {"status": "pass", "ok": True, "mode": "quick",
               "app_version": "v50",
               "steps": [{"name": "x", "exit": 0}],
               "heartbeat_at": time.time(),
               "finished_at": "2026-12-13T18:00:00",
               "report_dir": str(report_dir)}
        (report_dir / "report.json").write_text(
            json.dumps(old), encoding="utf-8")
        status = muse_workspace.selftest_status(
            report_dir, expected_app_version="v53")
        assert status["version_stale"] is True, status
        assert status["stale"] is True
        assert status["heartbeat_stale"] is False
        assert status["app_version"] == "v50"
        assert status["expected_app_version"] == "v53"
        assert "stale for v53" in status["summary"]

        app = root / "app"
        (app / "src").mkdir(parents=True)
        for name in ("agent.py", "muse_agent_audit.py",
                     "muse_workspace.py"):
            (app / "src" / name).write_text("# x\n", encoding="utf-8")

        class Agent(audit.AuditMixin):
            def __init__(self):
                self.config = types.SimpleNamespace(
                    roots=[root], monitor="1", enable_input=True,
                    enable_write=True, enable_scripts=True,
                    enable_clipboard=True)
                self.pressed_buttons = set()
                self.pressed_keys = set()
                self.last_input_at = 1000.0

            def physical_input_state(self):
                return {"physical_armed": False,
                        "input_enabled": True}

            def status(self):
                return {"app": "MUSE//CONTROL",
                        "app_version": "v53",
                        "contract_version": "v53.1",
                        "build_hash": "test", "system": "Windows",
                        "monitor": "1", "selected_monitor": "1",
                        "base_root": str(root),
                        "roots": [str(root)],
                        "app_root": str(app),
                        "supported_actions": ["selftest_status"]}

            def selftest_status(self, declared_dir=""):
                return muse_workspace.selftest_status(
                    declared_dir or report_dir,
                    expected_app_version="v53")

            def selftest_quick(self, declared_dir=""):
                return muse_workspace.run_selftest_quick(
                    declared_dir or report_dir, app_version="v53",
                    app_root=app, source="audit-test")

        report = Agent().audit_run_sync(
            {"checks": ["selftest_report", "no_side_effects"]})
        check = {c["id"]: c for c in report["checks"]}[
            "selftest_report"]
        assert check["status"] == "pass", check
        assert check["details"]["generated"] is True
        assert check["details"]["previous"]["version_stale"] is True
        assert check["details"]["previous"]["app_version"] == "v50"
        assert check["details"]["app_version"] == "v53"
        assert check["details"]["version_stale"] is False
        assert "v50 stale for v53" in check["summary"]


if __name__ == "__main__":
    for _name, _fn in sorted(list(globals().items())):
        if _name.startswith("test_") and callable(_fn):
            _fn()
            print(_name, "ok")
