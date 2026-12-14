#!/usr/bin/env python3
"""Regressioni v36 fronte GUI/page/stream/capture/media/social.

Bug corretti e coperti qui:
- primo avvio: azioni guida sempre visibili su viewport bassi/stretti
  (prima sotto il fold, focus trap con preventScroll fuori schermo);
- layout: pile menu/Desktop/Porta qui entro il viewport, stessa pila
  destra (niente sovrapposizioni), launcher sopra lo status reale;
- input coda: mouse_move/semantic_hover non bypassano piu' la coda
  (ordine gesto), slot coalescenti move/hover/type, release/switch/
  crop annullano i pendenti, cap coda, secondo puntatore ignorato,
  wheel deltaMode/frazioni, repeat lettere, keyup Ctrl+lettera,
  beforeinput delete da tastiera virtuale;
- scan complete/stale: stale senza eta' mai complete/fresco, watchdog
  >12 s rimuove tutti i controlli, payload null/non-array tollerati;
- monitor switch serializzato, F2 da pending, reset stato vista,
  'primary' == suo numero per la geometria;
- crop/zoom/export/audio UI: percentuali vuote = 50, re-aim zoom
  regione, crop anti-doppio-click, preview social disarmata su
  cambio contesto/scadenza, audio peak='' non e' silenzio;
- performance poll/render: status coalesciato, timeout sul body,
  resize rAF, setStatus senza scritture DOM a vuoto, poll in pausa
  con guida aperta, restart stream piantato;
- errori JS similari: crypto assente non uccide la pagina, metriche
  NaN mai in status, conteggi booleani/hex rifiutati.

Test statici + harness Node che esegue davvero le funzioni estratte
(fmtCount/finiteOrNull/audioSummary/mergeWindows/coda input/safeId).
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


def _segment(start: str, end: str) -> str:
    i = SCRIPT.index(start)
    j = SCRIPT.index(end, i)
    return SCRIPT[i:j]


# ---------------------------------------------------------------- layout
def test_onboarding_actions_always_visible() -> None:
    assert 'class="actions"' in PAGE
    assert "#onboarding .actions" in PAGE
    assert "flex:0 0 auto" in PAGE
    assert "@media (max-height:700px), (max-width:560px)" in PAGE
    assert "80dvh" in PAGE  # v75 compact onboarding cap


def test_overlay_stacks_within_viewport_no_overlap() -> None:
    assert "maxRightRows" in PAGE
    assert "maxDesktopRows" in PAGE
    assert "rightStackRows" in PAGE
    # Menu noPosition e Porta qui condividono la pila destra.
    assert "rightStackTop + (row + 1) * 22" in PAGE
    # Launcher sopra l'altezza reale dello status, non bottom fisso.
    assert "makeStackSummary('App'" in PAGE
    assert "64 + index * 22" not in PAGE
    # Extra soppressi a geometria stale (switch/crop).
    assert "!popupMenuOpen && !geometryStale" in PAGE
    # workspaceBottom letto una volta per render, non in loop.
    render = _segment("function renderSemantic()",
                        "function mergeWindows")
    assert render.count("const wsBottom = workspaceBottom();") == 1
    assert "workspaceBottom() + 8" not in render


def test_error_toast_above_status() -> None:
    assert "bottom:92px" in PAGE


# ------------------------------------------------------------------ input
def test_input_queue_order_and_cancellation_static() -> None:
    assert "cancelPendingInput" in PAGE
    assert "moveSlotEntry" in PAGE and "typeSlotEntry" in PAGE
    assert "hoverSlotEntry" in PAGE
    # Niente bypass coda per move/hover.
    assert "postAction(snapshotMove)" not in PAGE
    assert "postAction(buildSemanticHoverPayload" not in PAGE
    assert "send(buildSemanticHoverPayload" in PAGE
    assert "pendingInputEntries.size >= 120" in PAGE


def test_pointer_wheel_keyboard_edges() -> None:
    assert "Secondo puntatore" in PAGE
    assert "event.deltaMode === 1 ? 40" in PAGE
    assert "event.deltaMode === 2 ? 800" in PAGE
    assert "deleteContentBackward" in PAGE
    assert "lastPhysicalEditKey" in PAGE
    # keyup Ctrl+lettera rilasciato anche se printable al rilascio.
    assert "pressedRemoteKeys.has(event.code || event.key)" in PAGE


# ------------------------------------------------------------- scan/monitor
def test_scan_stale_complete_honest() -> None:
    assert "staleDeclared" in PAGE
    assert "UI scan stale declared by the server" in PAGE
    assert "ageMs > 12000" in PAGE
    assert "controls removed (watchdog)" in PAGE
    assert "asObjectArray(ui.elements)" in PAGE
    assert "asObject(asObject(data).ui)" in PAGE


def test_monitor_switch_serialized_and_reset() -> None:
    assert "switchChain" in PAGE
    assert "switchMonitorNow" in PAGE
    assert "resetViewStateForMonitorChange" in PAGE
    assert "pendingMonitorValue !== null" in PAGE  # base F2
    # Geometria primary == numero.
    assert "!sameMonitor(screen.monitor, monitor)" in PAGE
    assert "!sameMonitor(screen.monitor, requested)" in PAGE
    # Opzioni monitor uniche, niente 'all' duplicato.
    assert "seenNumbers" in PAGE


def test_poll_render_performance() -> None:
    assert "statusInFlight" in PAGE
    # Timeout sul body anche per status/state/screen-info.
    assert "'/api/status?client_id='" in PAGE  # v77 shared tab identity
    assert "fetchJsonWithTimeout('/api/state?client_id='" in PAGE
    assert "fetchJsonWithTimeout(\n      '/api/screen-info" in PAGE
    assert "requestAnimationFrame" in PAGE
    assert "statusEl.textContent !== statusText" in PAGE
    # Poll in pausa con guida aperta, ripresa alla chiusura.
    assert "document.hidden || onboardingOpen" in PAGE
    assert "restartStreamIfStalled" in PAGE
    assert "streamSeq" in PAGE


# ------------------------------------------------------------ crop/media
def test_crop_zoom_export_audio_ui() -> None:
    assert "function zoomPercent" in PAGE
    assert "Number($('wsZoomX').value)" not in PAGE
    assert "reaim" in PAGE
    assert "cropInFlight" in PAGE
    assert "function disarmSocialPreview" in PAGE
    assert "9.5 * 60 * 1000" in PAGE
    assert "audioInFlight" in PAGE
    assert "function resetZoomState" in PAGE


def test_no_undefined_global_class() -> None:
    # crypto mai riferito nudo fuori dal guard typeof.
    assert "typeof crypto !== 'undefined'" in PAGE
    assert "crypto.randomUUID ?" not in PAGE
    assert "function safeId" in PAGE
    assert "function finiteOrNull" in PAGE
    assert "function asObjectArray" in PAGE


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


def test_node_pure_functions_and_queue() -> None:
    node = shutil.which("node") or shutil.which("nodejs")
    if not node:
        print("skip: node non disponibile")
        return
    pure = "\n".join(_function_source(name) for name in [
        "safeId", "finiteOrNull", "asObject", "asObjectArray",
        "fmtText", "fmtCount", "fmtBool", "deviceNameOf", "fmtChannels",
        "normalizeLabelKey", "fmtAge", "audioSummary",
        "cleanWindowTitle", "sameWindowIdentity", "mergeWindows",
        "pruneDesktopFiles", "mergeDesktopFiles",
    ])
    queue_segment = _segment("// Coda input ordinata",
                               "function sameMonitor")
    harness = pure + r"""
const vm = require('vm');
// safeId senza crypto globale: niente ReferenceError.
const sandbox = {Date, Math};
vm.createContext(sandbox);
const idNoCrypto = vm.runInContext(
  `(${safeId.toString()})('cmd')`, sandbox);
if (!String(idNoCrypto).startsWith('cmd-')) {
  throw new Error('safeId senza crypto: ' + idNoCrypto);
}
// Conteggi/metriche rigorosi.
if (fmtCount(true, 9) !== 9) throw new Error('fmtCount(true)');
if (fmtCount('0x10', 9) !== 9) throw new Error('fmtCount hex');
if (fmtCount('', 9) !== 9) throw new Error('fmtCount vuoto');
if (fmtCount('12,0', 9) !== 12) throw new Error('fmtCount decimale');
if (finiteOrNull(NaN) !== null) throw new Error('finiteOrNull NaN');
if (finiteOrNull(Infinity) !== null) throw new Error('finiteOrNull Inf');
if (finiteOrNull('') !== null) throw new Error('finiteOrNull vuoto');
if (finiteOrNull(true) !== null) throw new Error('finiteOrNull bool');
// Audio: peak vuoto non e' silenzio; measured_at in ms non raddoppia.
const audioEmpty = audioSummary({peak:'', level_percent:'', channels:2});
if (audioEmpty.includes('silenzio') || audioEmpty.includes('0,0%')) {
  throw new Error('audio vuoto come silenzio: ' + audioEmpty);
}
if (!audioEmpty.includes('n/a')) throw new Error('audio n/d: ' + audioEmpty);
const audioMs = audioSummary({peak:0.5, measured_at:Date.now()});
if (/min fa/.test(audioMs)) throw new Error('audio measured_at ms: ' + audioMs);
// Merge finestre: handle vs senza handle = stessa finestra.
let windowsSeen = new Map(), windowsList = [];
mergeWindows([{title:'Impostazioni', x:0, y:0, width:800, height:600,
               native_handle:123}], true);
mergeWindows([{title:'Impostazioni', x:0, y:0, width:800, height:600,
               class_name:'ApplicationFrameWindow'}], false);
if (windowsList.length !== 1) {
  throw new Error('dedup handle/no-handle: ' + windowsList.length);
}
// Omonime lontane restano distinte; voci null tollerate.
mergeWindows([null, 'x',
  {title:'Documento', x:0, y:0, width:400, height:300, native_handle:7},
  {title:'Documento', x:1500, y:0, width:400, height:300,
   native_handle:8}], false);
const docs = windowsList.filter(w => w.title === 'Documento');
if (docs.length !== 2) throw new Error('omonime lontane: ' + docs.length);
// Desktop: lista vuota non azzera l'eta' dei file trattenuti.
let desktopSeen = new Map(), desktopFiles = [];
let desktopOmittedCount = 0, desktopUpdatedAt = 0;
mergeDesktopFiles([{name:'a.txt', path:'C:\\\\a.txt'}]);
const updatedAt = desktopUpdatedAt;
desktopUpdatedAt = updatedAt - 5000;
mergeDesktopFiles([]);
if (desktopUpdatedAt !== updatedAt - 5000) {
  throw new Error('desktopUpdatedAt azzerato da lista vuota');
}
if (desktopFiles.length !== 1) throw new Error('desktop grazia persa');
""" + r"""
// ---- Coda input: ordine, coalescing, cancellazione ----
let monitor = '1';
let physicalArmed = true;
let physicalExpiresAt = Date.now() + 60000;
let physicalExpiresIn = 60;
let physicalNoticeAt = 0;
let inputEnabled = true;
function physicalPageAllowed(payload) {
  if (payload.action === 'key' && /alt\+tab/i.test(String(payload.key || ''))) return true;
  return !['click','double_click','mouse_move','mouse_down','mouse_up','scroll','type','key','key_down','key_up','context_menu'].includes(payload.action) || physicalArmed;
}
const harnessTarget = {native_handle:4242, process_name:'notepad.exe', title:'appunti.txt', window_key:'hwnd:4242'};
function typeTargetGate(action, payload) { return {ok:true, identity:harnessTarget}; }
function notePhysicalBlocked(action) { showError('physical_not_armed:' + action); }
function syncPhysicalState() {}
function noteInputResult() {}
let queue = Promise.resolve();
const sent = [];
const delays = {mouse_down:60, type:40};
function showError(message) { sent.push('error:' + message); }
function actionTimeoutMs(payload) { return payload.action === 'direct_click' ? 25000 : 8000; }
async function postAction(payload) {
  const delay = delays[payload.action] || 5;
  await new Promise(resolve => setTimeout(resolve, delay));
  sent.push(payload.action +
    (payload.action === 'mouse_move' ? ':' + payload.x : '') +
    (payload.action === 'type' ? ':' + payload.text : ''));
  return {ok:true};
}
""" + queue_segment + r"""
(async () => {
  // Drag: down lento, move coalesciati, up dopo l'ultimo move.
  const down = send({action:'mouse_down', x:1, y:1});
  send({action:'mouse_move', x:10, y:10}).catch(() => {});
  send({action:'mouse_move', x:20, y:20}).catch(() => {});
  const up = send({action:'mouse_up', x:20, y:20});
  await Promise.all([down, up]);
  const order = sent.join(',');
  if (order !== 'mouse_down,mouse_move:20,mouse_up') {
    throw new Error('ordine drag: ' + order);
  }
  // Type consecutivi pendenti si fondono in un solo invio.
  sent.length = 0;
  const first = send({action:'type', text:'a', type_source:'keyboard', target_identity:{native_handle:4242, process_name:'notepad.exe', title:'appunti.txt', window_key:'hwnd:4242'}});
  send({action:'type', text:'b', type_source:'keyboard', target_identity:{native_handle:4242, process_name:'notepad.exe', title:'appunti.txt', window_key:'hwnd:4242'}}).catch(() => {});
  send({action:'type', text:'c', type_source:'keyboard', target_identity:{native_handle:4242, process_name:'notepad.exe', title:'appunti.txt', window_key:'hwnd:4242'}}).catch(() => {});
  await first;
  await new Promise(resolve => setTimeout(resolve, 30));
  if (sent.join(',') !== 'type:abc') {
    throw new Error('type coalescing: ' + sent.join(','));
  }
  // Release annulla i pendenti non partiti.
  sent.length = 0;
  const slow = send({action:'mouse_down', x:1, y:1});
  send({action:'type', text:'stale', type_source:'keyboard', target_identity:{native_handle:4242, process_name:'notepad.exe', title:'appunti.txt', window_key:'hwnd:4242'}}).catch(() => {});
  const release = send({action:'release_all'});
  await Promise.all([slow, release]);
  if (sent.includes('type:stale')) {
    throw new Error('release non ha annullato pendenti: ' + sent);
  }
  if (sent[sent.length - 1] !== 'release_all') {
    throw new Error('release non ultimo: ' + sent);
  }
  console.log('node harness v36 ok');
})().catch(error => { console.error(error); process.exit(1); });
"""
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "harness.js"
        script.write_text(harness, encoding="utf-8")
        result = subprocess.run([node, str(script)],
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "node harness v36 ok" in result.stdout


def main() -> int:
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    for test in tests:
        test()
        print("ok", test.__name__)
    print(f"v36 page/media regressions: {len(tests)} ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
