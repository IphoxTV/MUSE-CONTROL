#!/usr/bin/env python3
"""Regressioni v50 lato pagina (solo page.html, versione non bumpata).

Discrepanze v50 coperte:
- summary audit pagina 20 pass/1 warn vs report 17 pass/4 warn
  sullo stesso job: conteggio unico dai checks dello snapshot
  (counts/summary/progress dichiarati ignorati se ci sono checks),
  poll single-flight con latch terminale, report scaricato in
  silenzio senza sovrascrivere il riepilogo terminale;
- Porta qui Netflix duplicata 1/2-2/2 in pila sovrapposta: render
  unico con dedup per identita' finestra (stessa funzione del
  merge), titoli senza suffissi nostri, placeholder solo con pila
  visibile e spazio vero, chip fisso soppresso se la finestra e'
  gia' una riga Porta qui;
- Desktop file 0/14 "altro monitor" vs Desktop UIA 14/14 con pill
  troncata: bounds icone vincono sull'owner dichiarato, un solo
  segmento Desktop coerente per monitor, chip placeholder wide
  con testo intero, essenziale status corto con controlli/Desktop
  subito dopo il monitor;
- oscillazione stale/fresco controlli 0/123 -> 10/131: isteresi
  display, su stale si tengono i conti dell'ultimo fresco
  dichiarati come tali (overlay resta nascosto);
- Output resta aperto: auto-chiusura dopo audit terminale e dopo
  azione one-shot, riapertura manuale con ≣ che fissa il pannello.
Desktop dominante e toolbar sottile preservati; nessun bump di
versione in questo fronte (integrazione dopo).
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
    # Salta la lista parametri (default {} non chiude la funzione).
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


def _css_block(selector: str) -> str:
    i = PAGE.index("\n  " + selector + " {")
    return PAGE[i:PAGE.index("}", i)]


def test_no_version_bump_and_ui_classica() -> None:
    # Integrazione/bump dopo: questo fronte non tocca la versione.
    assert "<title>MUSE//CONTROL v72</title>" in PAGE
    assert "PAGE_VERSION = 'v72'" in PAGE
    # Desktop dominante + toolbar sottile preservati.
    stage = _css_block("#stage")
    assert "position:fixed" in stage and "inset:0" in stage
    compact = _css_block("#workspace.compact")
    assert int(re.search(r"height:(\d+)px", compact).group(1)) <= 48
    assert '<section id="workspace" class="compact" data-compact="1"' in PAGE


def test_audit_conteggio_unico_wiring() -> None:
    assert "function auditCountsFromChecks(" in PAGE
    audit_text = _function_source("auditText")
    assert "auditCountsFromChecks(r)" in audit_text
    # Mai counts/summary dichiarati come seconda fonte in auditText.
    assert "r.counts" not in audit_text
    assert "r.summary" not in audit_text
    # Poll single-flight + latch terminale + azioni audit silenziose
    # (il payload generico/report non sovrascrive il riepilogo).
    assert "auditPollInFlight" in PAGE
    assert "auditTerminalJobId" in PAGE
    for action in ("audit_start", "audit_status", "audit_report",
                   "audit_cancel"):
        i = PAGE.index(f"action:'{action}'")
        assert "quiet:true" in PAGE[i:i + 220], action
    # Terminale: riepilogo unico poi auto-chiusura Output.
    assert "scheduleOutputAutoClose(" in PAGE[
        PAGE.index("auditTerminalJobId = jobId"):]


def test_porta_qui_render_unico_wiring() -> None:
    assert "function sameWindowIdentity(" in PAGE
    assert "function dedupeWindowsForRender(" in PAGE
    assert "function cleanWindowTitle(" in PAGE
    render = _function_source("renderSemantic")
    assert "dedupeWindowsForRender(orderedWindows)" in render
    assert "cleanWindowTitle(win)" in render
    # Niente dedup render divergente per geometria esatta.
    assert "seenWindowIdentities" not in PAGE
    assert "identityKeys" not in PAGE
    # Merge e render condividono la stessa identita'.
    merge = _function_source("mergeWindows")
    assert "const sameWindow = sameWindowIdentity;" in merge
    # v53: summary collassata unica, dropdown temporaneo; placeholder
    # disabilitato wide solo senza candidati.
    assert "makeStackSummary('Bring here'" in render
    assert "stackBottomLimit" in render
    assert "summary.className = 'chip stackSummary wide'" in render
    # Chip fisso soppresso se gia' riga Porta qui.
    move_here = _function_source("updateMoveHere")
    assert "portaQuiRenderedWindows.some" in move_here
    assert "sameWindowIdentity(win, fg)" in move_here
    # Dropdown scrollabile cap 8, niente pila libera.
    assert "const maxWindowRows = 8;" in render


def test_desktop_status_coerente_wiring() -> None:
    assert "function desktopMonitorDecision(" in PAGE
    assert "function desktopStatusText(" in PAGE
    render = _function_source("renderSemantic")
    assert "desktopMonitorDecision({" in render
    status = _function_source("setStatus")
    assert "desktopStatusText(" in status
    # UIA per questo monitor, globale solo nel title.
    assert "desktopUiaHereTotal" in status
    assert "Server global Desktop UIA" in status
    # Pill placeholder wide: testo intero, niente ellissi.
    wide = _css_block("#semantic button.chip.wide")
    assert "white-space:normal" in wide
    assert "text-overflow:clip" in wide
    assert "placeholder.className = 'chip wide stackPlaceholder'" in render  # v53
    assert "'210px'" not in PAGE


def test_controlli_isteresi_wiring() -> None:
    assert "function controlsDisplayAccounting(" in PAGE
    status = _function_source("setStatus")
    assert "controlsDisplayAccounting(" in status
    assert "lastFreshControls" in status
    assert "ultimo fresco" in status
    # Essenziale: controlli/Desktop subito dopo il monitor.
    essential = status[status.index("const statusEssential"):]
    assert essential.index("controls shown") < \
        essential.index("desktopInfo") < essential.index("shortInput")


def test_output_auto_chiusura_wiring() -> None:
    for name in ("scheduleOutputAutoClose", "cancelOutputAutoClose",
                 "openOutputPanel", "closeOutputPanel"):
        assert f"function {name}(" in PAGE, name
    # One-shot via Esegui: pending + auto-chiusura al risultato.
    assert "pendingOneShotOutput = action;" in PAGE
    ws_show = _function_source("wsShow")
    assert "pendingOneShotOutput" in ws_show
    assert "scheduleOutputAutoClose(" in ws_show
    # Riapertura manuale fissa il pannello; interazione annulla.
    assert "outputManuallyPinned = true;" in PAGE
    assert "$('wsOutputWrap').addEventListener('pointerdown'" in PAGE
    # Selftest one-shot si richiude; export/conferme no (nessun
    # pending per azioni fuori da AUTO_CLOSE_ACTIONS).
    selftest = PAGE[PAGE.index("$('wsSelftest')"):]
    assert "scheduleOutputAutoClose(OUTPUT_AUTO_CLOSE_MS)" in \
        selftest[:selftest.index("$('wsCapabilities')")]
    assert "'wsSocialExport'" not in PAGE[
        PAGE.index("const AUTO_CLOSE_ACTIONS"):
        PAGE.index("]);", PAGE.index("const AUTO_CLOSE_ACTIONS"))]


def test_node_check_extracted_script() -> None:
    node = shutil.which("node") or shutil.which("nodejs")
    if not node:
        print("skip: node non disponibile")
        return
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "page.js"
        script.write_text(SCRIPT, encoding="utf-8")
        result = subprocess.run(
            [node, "--check", str(script)], capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def test_node_v50_behavior() -> None:
    node = shutil.which("node") or shutil.which("nodejs")
    if not node:
        print("skip: node non disponibile")
        return
    functions = [
        "finiteOrNull", "asObject", "asObjectArray", "fmtText",
        "fmtCount", "normalizeLabelKey", "desktopCountAccounting",
        "desktopMonitorDecision", "desktopStatusText",
        "controlsDisplayAccounting", "cleanWindowTitle",
        "sameWindowIdentity", "dedupeWindowsForRender",
        "auditCountsFromChecks", "auditText",
        "cancelOutputAutoClose", "openOutputPanel",
        "closeOutputPanel", "scheduleOutputAutoClose",
    ]
    harness = "\n".join(_function_source(name) for name in functions)
    harness += r"""
const assert = require('node:assert');

// ---- audit: conteggio unico dai checks (20/1 vs 17/4) ----
const checks = [
  ...Array.from({length: 17}, (_, i) =>
    ({status:'pass', title:'c' + i, summary:'ok'})),
  ...Array.from({length: 4}, (_, i) =>
    ({status:'warn', title:'w' + i, summary:'attenzione'})),
];
const snapshot = {status:'pass', verdict:'PASS', checks,
  counts:{pass:20, fail:0, warn:1, skip:0},
  progress:{completed:21, total:21, percent:100},
  summary:'Audit PASS: 20 pass, 0 fail, 1 warn, 0 skip'};
const counts = auditCountsFromChecks(snapshot);
assert.deepStrictEqual(
  [counts.pass, counts.fail, counts.warn, counts.skip,
   counts.completed, counts.total, counts.fromChecks],
  [17, 0, 4, 0, 21, 21, true]);
const text = auditText(snapshot);
assert.ok(text.includes('21/21 (100%) · PASS 17 FAIL 0 WARN 4 SKIP 0'),
  text);
assert.ok(!text.includes('PASS 20'), text);
// Progresso dichiarato divergente: ricalcolato dai checks.
const running = auditText({status:'running',
  checks:[{status:'pass', title:'a', summary:''},
          {status:'running', title:'b', summary:''},
          {status:'pending', title:'c', summary:''}],
  counts:{pass:9, warn:9},
  progress:{completed:99, total:99, percent:99,
            current_check:'b'}});
assert.ok(running.includes('1/3 (33%) · PASS 1'), running);
// Senza checks: fallback counts terminale (report senza dettaglio).
const fallback = auditCountsFromChecks(
  {counts:{pass:17, fail:0, warn:4, skip:0},
   progress:{completed:21, total:21}});
assert.deepStrictEqual([fallback.pass, fallback.warn,
  fallback.fromChecks], [17, 4, false]);

// ---- Porta qui: Netflix dup 1/2-2/2, una riga senza suffissi ----
const netflixA = {title:'Netflix · omonimo 1/2', native_handle:111,
  process_name:'ApplicationFrameHost.exe', class_name:'AppFrame',
  x:-1900, y:100, width:1200, height:800, movable:true};
const netflixB = {title:'Netflix · omonimo 2/2', native_handle:222,
  process_name:'ApplicationFrameHost.exe', class_name:'AppFrame',
  x:-1892, y:106, width:1184, height:788, movable:true};
assert.strictEqual(cleanWindowTitle(netflixA), 'Netflix');
assert.strictEqual(cleanWindowTitle(netflixB), 'Netflix');
assert.strictEqual(sameWindowIdentity(netflixA, netflixB), true);
let deduped = dedupeWindowsForRender([netflixA, netflixB]);
assert.strictEqual(deduped.kept.length, 1);
assert.strictEqual(deduped.duplicatesRemoved, 1);
// Copia debole senza handle/geometria dalla seconda fonte.
const weak = {title:'Netflix (voce 2)',
  process_name:'ApplicationFrameHost', class_name:'AppFrame'};
assert.strictEqual(sameWindowIdentity(netflixA, weak), true);
deduped = dedupeWindowsForRender([weak, netflixA]);
assert.strictEqual(deduped.kept.length, 1);
assert.strictEqual(deduped.kept[0].native_handle, 111);
// Omonime reali disgiunte con handle veri: restano due.
const far = {...netflixB, x:400, y:100};
assert.strictEqual(sameWindowIdentity(netflixA, far), false);
assert.strictEqual(dedupeWindowsForRender([netflixA, far]).kept.length, 2);
// Processo diverso: mai fuse.
assert.strictEqual(sameWindowIdentity(netflixA,
  {...weak, process_name:'altro.exe'}), false);

// ---- Desktop: bounds vincono su owner, status coerente ----
const iconsHere = Array.from({length: 14}, (_, i) =>
  ({owner_monitor:2, x:10 + i * 80, y:10, width:70, height:80}));
let decision = desktopMonitorDecision({icons:iconsHere, monitor:'1',
  primaryMonitor:1, view:{left:0, top:0, width:1920, height:1080}});
assert.strictEqual(decision.here, true);
assert.strictEqual(decision.hereCount, 14);
assert.strictEqual(decision.owner, '2');
const iconsAway = iconsHere.map(icon => ({...icon, x:icon.x - 1920}));
decision = desktopMonitorDecision({icons:iconsAway, monitor:'1',
  primaryMonitor:1, view:{left:0, top:0, width:1920, height:1080}});
assert.strictEqual(decision.here, false);
// Senza bounds: owner maggioranza.
decision = desktopMonitorDecision({
  icons:[{owner_monitor:2}, {owner_monitor:2}, {owner_monitor:1}],
  monitor:'1', primaryMonitor:1,
  view:{left:0, top:0, width:1920, height:1080}});
assert.strictEqual(decision.here, false);
assert.strictEqual(decision.owner, '2');
// Status: altro monitor un solo segmento, niente UIA 14/14 nudo.
let acct = desktopCountAccounting({total:14, shown:0,
  uiaShown:14, uiaTotal:14, uiaOmitted:0});
assert.strictEqual(desktopStatusText(acct, false, '2'),
  ' · Desktop files 0/14 (other monitor 2)');
// Qui con UIA identica ai file: niente duplicato.
acct = desktopCountAccounting({total:14, shown:14,
  uiaShown:14, uiaTotal:14, uiaOmitted:0});
assert.strictEqual(desktopStatusText(acct, true, '1'),
  ' · Desktop files 14/14');
// Qui con pila file cappata: UIA aggiunge informazione.
acct = desktopCountAccounting({total:14, shown:10,
  uiaShown:14, uiaTotal:14, uiaOmitted:0});
assert.strictEqual(desktopStatusText(acct, true, '1'),
  ' · Desktop files 10/14 (+4 omitted) · Desktop UIA 14/14');

// ---- Controlli: isteresi stale/fresco, niente 0/123 <-> 10/131 ----
const freshAcct = {shown:10, total:131, omitted:121};
const staleAcct = {shown:0, total:123, omitted:123};
const lastFresh = {acct:freshAcct, at:100000};
let display = controlsDisplayAccounting(staleAcct, true, lastFresh,
  105000);
assert.strictEqual(display.held, true);
assert.strictEqual(display.acct, freshAcct);
// Fresco nuovo vince subito.
const newer = {shown:40, total:131, omitted:91};
display = controlsDisplayAccounting(newer, false, lastFresh, 106000);
assert.deepStrictEqual([display.held, display.acct], [false, newer]);
// Stale oltre la finestra di tenuta: mostrato per quello che e'.
display = controlsDisplayAccounting(staleAcct, true, lastFresh,
  100000 + 20001);
assert.deepStrictEqual([display.held, display.acct],
  [false, staleAcct]);
// Senza ultimo fresco: niente conti inventati.
display = controlsDisplayAccounting(staleAcct, true, null, 1000);
assert.deepStrictEqual([display.held, display.acct],
  [false, staleAcct]);

// ---- Output: auto-chiusura, riapertura manuale fissa ----
let outputAutoCloseTimer = null, outputManuallyPinned = false;
let pendingOneShotOutput = 'wsAudio';
const OUTPUT_AUTO_CLOSE_MS = 6000;
const OUTPUT_AUTO_CLOSE_FAIL_MS = 12000;
const classes = new Set(['open']);
const els = {
  wsOutputWrap: {classList:{
    add:c => classes.add(c), remove:c => classes.delete(c),
    contains:c => classes.has(c)}},
  wsToggleOutput: {attrs:{},
    setAttribute(k, v) { this.attrs[k] = v; }},
};
const $ = id => els[id];
let rendered = 0;
function renderSemantic() { rendered += 1; }
let timerCallback = null, timerDelay = null;
const realSetTimeout = setTimeout, realClearTimeout = clearTimeout;
// I timer veri restano per node; qui intercettiamo solo i nostri
// ritardi noti tramite override globale prima della chiamata.
global.setTimeout = (fn, delay) => {
  timerCallback = fn; timerDelay = delay; return 42;
};
global.clearTimeout = () => { timerCallback = null; };
assert.strictEqual(scheduleOutputAutoClose(6000), true);
assert.strictEqual(timerDelay, 6000);
timerCallback(); // scade: chiude e ridisegna
assert.strictEqual(classes.has('open'), false);
assert.strictEqual(els.wsToggleOutput.attrs['aria-pressed'], 'false');
assert.strictEqual(rendered, 1);
// Riapertura manuale (pinned): auto-chiusura non parte.
openOutputPanel();
outputManuallyPinned = true;
assert.strictEqual(scheduleOutputAutoClose(6000), false);
assert.strictEqual(classes.has('open'), true);
// Chiusura manuale azzera pin/pending; poi auto-chiusura riparte.
closeOutputPanel();
assert.strictEqual(outputManuallyPinned, false);
assert.strictEqual(pendingOneShotOutput, '');
openOutputPanel();
assert.strictEqual(scheduleOutputAutoClose(12000), true);
assert.strictEqual(timerDelay, 12000);
// Interazione/riapertura annulla il timer pendente.
cancelOutputAutoClose();
assert.strictEqual(timerCallback, null);
global.setTimeout = realSetTimeout;
global.clearTimeout = realClearTimeout;

console.log('node harness v50 ok');
"""
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "v50.js"
        script.write_text(harness, encoding="utf-8")
        result = subprocess.run(
            [node, str(script)], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "node harness v50 ok" in result.stdout


if __name__ == "__main__":
    for _name, _fn in sorted(list(globals().items())):
        if _name.startswith("test_") and callable(_fn):
            _fn()
            print(_name, "ok")
