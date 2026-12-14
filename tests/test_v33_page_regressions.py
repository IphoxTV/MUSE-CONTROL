#!/usr/bin/env python3
"""Regressioni v33 lato pagina (FAIL v32):

- hover "Nuovo" covered/sottomenu: overlay che copre/ruba hover;
- dedup dup1/dup2, etichette/conteggi instabili, complete=false;
- WASAPI dispositivo [object Object], canali n/d;
- combobox monitor desync;
- clipboard che riempie l'editor file (rischio salvataggio);
- formattazione oggetti/conteggi similari.

Test statici sulla pagina + estrazione Node delle funzioni pure
(fmtText/fmtCount/fmtBool/dedup/hover payload/audioSummary/humanValue)
eseguite davvero, se node è disponibile.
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


def _segment(start: str, end: str) -> str:
    i = SCRIPT.index(start)
    j = SCRIPT.index(end, i)
    return SCRIPT[i:j]


def _function_source(name: str) -> str:
    """Estrae una function declaration con bilanciamento graffe."""
    i = SCRIPT.index(f"function {name}(")
    j = SCRIPT.index("{", i)
    depth = 0
    for k in range(j, len(SCRIPT)):
        char = SCRIPT[k]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return SCRIPT[i:k + 1]
    raise AssertionError(f"funzione {name} non chiusa")


# ---------------------------------------------------------------- hover
def test_hover_overlay_does_not_cover_or_steal() -> None:
    # Contenitori posizionati: sotto e senza pointer-events (non coprono
    # "Nuovo", non rubano hover/click ai figli).
    assert "container-non-stealing" in PAGE
    assert "button.style.pointerEvents = 'none'" in PAGE
    assert "CONTAINER_ROLES" in PAGE
    # Z-order: menu sopra, extra overlay sotto.
    assert "cand.menuLike ? 50" in PAGE
    assert "summary.style.zIndex = '80'" in PAGE or "z-index:90" in PAGE
    # Con popup aperto extra overlay e moveHere non renderizzati.
    assert "popupMenuOpen" in PAGE
    assert "!regionView && desktopHere && !popupMenuOpen" in PAGE
    assert "!regionView && !popupMenuOpen" in PAGE
    assert "foregroundOutside && !popupMenuOpen" in PAGE
    # Pointermove sopra pulsante semantico inoltra la posizione reale:
    # niente early-return che fermava l'hover al centro del mouseenter.
    move = _segment("stage.addEventListener('pointermove'",
                    "function endPointer")
    assert "isSemanticTarget(event) && !dragging) return" not in move
    assert "pendingMove = {...point, monitor}" in move


def test_semantic_hover_payload_and_dwell_fallback() -> None:
    # Payload predisposto ma inviato solo se il server dichiara
    # semantic_hover in supported_actions; v40 niente fallback
    # mouse_move da hover: solo cursore virtuale + dwell/refresh.
    assert "buildSemanticHoverPayload" in PAGE
    assert "action: 'semantic_hover'" in PAGE
    assert "expand_submenu: true" in PAGE
    assert "dwell_ms: 450" in PAGE
    assert "serverSupportsSemanticHover" in PAGE
    assert "supported_actions" in PAGE
    assert "if (serverSupportsSemanticHover &&" in PAGE
    hover = _segment("function noteSemanticHover(", "function noteSemanticHoverLeave")
    assert "pendingMove" not in hover and "flushMove" not in hover
    assert "moveMuseCursor(center, label)" in hover
    assert "[450, 1000]" in hover
    assert "refreshSemantic(true)" in hover
    assert "semantic_invoke" not in hover
    assert "semantic_click" not in hover
    # Dwell non resettato dal render che ricrea il pulsante, grazia
    # sul mouseleave da nodo rimosso.
    assert "key === hoveredSemanticKey" in hover
    assert "hoverClearTimer" in PAGE
    assert "noteSemanticHoverLeave" in PAGE


# ---------------------------------------------------------------- dedup
def test_dedup_stable_labels_counts_complete() -> None:
    assert "isVisualDuplicate" in PAGE
    assert "normalizeLabelKey" in PAGE
    # Ordinamento deterministico completo (sopravvissuto e omonimi
    # non dipendono dall'ordine dello scan).
    sort = _segment("candidates.sort(", "const placed")
    for tiebreak in ("keyLabel.localeCompare", "relY - b.relY",
                     "automation_id.localeCompare",
                     "element_id.localeCompare", "native_handle"):
        assert tiebreak in sort, tiebreak
    # Omonimi distinti disambiguati stabilmente in aria-label.
    assert "(item ${sameLabelPlaced + 1})" in PAGE
    # Firma insensibile all'ordine degli elementi.
    assert PAGE.count("])).sort()") >= 3
    # Conteggi normalizzati/monotoni, denominatore mai sotto i resi.
    assert "fmtCount(ui.element_count" in PAGE
    assert "inconsistent counts" in PAGE  # v43: niente Math.max maschera
    # complete tri-stato: "false" stringa non è true; una sola
    # formulazione stabile per complete=false.
    assert "fmtBool(ui.complete)" in PAGE
    assert "Boolean(ui.complete)" not in PAGE
    assert "Incomplete UI (complete=false" in PAGE
    assert "no reason provided by the server" in PAGE


# ------------------------------------------------------- WASAPI / oggetti
def test_wasapi_and_object_formatting_static() -> None:
    assert "deviceNameOf(r)" in PAGE
    assert "fmtChannels(r)" in PAGE
    assert "${device}" in PAGE
    # Forme che producevano [object Object] / canali grezzi: vietate.
    assert "r.device_name || r.device ||" not in PAGE
    assert "r.channels ??" not in PAGE
    assert "media.audio_device || media.device_name" not in PAGE
    assert "String(item.name" not in PAGE
    assert "String(win.title" not in PAGE
    assert "String(file.name" not in PAGE
    for helper in ("function fmtText(", "function fmtCount(",
                   "function fmtBool(", "function deviceNameOf(",
                   "function fmtChannels("):
        assert helper in PAGE, helper


# ------------------------------------------------------------- monitor
def test_monitor_combobox_no_desync() -> None:
    assert "pendingMonitorValue" in PAGE
    assert "function syncMonitorSelect(" in PAGE
    # Valore fuori elenco: opzione esplicita, mai select sul primo
    # monitor mentre stream/status mostrano un altro.
    assert "(not in server list)" in PAGE
    # Non ricostruire/rubare la scelta mentre l'utente la usa.
    assert "userChoosing" in PAGE
    assert "document.activeElement === select" in PAGE
    # Errore switch: revert della combobox sul monitor corrente.
    switch = _segment("async function switchMonitor(",
                      "function cycleMonitor")
    assert "pendingMonitorValue = null" in switch
    assert "syncMonitorSelect(monitor)" in switch
    # Blur riallinea, pulsante/change senza switch ridondante.
    assert "$('wsMonitor').addEventListener('blur'" in PAGE
    assert "no redundant switch" in PAGE
    # 'primary' normalizzato sul numero del monitor principale.
    assert "function normalizeMonitorValue(" in PAGE


# ------------------------------------------------------------ clipboard
def test_clipboard_separated_from_file_editor() -> None:
    assert 'id="wsClipArea"' in PAGE
    assert 'id="wsClipWrap"' in PAGE
    assert 'id="wsClipToEditor"' in PAGE
    get = _segment("$('wsClipGet').addEventListener",
                   "$('wsClipSet').addEventListener")
    # La lettura clipboard non tocca editor file/sha/percorso.
    assert "setEditorContent" not in get
    assert "wsSha = ''" not in get
    assert "guardEditorOverwrite" not in get
    assert "$('wsClipArea').value = result.clipboard" in get
    assert "fmtCount(result.shown_chars" in get
    set_clip = _segment("$('wsClipSet').addEventListener",
                        "$('wsClipToEditor').addEventListener")
    # Scrivi clipboard: mai fallback sull'editor file.
    assert "wsText.value" not in set_clip
    to_editor = _segment("$('wsClipToEditor').addEventListener",
                         "function freezeLastFrame")
    assert "guardEditorOverwrite('clipboard-to-editor')" in to_editor
    assert "'clipboard', ''" in to_editor


def test_save_protection_by_editor_source() -> None:
    assert "let editorSource" in PAGE
    save = _segment("$('wsSave').addEventListener",
                    "$('wsReplace').addEventListener")
    for risk in ("editorSource === 'clipboard'",
                 "editorSource === 'multi'",
                 "editorSource === 'file-truncated'",
                 "saveConfirmArmed", "Save NOT executed",
                 "without sha check"):
        assert risk in save, risk
    # Sorgenti marcate ai punti di caricamento.
    assert "'file-truncated', canonicalPath" in PAGE
    assert "'multi', ''" in PAGE
    assert "'file', canonicalPath" in PAGE
    # Testo/percorso cambiati disarmano la conferma.
    assert PAGE.count("saveConfirmArmed = '';") >= 3


# ------------------------------------------------------------ Node puro
def _node_harness() -> str:
    functions = [
        "fmtText", "fmtCount", "fmtBool", "deviceNameOf", "fmtChannels",
        "normalizeLabelKey", "parseError", "cleanLabel",
        "semanticIdentity", "semanticIdentityKey",
        "buildSemanticHoverPayload", "isVisualDuplicate",
        "humanValue", "audioSummary",
    ]
    labels = re.search(r"const FIELD_LABELS = \{.*?\n\};", SCRIPT, re.S)
    assert labels, "FIELD_LABELS non trovato"
    parts = [
        "'use strict';",
        "let monitor = '2';",
        "const fmtAge = () => 'ora';",
        labels.group(0),
        *[_function_source(name) for name in functions],
        r"""
const assert = require('node:assert');

// fmtText: oggetti annidati, array, NaN — mai [object Object]
assert.strictEqual(fmtText({name: 'Speakers', id: 'x'}), 'Speakers');
assert.strictEqual(fmtText({device: {name: 'Cuffie'}}), 'device: Cuffie');
assert.strictEqual(fmtText([{name: 'A'}, {name: 'B'}]), 'A, B');
assert.strictEqual(fmtText(NaN, 'n/d'), 'n/d');
assert.strictEqual(fmtText(null, ''), '');
assert.ok(!fmtText({a: {b: {c: 1}}}).includes('[object'));

// fmtCount / fmtBool
assert.strictEqual(fmtCount('3'), 3);
assert.strictEqual(fmtCount([1, 2]), 2);
assert.strictEqual(fmtCount({count: 4}), 4);
assert.strictEqual(fmtCount({x: 1}, 7), 7);
assert.strictEqual(fmtCount(NaN, 0), 0);
assert.strictEqual(fmtCount(-2, 0), 0);
assert.strictEqual(fmtBool('false'), false);
assert.strictEqual(fmtBool('true'), true);
assert.strictEqual(fmtBool(undefined), null);
assert.strictEqual(fmtBool(0), false);

// WASAPI: device oggetto, canali da channel_peaks / oggetto / assenti
assert.strictEqual(deviceNameOf({device_name: null,
  device: {name: 'Realtek', id: 'id1'}}), 'Realtek');
assert.strictEqual(fmtChannels({channels: null,
  channel_peaks: [0.1, 0.2]}), 2);
assert.strictEqual(fmtChannels({channels: {count: 6}}), 6);
assert.strictEqual(fmtChannels({device: {channels: 2}}), 2);
assert.strictEqual(fmtChannels({}), null);
const audio = audioSummary({peak: 0.5, level_percent: 50,
  device_name: null, device: {name: 'Realtek', id: 'id1'},
  channels: null, channel_peaks: [0.5, 0.4], source: {name: 'WASAPI'}});
assert.ok(audio.includes('device Realtek'), audio);
assert.ok(audio.includes('channels 2'), audio);
assert.ok(!audio.includes('[object'), audio);
const audioNoChannels = audioSummary({peak: 0, device: {id: 'solo-id'}});
assert.ok(audioNoChannels.includes('channels n/a'), audioNoChannels);
assert.ok(!audioNoChannels.includes('[object'), audioNoChannels);
assert.ok(audioSummary({available: false, reason: {message: 'giu'}})
  .includes('giu'));

// Etichette: normalizzazione e cleanLabel con oggetti
assert.strictEqual(normalizeLabelKey('  Nuòvo… '), 'nuovo');
assert.strictEqual(normalizeLabelKey('Apri  con:'), 'apri con');
assert.strictEqual(cleanLabel({name: {name: 'Nuovo'}}), 'Nuovo');
assert.strictEqual(cleanLabel({display_name: '&Nuovo'}), 'Nuovo');

// Hover payload predisposto
const payload = buildSemanticHoverPayload(
  {name: 'Nuovo', role: 'MenuItem', automation_id: 'a1',
   element_id: 'e1', native_handle: 42},
  'Nuovo', {x: 10, y: 20});
assert.deepStrictEqual(payload, {action: 'semantic_hover', name: 'Nuovo',
  role: 'MenuItem', automation_id: 'a1', element_id: 'e1',
  native_handle: 42, source: '',
  bounds: {x: undefined, y: undefined, width: undefined,
           height: undefined},
  x: 10, y: 20, monitor: '2', dwell_ms: 450,
  expand_submenu: true});

// Dedup visivo
function cand(label, x, y, w, h, extra = {}) {
  const item = {role: extra.role || 'MenuItem',
    automation_id: extra.automation_id || '',
    element_id: extra.element_id || '',
    native_handle: extra.native_handle || 0};
  return {item, label, relX: x, relY: y, w, h,
    menuLike: extra.menuLike !== false,
    noPosition: Boolean(extra.noPosition),
    keyLabel: normalizeLabelKey(label),
    identity: semanticIdentity(item, label)};
}
const nuovo = cand('Nuovo', 100, 100, 200, 24);
// Text figlio sovrapposto, stessa etichetta: duplicato (covered)
assert.strictEqual(isVisualDuplicate(
  cand('Nuovo', 110, 102, 80, 20, {role: 'Text'}), [nuovo]), true);
// Copia noPosition del posizionato: duplicato (dup1/dup2)
assert.strictEqual(isVisualDuplicate(
  cand('Nuovo', 0, 0, 220, 22, {noPosition: true}), [nuovo]), true);
// Due noPosition omonimi senza identità: duplicato
assert.strictEqual(isVisualDuplicate(
  cand('Start', 0, 0, 220, 22, {noPosition: true}),
  [cand('Start', 0, 0, 220, 22, {noPosition: true})]), true);
// Voci menu omonime con identità distinte: entrambe restano
assert.strictEqual(isVisualDuplicate(
  cand('Apri', 0, 0, 220, 22, {noPosition: true, element_id: 'e2'}),
  [cand('Apri', 0, 0, 220, 22, {noPosition: true, element_id: 'e1'})]),
  false);
// Stessa identità forte anche con etichetta diversa: duplicato
assert.strictEqual(isVisualDuplicate(
  cand('Altro', 500, 500, 100, 20, {element_id: 'e9'}),
  [cand('Nuovo', 100, 100, 200, 24, {element_id: 'e9'})]), true);
// Omonimi lontani e distinti: restano
assert.strictEqual(isVisualDuplicate(
  cand('Nuovo', 800, 600, 200, 24), [nuovo]), false);
// Accenti/punteggiatura non creano un duplicato nuovo
assert.strictEqual(isVisualDuplicate(
  cand('Nuòvo…', 105, 101, 190, 24), [nuovo]), true);

// humanValue: oggetti annidati, array di oggetti, NaN
assert.ok(humanValue({device: {name: 'Realtek', id: 'x'}})
  .includes('Realtek'));
assert.ok(!humanValue([{name: {name: 'A'}}]).includes('[object'));
assert.strictEqual(humanValue(NaN), 'n/a');
assert.strictEqual(parseError({error: {code: 'E1', message: 'boom'}}),
  'boom [E1]');

console.log('node harness v33 ok');
""",
    ]
    return "\n".join(parts)


def test_node_extracted_pure_functions() -> None:
    node = shutil.which("node") or shutil.which("nodejs")
    if not node:
        print("skip: node non disponibile")
        return
    with tempfile.TemporaryDirectory() as tmp:
        harness = Path(tmp) / "harness.js"
        harness.write_text(_node_harness(), encoding="utf-8")
        result = subprocess.run([node, str(harness)],
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "node harness v33 ok" in result.stdout


def test_page_script_syntax_with_node() -> None:
    node = shutil.which("node") or shutil.which("nodejs")
    if not node:
        print("skip: node non disponibile")
        return
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "page.js"
        script.write_text(SCRIPT, encoding="utf-8")
        result = subprocess.run([node, "--check", str(script)],
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def main() -> int:
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    for test in tests:
        test()
        print("ok", test.__name__)
    print(f"v33 page regressions: {len(tests)} ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
