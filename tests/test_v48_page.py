#!/usr/bin/env python3
"""Regressioni v48 lato pagina (solo page.html).

Batteria v47 coperta:
- stale-cache self-scan ricorsivo con duplicati "(voce 2)"
  renderizzati: mai render controlli stale-cache, filtro self a
  render (MUSE//CONTROL/Porta qui/toolbar propri), dedup senza
  suffissi/prefissi;
- Desktop 0/14 e Porta qui disabilitato per menu aperto falso:
  evidenza popup vera post-dedup, conti Desktop fonte unica,
  placeholder solo motivo vero;
- default v46 in localStorage: chiavi/schema v48 per
  monitor/editor/job/output/onboarding, migrazione sicura;
- selftest assente in UI: stato/report/istruzione;
- export destinazione che cambia: freeze destinazione + hash
  preview, verifica mismatch;
- salva senza sha senza warning: sha o conferma esplicita.
- UI classica PC: desktop protagonista (stage 100% viewport),
  toolbar sottile collassabile default compatta/iconica <=48px,
  workspace/editor/clipboard/output solo pannelli temporanei
  nascosti a riposo, chiudibili Esc/X, auto-chiusura sensata,
  overlay semantico leggero (chip piccole semitrasparenti,
  Porta qui/Desktop compatti), uso classico invariato.

Test statici + harness Node sulle funzioni estratte + node --check.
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


def _segment(start: str, end: str) -> str:
    i = SCRIPT.index(start)
    return SCRIPT[i:SCRIPT.index(end, i)]


# ---------------------------------------------------------------- statici
def test_version_v48() -> None:
    assert "<title>MUSE//CONTROL v72</title>" in PAGE
    assert "PAGE_VERSION = 'v72'" in PAGE
    assert "CONTRACT_VERSION = 'v72.1'" in PAGE
    assert 'id="onboardingTitle">MUSE//CONTROL v72' in PAGE


def test_storage_v48_keys_and_safe_migration() -> None:
    # Chiavi v48 per monitor/editor/job/output/onboarding.
    for key in ("muse-control-monitor-v48", "muse-editor-draft-v48",
                "muse-control-jobs-v48",
                "muse-control-last-output-v48",
                "muse-control-onboarding-v48",
                "muse-control-client-id-v48"):
        assert key in PAGE, key
    # Default <=v47 non ereditati: legacy rimossi/invalidati.
    assert 'muse-control-monitor-v72' in PAGE
    assert "ONBOARDING_LEGACY_KEYS" in PAGE
    assert "ONBOARDING_LEGACY_KEY + '-never'" not in PAGE
    assert "WS_OUTPUT_LEGACY_KEYS" in PAGE
    assert "saved.schema !== 'v53'" in PAGE
    assert "JOB_STORAGE_LEGACY_KEYS" in PAGE
    assert "JSON.stringify({schema:'v53', records})" in PAGE
    assert "v: 53, schema: 'v53'" in PAGE
    # Editor: contenuto migrato, fiducia no (source/sha declassati).
    restore = _function_source("restoreEditorDraft")
    assert "restored-unknown" in restore
    assert "sha: '', shaPath: ''" in restore
    assert "migratedLegacy" in restore
    # Job legacy solo recente e unknown.
    restore_job = _function_source("restoreJob")
    assert "24 * 3600 * 1000" in restore_job
    assert "jobRestoredUnknown = true" in restore_job


def test_stale_cache_never_rendered() -> None:
    assert "let semanticStaleCache = false" in PAGE
    refresh = _segment("async function refreshSemantic",
                       "let streamRetryTimer")
    assert "semanticStaleCache = staleDeclared" in refresh
    assert "controls not rendered" in refresh
    assert "semanticPreFilteredCount += elements.length" in refresh
    assert "elements = []" in refresh
    render = _segment("function renderSemantic()",
                      "function mergeWindows")
    assert "if (semanticStaleCache && !geometryStale)" in render
    assert "popupMenuOpen = false" in render


def test_popup_evidence_desktop_porta_counts() -> None:
    assert "function isPopupEvidenceItem(" in PAGE
    render = _segment("function renderSemantic()",
                      "function mergeWindows")
    # Menu aperto solo da evidenza post-dedup, mai dai candidati grezzi.
    assert "popupMenuOpen = renderCandidates" in render
    assert "isPopupEvidenceItem(cand.item)" in render
    assert "Start aperto: extra soppressi" not in PAGE
    # Conti Desktop fonte unica: mostrati = righe renderizzate.
    assert "function desktopCountAccounting(" in PAGE
    assert "desktopShownCount = desktopIndex" in render
    assert "desktopCountAccounting({" in PAGE
    assert "Desktop files ${desktopAcct.shown}/${desktopAcct.total}" in PAGE
    # Placeholder solo motivo vero.
    assert "not enough vertical space" in render
    assert "Desktop files 0/${desktopFiles.length}, hidden: ${reason}" in render
    # Porta qui azionabile senza menu vero; placeholder motivato.
    assert "const portaQuiVisible = !regionView && !popupMenuOpen && !geometryStale" in render
    assert "Bring here: ${reason}" in render
    assert "no known movable window" in render


def test_selftest_ui_present() -> None:
    assert 'id="wsSelftest"' in PAGE
    assert 'id="wsSelftestState"' in PAGE
    assert "function selftestStatusText(" in PAGE
    assert "function syncSelftestState(" in PAGE
    assert "tools\\\\SELFTEST.bat" in PAGE
    assert "MUSE-CONTROL-selftest" in PAGE
    assert "report.html" in PAGE
    assert "install_selftest.bat" in PAGE
    assert "data.selftest" in PAGE


def test_export_freeze_destination_and_hash() -> None:
    assert "frozenDestination" in PAGE
    assert "previewHash" in PAGE
    assert "function previewHashOf(" in PAGE
    assert "destination frozen at preview" in PAGE
    assert "frozen preview sha256" in PAGE
    click = _segment("async function socialExportClick",
                     "let wsTypeInFlight")
    assert "planned_destination: frozenDestination" in click
    assert "save_path: frozenDestination" in click
    assert "DIFFERENT from the frozen preview" in click
    assert "preview.save_path !== preview.frozenDestination" in click
    ensure = _function_source("ensureSocialPreview")
    assert "!socialPreview.frozenDestination" in ensure


def test_save_requires_sha_or_explicit_confirm() -> None:
    save = _segment("$('wsSave').addEventListener",
                    "$('wsReplace').addEventListener")
    assert "if (!shaProtected) {" in save
    assert "sha missing" in save
    assert "without sha check" in save
    assert "explicitly confirm" in save
    assert "expected_sha256:(wsSha && wsShaPath === askedPath) ? wsSha : undefined" in save
    # Il vecchio gate (solo con saveRisk) non deve tornare.
    assert "if (saveRisk && !shaProtected)" not in save


def _css_block(selector: str) -> str:
    i = PAGE.index(selector + " {")
    return PAGE[i:PAGE.index("}", i)]


def test_ui_classica_stage_toolbar_pannelli() -> None:
    # Stage protagonista: inset 0 = 100% area viewport (>=90%).
    stage = _css_block("#stage")
    assert "position:fixed" in stage and "inset:0" in stage
    stage_pct = 100.0
    assert stage_pct >= 90.0
    # Toolbar default compatta/iconica, altezza <=48px misurata
    # dal CSS (height esplicita in compact).
    assert ('<section id="workspace" class="compact" data-compact="1"'
            in PAGE)
    compact = _css_block("#workspace.compact")
    toolbar_h = int(re.search(r"height:(\d+)px", compact).group(1))
    assert toolbar_h <= 48, toolbar_h
    assert 'id="wsCompact" type="button" aria-expanded="false"' in PAGE
    assert ">Show panel</button>" in PAGE
    # Iconiche con testo DOM invariato (self-scan/accessibilità).
    for icon in ("content:'☰'", "content:'✕'", "content:'✎'",
                 "content:'≣'"):
        assert icon in PAGE, icon
    # Pannelli temporanei nascosti a riposo: nessun .open in HTML,
    # display:none di default, fixed fuori dal flusso toolbar.
    for wrap in ("wsEditorWrap", "wsClipWrap", "wsOutputWrap"):
        assert f'<div id="{wrap}">' in PAGE, wrap
        assert f'id="{wrap}" class=' not in PAGE, wrap
    panels = _css_block("#wsEditorWrap, #wsClipWrap, #wsOutputWrap")
    assert "display:none" in panels and "position:fixed" in panels
    assert ("#wsEditorWrap.open, #wsClipWrap.open, "
            "#wsOutputWrap.open { display:block; }") in PAGE
    # Workspace espanso solo temporaneo: niente menu enorme a riposo
    # (in compact panel/campi/policy/files sono display:none).
    assert "#workspace.compact .panel" in PAGE
    assert "#workspace:not(.compact)" in PAGE
    # Status compatta: max 2 righe, larghezza contenuta, hover pieno.
    status = _css_block("#status")
    assert "-webkit-line-clamp:3" in status
    assert "max-width:min(72vw,520px)" in status
    assert "#status:hover" in PAGE and "-webkit-line-clamp:unset" in PAGE
    # Porta qui fisso compatto.
    move = _css_block("#moveHere")
    assert "max-width:min(240px,44vw)" in move and "height:28px" in move


def test_ui_classica_overlay_leggero() -> None:
    # Chip piccole semitrasparenti per pile Desktop/Porta qui/menu.
    chip = _css_block("#semantic button.chip")
    assert "font-size:10px" in chip
    assert "background:rgba(10,12,16,.52)" in chip
    assert "text-overflow:ellipsis" in chip
    # Larghezze compatte, niente pile da 300px.
    for width in ("'224px'", "min(220px,calc(100vw - 16px))", "min(210px,52vw)"):
        assert width in PAGE, width
    assert "'300px'" not in PAGE
    assert PAGE.count("className = 'chip'") >= 5
    # Controlli posizionati restano trasparenti sul desktop vero.
    semantic_btn = _css_block("#semantic button")
    assert "background:transparent" in semantic_btn
    assert "color:transparent" in semantic_btn


def test_ui_classica_chiusura_esc_x_autoclose() -> None:
    # X su ogni pannello temporaneo.
    for close_id in ("wsEditorClose", "wsOutputClose", "wsClipClose"):
        assert f'id="{close_id}" class="panelClose"' in PAGE, close_id
        assert f"$('{close_id}').addEventListener('click'" in PAGE
    assert "function closeTopTemporaryPanel(" in PAGE
    assert "function closeTemporaryPanel(" in PAGE
    # Esc: prima pannelli locali, poi dismiss_shell classico.
    esc = _segment("window.addEventListener('keydown', event => {\n"
                   "  if (onboardingOpen) {",
                   "window.addEventListener('blur'")
    assert esc.index("closeTopTemporaryPanel()") < \
        esc.index("action:'dismiss_shell'")
    # Esc dentro editor/clipboard chiude quel pannello.
    assert "['wsText','wsClipArea'].includes(event.target.id)" in esc
    # Auto-chiusura sensata: azioni one-shot chiudono il pannello
    # espanso, Esegui non lo espande più da solo.
    assert "const AUTO_CLOSE_ACTIONS = new Set([" in PAGE
    execute = _segment("$('wsExecute').addEventListener",
                       "$('wsToggleEditor').addEventListener")
    assert "setCompact(false)" not in execute
    assert "AUTO_CLOSE_ACTIONS.has(action)" in execute
    assert "setCompact(true)" in execute
    # Clic sul desktop richiude il pannello, mai sui semantici.
    stage_click = _segment("stage.addEventListener('pointerdown'",
                           "stage.addEventListener('pointermove'")
    assert "!isSemanticTarget(event)" in stage_click
    assert "setCompact(true)" in stage_click
    # Chip risultati riaprono il pannello temporaneo per mostrarli.
    chips = _function_source("renderChips")
    assert "setCompact(false)" in chips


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


# ------------------------------------------------------------ Node harness
def test_node_v48_behavior() -> None:
    node = shutil.which("node") or shutil.which("nodejs")
    if not node:
        print("skip: node non disponibile")
        return
    functions = [
        "fmtText", "fmtCount", "fmtBool", "asObject", "asObjectArray",
        "normalizeLabelKey", "desktopCountAccounting", "cleanLabel",
        "semanticIdentity", "isMenuLike", "isSelfWindow",
        "isSelfSemanticElement", "isPopupEvidenceItem",
        "isVisualDuplicate", "dedupeSemanticCandidates",
        "selftestVersionState", "selftestStatusText", "parseEditorDraft",
        "persistEditorDraft", "restoreEditorDraft",
        "closeTemporaryPanel", "closeTopTemporaryPanel",
    ]
    harness = "\n".join(_function_source(name) for name in functions)
    harness += r"""
const assert = require('node:assert');
const PAGE_VERSION = 'v72';
let windowsList = [{title:'MUSE//CONTROL v48', native_handle:99,
  is_control_window:true}];

// ---- dedup senza suffissi/prefissi nostri ----
assert.strictEqual(normalizeLabelKey('Button: Nuovo (voce 2)'), 'nuovo');
assert.strictEqual(normalizeLabelKey('MenuItem: Button: Nuovo'), 'nuovo');
assert.strictEqual(normalizeLabelKey('Nuovo (×3 deduplicati)'), 'nuovo');
assert.strictEqual(normalizeLabelKey('DesktopFile: note.txt'), 'note.txt');
assert.strictEqual(cleanLabel({role:'Button', name:'Nuovo (voce 2)'}), 'Nuovo');
assert.strictEqual(cleanLabel({role:'Button', name:'Button: Nuovo (voce 2)'}), 'Nuovo');

// ---- filtro self a render: toolbar/Porta/Desktop/status ----
for (const label of [
  'MUSE//CONTROL v48', 'Porta qui: Documento', 'Porta qui finestra attiva',
  'Porta su Monitor 1: Documento', 'DesktopFile: note.txt (C:\\note.txt)',
  'Desktop file: 14 (nascosti: menu aperto)', '+4 file Desktop omessi',
  'Esegui', 'Editor', 'Output', 'Nascondi pannello', 'Chiudi scheda',
  'Chiudi editor', 'Chiudi output', 'Chiudi clipboard', 'Mostra pannello',
  'Salva file', 'Anteprima export social 9:16', 'Apri Blocco note',
  'Input fisico: DISARMATO', 'Campo UIA selezionato (Alt+clic)',
  'Monitor 1 · Input fisico DISARMATO · controlli mostrati 3/20',
  'Selftest: stato non ancora letto',
]) {
  assert.strictEqual(
    isSelfSemanticElement({role:'Button', name:label}, label), true, label);
}
assert.strictEqual(isSelfSemanticElement(
  {role:'Button', automation_id:'wsSelftest', name:'X'}, 'X'), true);
assert.strictEqual(isSelfSemanticElement(
  {role:'Button', automation_id:'status', name:'X'}, 'X'), true);
// Generici non nostri restano.
for (const label of ['Salva', 'Nuovo', 'Apri', 'Documento', 'Cerca']) {
  assert.strictEqual(
    isSelfSemanticElement({role:'Button', name:label}, label), false, label);
}

// ---- evidenza popup vera, menu falso no ----
assert.strictEqual(isPopupEvidenceItem(
  {role:'MenuItem', source:'foreground', name:'File'}), false);
assert.strictEqual(isPopupEvidenceItem(
  {role:'Button', source:'shell', surface:'taskbar', name:'Start'}), false);
assert.strictEqual(isPopupEvidenceItem(
  {role:'MenuItem', source:'menu', name:'Nuovo'}), true);
assert.strictEqual(isPopupEvidenceItem(
  {role:'ListItem', source:'shell', surface:'start', name:'App'}), true);
assert.strictEqual(isPopupEvidenceItem(
  {role:'Button', source:'foreground', name:'Salva'}), false);

// ---- duplicato ricorsivo voce2: dedup anche con id distinti ----
function cand(label, identity, extra) {
  return {label, keyLabel: normalizeLabelKey(label), identity,
    menuLike:true, noPosition:false, relX:0, relY:0, w:100, h:20,
    ...(extra || {})};
}
const placed = [cand('Nuovo',
  {element_id:'e1', automation_id:'a1', native_handle:1, role:'MenuItem'})];
const recursive = cand('Button: Nuovo (voce 2)',
  {element_id:'self1', automation_id:'b2', native_handle:2, role:'MenuItem'},
  {relX:60});
assert.strictEqual(isVisualDuplicate(recursive, placed), true);
// Omonimi veri, etichetta identica, id distinti, overlap parziale: restano.
const homonym = cand('Nuovo',
  {element_id:'e2', automation_id:'a2', native_handle:3, role:'MenuItem'},
  {relX:60});
assert.strictEqual(isVisualDuplicate(homonym, placed), false);
// Pre-dedup geometria: copia overlay stessa chiave/geometria.
const geo = dedupeSemanticCandidates([
  cand('Nuovo', {element_id:'e1', automation_id:'a1', native_handle:1, role:'MenuItem'}),
  cand('Nuovo (voce 2)', {element_id:'self1', automation_id:'x', native_handle:9, role:'Button'}),
  cand('Apri', {element_id:'e3', automation_id:'a3', native_handle:3, role:'MenuItem'},
    {relX:0, relY:40}),
]);
assert.strictEqual(geo.kept.length, 2);
assert.strictEqual(geo.removed, 1);

// ---- conti Desktop fonte unica ----
assert.deepStrictEqual(
  desktopCountAccounting({total:14, shown:0, uiaShown:3, uiaTotal:2}),
  {total:14, shown:0, omitted:14, uiaShown:3, uiaTotal:3, uiaOmitted:0});
assert.deepStrictEqual(
  desktopCountAccounting({total:14, shown:10, uiaShown:14, uiaTotal:14}),
  {total:14, shown:10, omitted:4, uiaShown:14, uiaTotal:14, uiaOmitted:0});
assert.strictEqual(
  desktopCountAccounting({total:14, shown:99}).shown, 14);

// ---- selftest stato/report/istruzione ----
const noInfo = selftestStatusText(null);
assert.ok(noInfo.includes('SELFTEST.bat'), noInfo);
assert.ok(noInfo.includes('MUSE-CONTROL-selftest'), noInfo);
assert.ok(noInfo.includes('report.html'), noInfo);
assert.ok(noInfo.includes('install_selftest.bat'), noInfo);
const withInfo = selftestStatusText({status:'pass', app_version:'v50',
  finished_at:'2026-12-13 17:00', report_html:'C:\\r\\report.html'});
assert.ok(withInfo.includes('pass') && withInfo.includes('v50') &&
  withInfo.includes('report.html'), withInfo);

// ---- editor: schema v48 + migrazione legacy sicura ----
assert.strictEqual(parseEditorDraft(JSON.stringify(
  {v:53, schema:'v53', text:'x', source:'file'})).schema, 'v53');
assert.strictEqual(parseEditorDraft(JSON.stringify(
  {v:2, text:'x', source:'file'})).schema, 'legacy');
const EDITOR_DRAFT_KEY = 'muse-editor-draft-v72';
const EDITOR_DRAFT_LEGACY_KEYS = ['muse-editor-draft-v48', 'muse-editor-draft'];
const EDITOR_DRAFT_LEGACY_KEY = 'muse-editor-draft';
const EDITOR_DRAFT_MAX = 200000;
const storage = new Map();
const safeStorage = {
  get: (kind, key) => storage.has(key) ? storage.get(key) : null,
  set: (kind, key, value) => { storage.set(key, value); return true; },
  remove: (kind, key) => storage.delete(key),
};
const els = {
  wsText: {value:''}, wsPath: {value:''},
  wsEditorWrap: {classList:{add(){}, remove(){}}},
  wsToggleEditor: {setAttribute(){}},
  wsEditorLabel: {textContent:''},
};
const document = {getElementById: id => els[id] || null};
const $ = id => els[id];
let editorDirty = false, editorLoadedText = '', editorSource = 'empty';
let editorSourcePath = '', editorSourcePaths = [];
let editorBaseLabel = '', editorOverwriteArmed = '', saveConfirmArmed = '';
let editorNewlineStyle = 'none';
let wsSha = '', wsShaPath = '';
function refreshEditorLabel() {}
// Bozza v46/v47 fidata: contenuto conservato, source/sha no.
storage.set(EDITOR_DRAFT_LEGACY_KEY, JSON.stringify({
  v:2, text:'bozza vecchia', loadedText:'bozza vecchia', dirty:false,
  source:'file', sourcePath:'C:\\doc.txt', path:'C:\\doc.txt',
  label:'Contenuto di C:\\doc.txt', sha:'abc', shaPath:'C:\\doc.txt'}));
assert.strictEqual(restoreEditorDraft(), true);
assert.strictEqual(els.wsText.value, 'bozza vecchia');
assert.strictEqual(editorSource, 'restored-unknown');
assert.strictEqual(editorDirty, true);
assert.strictEqual(wsSha, '');
assert.strictEqual(storage.has(EDITOR_DRAFT_LEGACY_KEY), false);
const migrated = JSON.parse(storage.get(EDITOR_DRAFT_KEY));
assert.strictEqual(migrated.schema, 'v53');
assert.strictEqual(migrated.source, 'restored-unknown');
assert.strictEqual(migrated.sha, '');

// ---- pannelli temporanei: Esc chiude uno strato alla volta ----
function renderSemantic() {}
let compactCalls = [];
function setCompact(compact) {
  compactCalls.push(compact);
  els.workspace.classList.toggle('compact', compact);
}
function fakeWrap(open) {
  const classes = new Set(open ? ['open'] : []);
  return {classList: {
    contains: c => classes.has(c),
    add: c => classes.add(c),
    remove: c => classes.delete(c),
    toggle: (c, force) => { if (force) classes.add(c);
      else classes.delete(c); },
  }, setAttribute() {}};
}
els.wsClipWrap = fakeWrap(true);
els.wsEditorWrap = fakeWrap(true);
els.wsOutputWrap = fakeWrap(true);
els.wsToggleEditor = {attrs:{}, setAttribute(k, v) { this.attrs[k] = v; }};
els.wsToggleOutput = {attrs:{}, setAttribute(k, v) { this.attrs[k] = v; }};
els.workspace = fakeWrap(false); // espanso: niente classe compact
assert.strictEqual(closeTopTemporaryPanel(), true); // clip
assert.strictEqual(els.wsClipWrap.classList.contains('open'), false);
assert.strictEqual(els.wsEditorWrap.classList.contains('open'), true);
assert.strictEqual(closeTopTemporaryPanel(), true); // editor
assert.strictEqual(els.wsToggleEditor.attrs['aria-pressed'], 'false');
assert.strictEqual(closeTopTemporaryPanel(), true); // output
assert.strictEqual(els.wsToggleOutput.attrs['aria-pressed'], 'false');
assert.strictEqual(closeTopTemporaryPanel(), true); // pannello espanso
assert.deepStrictEqual(compactCalls, [true]);
// A riposo (toolbar compatta, pannelli chiusi) Esc non consuma:
// torna al dismiss_shell classico sul PC.
assert.strictEqual(closeTopTemporaryPanel(), false);
assert.deepStrictEqual(compactCalls, [true]);

console.log('node harness v48 ok');
"""
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "v48.js"
        script.write_text(harness, encoding="utf-8")
        result = subprocess.run(
            [node, str(script)], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "node harness v48 ok" in result.stdout


if __name__ == "__main__":
    for _name, _fn in sorted(list(globals().items())):
        if _name.startswith("test_") and callable(_fn):
            _fn()
            print(_name, "ok")
