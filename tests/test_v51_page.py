#!/usr/bin/env python3
"""Regressioni v51 polish UI overlay (audit v50 PASS 21/21).

Discrepanze visive coperte:
- Porta qui 4 pulsanti sopra ricerca/intestazione Explorer:
  una chip collassata + dropdown temporaneo, placement che evita
  header finestre/taskbar/pannelli;
- pill Rete sul bordo taskbar: shell stack sopra taskbar con
  margine, cap 4;
- Output copre launcher: launcher App collassato in alto a
  sinistra, Output piu' stretto/basso;
- status transitorio budget/stale: essenziale solo se persiste;
- toggle Overlay persistito per uso classico senza overlay.
Desktop dominante e toolbar sottile preservati.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
SCRIPT = re.search(r"<script>(.*)</script>", PAGE, re.S).group(1)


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


def test_version_and_classic_ui() -> None:
    assert "<title>MUSE//CONTROL v76</title>" in PAGE
    assert "PAGE_VERSION = 'v76'" in PAGE
    assert "CONTRACT_VERSION = 'v76.1'" in PAGE
    assert 'id="wsToggleOverlay"' in PAGE
    assert "muse-control-overlay-v76" in PAGE
    assert "body.overlay-off :is(#semantic, #moveHere)" in PAGE
    # Toolbar sottile e stage pieno preservati.
    assert "#workspace.compact { height:40px; }" in PAGE
    assert "#stage { position:fixed; inset:0;" in PAGE


def test_collapsible_stacks_wiring() -> None:
    for name in ("overlayStackPlacement", "reservedOverlayRects",
                 "makeStackSummary", "makeStackPanel",
                 "collapseOverlayStacks", "shellStackTop",
                 "stableStatusWarning", "overlaySummaryLabel"):
        assert f"function {name}(" in PAGE, name
    render = _function_source("renderSemantic")
    # Una chip per gruppo a riposo, dropdown solo espanso.
    assert "makeStackSummary('Bring here'" in render
    assert "makeStackSummary('Desktop'" in render
    assert "makeStackSummary('App'" in render
    assert "makeStackSummary('Menu'" in render
    assert "makeStackPanel('right', rightStackTop + 24)" in render
    assert "makeStackPanel('left', desktopSlotTop + 24)" in render  # v53 slot solver
    # Placement anti-header/taskbar e shell sopra taskbar.
    assert "reservedOverlayRects(view, wsBottom)" in render
    assert "overlayStackPlacement({" in render
    assert "shellStackTop(window.innerHeight, shellStackRows," in render  # v53 riserva fascia taskbar
    assert "shellStackRows >= 4" in render
    # Menu collassato cap 8, espanso 24.
    assert "const menuCap = menuStackExpanded ? 24 : 8;" in render
    # Niente launcher in basso sotto Output.
    assert "statusHeight + 18 + index * 22" not in PAGE
    # Chip fisso Porta qui soppresso con summary visibile.
    move_here = _function_source("updateMoveHere")
    assert "!portaQuiSummaryVisible" in move_here
    assert "overlayEnabled" in move_here
    # Esc richiude dropdown prima dei pannelli.
    close_top = _function_source("closeTopTemporaryPanel")
    assert "collapseOverlayStacks()" in close_top
    # Output piu' stretto/basso.
    assert "width:min(340px,calc(100vw - 16px))" in PAGE  # v75 compact output
    assert "bottom:64px" in PAGE


def test_status_stable_wiring() -> None:
    status = _function_source("setStatus")
    assert "stableStatusWarning(" in status
    assert "stableWarning.show && semanticComplete === false" in status
    assert "stableWarning.show && semanticError" in status
    assert "overlay off (◉ in toolbar)" in status
    assert "collapsed" in status


def test_node_v53_behavior() -> None:
    node = shutil.which("node") or shutil.which("nodejs")
    if not node:
        print("skip: node non disponibile")
        return
    functions = [
        "finiteOrNull", "asObject", "asObjectArray", "fmtText",
        "fmtCount", "rectsOverlap", "overlayStackPlacement",
        "shellStackTop", "stableStatusWarning",
        "overlaySummaryLabel",
    ]
    harness = "\n".join(_function_source(name) for name in functions)
    harness += r"""
const assert = require('node:assert');

// Explorer a destra: header ricerca/intestazione fino a y=180.
// La pila Porta qui/menu deve partire sotto, non sopra.
let placement = overlayStackPlacement({
  top:54, bottomLimit:760, rowHeight:22, rows:8,
  x:1040, width:224,
  reserved:[
    {x:0, y:0, width:1280, height:50},
    {x:700, y:54, width:572, height:126},
    {x:0, y:744, width:1280, height:56},
  ]});
assert.strictEqual(placement.top, 186);
assert.strictEqual(placement.overlaps, false);
assert.ok(placement.maxRows >= 8);

// Header a sinistra: Desktop/App scendono sotto l'header.
placement = overlayStackPlacement({
  top:54, bottomLimit:760, rowHeight:22, rows:3,
  x:8, width:210,
  reserved:[{x:0, y:54, width:640, height:104}]});
assert.strictEqual(placement.top, 164);
assert.strictEqual(placement.overlaps, false);

// Nessuno spazio vero: collassa dichiarato, mai pila libera.
placement = overlayStackPlacement({
  top:54, bottomLimit:120, rowHeight:22, rows:8,
  x:1040, width:224,
  reserved:[{x:700, y:40, width:572, height:200}]});
assert.strictEqual(placement.collapsed, true);

// Pill shell Rete: sopra taskbar (64px riserva), cresce in alto.
assert.strictEqual(shellStackTop(800, 0), 714);
assert.strictEqual(shellStackTop(800, 1), 692);
assert.ok(shellStackTop(800, 3) + 18 <= 800 - 56);

// Status: budget/stale transitorio nascosto, persistente mostrato.
let warning = stableStatusWarning('budget:shell', null, 1000);
assert.strictEqual(warning.show, false);
warning = stableStatusWarning('budget:shell', warning.state, 4000);
assert.strictEqual(warning.show, false);
warning = stableStatusWarning('budget:shell', warning.state, 7001);
assert.strictEqual(warning.show, true);
// Cambio motivo: timer riparte, niente lampeggio.
warning = stableStatusWarning('stale', warning.state, 7100);
assert.strictEqual(warning.show, false);
warning = stableStatusWarning('', warning.state, 20000);
assert.strictEqual(warning.show, false);

assert.strictEqual(overlaySummaryLabel('Porta qui', 4, false),
  'Porta qui (4) ▸');
assert.strictEqual(overlaySummaryLabel('Desktop', 14, true),
  'Desktop (14) ▾');
console.log('node harness v53 ok');
"""
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "v53.js"
        script.write_text(harness, encoding="utf-8")
        result = subprocess.run(
            [node, str(script)], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "node harness v53 ok" in result.stdout


if __name__ == "__main__":
    for _name, _fn in sorted(list(globals().items())):
        if _name.startswith("test_") and callable(_fn):
            _fn()
            print(_name, "ok")
