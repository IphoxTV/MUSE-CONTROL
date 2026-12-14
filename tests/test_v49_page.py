#!/usr/bin/env python3
"""Regressioni v50 lato pagina (solo page.html).

Audit v48 coperto:
- snapshot/search/audit su default v47 inesistente: percorso vuoto
  o cartella estratta di versione precedente inesistente migrato
  alla base corrente dichiarata dal server (base_root/roots[0]),
  bozza editor conservata; percorso esistente/scelto mai toccato;
- UI classica preservata: desktop dominante, toolbar sottile,
  Audit tecnico in toolbar; pannelli aperti piu' stretti
  (editor non meta' destra, output audit compatto), temporanei
  chiudibili X/Esc, niente auto-open editor/output al reload;
- status leggibile: essenziale con wrap (3 righe), completo in
  title/clic, niente troncamento a meta' frase;
- bozza legacy (marker/path v46-v48) recuperata come legacy da
  verificare, mai presentata come file corrente;
- selftest one-click esposto in toolbar accanto ad Audit tecnico
  (stato fresco selftest_status + report + istruzione esecuzione);
- versioni/storage v50: chiavi/schema nuovi, legacy migrati o
  invalidati in modo pulito. Contratto wire invariato (v48.1):
  nessuna azione nuova lato pagina.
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


def _css_block(selector: str) -> str:
    i = PAGE.index("\n  " + selector + " {")
    return PAGE[i:PAGE.index("}", i)]


def _width_px(block: str) -> int:
    return int(re.search(r"width:min\((\d+)px", block).group(1))


def test_version_v50() -> None:
    assert "<title>MUSE//CONTROL v72</title>" in PAGE
    assert "PAGE_VERSION = 'v72'" in PAGE
    assert 'id="onboardingTitle">MUSE//CONTROL v72' in PAGE
    # Contratto wire invariato: nessuna azione nuova in v50 pagina.
    assert "CONTRACT_VERSION = 'v72.1'" in PAGE
    assert "AVVIA.bat" not in PAGE


def test_storage_v50_keys_and_legacy() -> None:
    for key in ("muse-control-monitor-v72", "muse-editor-draft-v72",
                "muse-control-jobs-v53",
                "muse-control-last-output-v53",
                "muse-control-onboarding-v72",
                "muse-control-client-id-v53"):
        assert key in PAGE, key
    # Legacy v48 dichiarati per migrazione/invalidazione pulita.
    for key in ("muse-control-monitor-v48", "muse-editor-draft-v48",
                "muse-control-jobs-v48",
                "muse-control-last-output-v48",
                "muse-control-onboarding-v48",
                "muse-control-client-id-v48"):
        assert key in PAGE, key
    assert "v: 53, schema: 'v53'" in PAGE
    assert "JSON.stringify({schema:'v53', records})" in PAGE
    assert "lastWsResult = {schema:'v53'" in PAGE
    assert "saved.schema !== 'v53'" in PAGE


def test_default_path_migration_wiring() -> None:
    assert "function staleVersionedPathVersion(" in PAGE
    assert "function pathMigrationDecision(" in PAGE
    assert "async function ensureProjectPathForRead(" in PAGE
    assert "serverBaseRoot" in PAGE and "data.base_root" in PAGE
    assert "state.base_root" in PAGE
    # Snapshot/search/audit passano dalla migrazione prima di partire.
    for marker in ("ensureProjectPathForRead('Project snapshot')",
                   "ensureProjectPathForRead('Search text')",
                   "ensureProjectPathForRead('Technical audit')"):
        assert marker in PAGE, marker
    # Probe esistenza read-only e silenzioso, bozza persistita intatta.
    ensure = _function_source("ensureProjectPathForRead")
    assert "action:'list_dir'" in ensure and "quiet:true" in ensure
    assert "persistEditorDraft()" in ensure
    assert "wsPath.value !== asked" in ensure  # cambio utente rispettato


def test_ui_classica_toolbar_audit_selftest() -> None:
    # Desktop dominante + toolbar sottile preservati.
    stage = _css_block("#stage")
    assert "position:fixed" in stage and "inset:0" in stage
    assert '<section id="workspace" class="compact" data-compact="1"' in PAGE
    compact = _css_block("#workspace.compact")
    assert int(re.search(r"height:(\d+)px", compact).group(1)) <= 48
    # Audit tecnico e Selftest one-click in toolbar (prima del
    # pannello espanso), in quest'ordine.
    toolbar = PAGE.index('id="wsAudit"')
    selftest = PAGE.index('id="wsSelftest"')
    path_field = PAGE.index('id="wsPath"')
    assert toolbar < selftest < path_field
    assert ">Technical audit</button>" in PAGE
    assert ">Selftest</button>" in PAGE
    assert PAGE.count('id="wsSelftest"') == 1
    # Click: stato fresco dall'azione dedicata + istruzione esatta.
    assert "action:'selftest_status'" in PAGE
    assert "tools\\\\SELFTEST.bat" in PAGE
    assert "install_selftest.bat" in PAGE
    assert "'windows selftest: status and report'" in PAGE


def test_pannelli_stretti_temporanei() -> None:
    assert _width_px(_css_block("#wsEditorWrap")) <= 420
    assert _width_px(_css_block("#wsOutputWrap")) <= 440
    assert _width_px(_css_block("#wsClipWrap")) <= 360
    assert _width_px(_css_block("#workspace:not(.compact)")) <= 460
    # A 1280px editor+output aperti lasciano il desktop dominante.
    assert 420 + 440 < 1280 * 0.75
    panels = _css_block("#wsEditorWrap, #wsClipWrap, #wsOutputWrap")
    assert "display:none" in panels and "position:fixed" in panels
    for close_id in ("wsEditorClose", "wsOutputClose", "wsClipClose"):
        assert f'id="{close_id}" class="panelClose"' in PAGE, close_id
    # Niente auto-open al reload: restore bozza/output non aprono.
    restore = _function_source("restoreEditorDraft")
    assert "wsEditorWrap" not in restore
    assert "draft-pending" in restore
    restore_out = _function_source("restoreWsOutput")
    assert "classList.add('open')" not in restore_out


def test_status_essenziale_leggibile() -> None:
    status = _css_block("#status")
    assert "-webkit-line-clamp:3" in status
    assert "max-width:min(72vw,520px)" in status
    assert "#status.expanded" in PAGE
    assert "const statusEssential =" in PAGE
    assert "controls shown ${acct.shown}/${acct.total}" in PAGE
    assert "statusEl.classList.contains('expanded')" in PAGE
    assert "statusEl.title !== statusTitle" in PAGE  # completo in title
    assert "statusEl.addEventListener('click'" in PAGE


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
        "fmtText", "fmtCount", "fmtBool", "asObject", "normalizeLabelKey",
        "cleanLabel", "isSelfSemanticElement", "selftestVersionState", "selftestStatusText",
        "staleVersionedPathVersion", "pathMigrationDecision",
        "parseEditorDraft", "persistEditorDraft", "restoreEditorDraft",
    ]
    harness = "\n".join(_function_source(name) for name in functions)
    harness += r"""
const assert = require('node:assert');
const PAGE_VERSION = 'v72';

// ---- default stale: rilevamento e decisione migrazione ----
assert.strictEqual(
  staleVersionedPathVersion('C:\\Users\\x\\muse-control-v47'), 47);
assert.strictEqual(
  staleVersionedPathVersion('C:\\muse-control-v48\\src'), 48);
assert.strictEqual(
  staleVersionedPathVersion('C:\\muse-control-v72'), null);
assert.strictEqual(staleVersionedPathVersion('D:\\progetto'), null);
assert.strictEqual(staleVersionedPathVersion(''), null);
// Vuoto -> base corrente.
assert.deepStrictEqual(pathMigrationDecision('', 'C:\\', ''),
  {path:'C:\\', migrated:true,
   reason:'empty path: using the current base'});
// v47 inesistente -> base corrente.
const mig = pathMigrationDecision(
  'C:\\Users\\x\\muse-control-v47', 'C:\\', 'La cartella non esiste');
assert.strictEqual(mig.migrated, true);
assert.strictEqual(mig.path, 'C:\\');
assert.ok(mig.reason.includes('v47 does not exist'), mig.reason);
// v47 esistente (probe ok) -> mai toccato.
const keep = pathMigrationDecision(
  'C:\\Users\\x\\muse-control-v47', 'C:\\', '');
assert.strictEqual(keep.migrated, false);
assert.strictEqual(keep.path, 'C:\\Users\\x\\muse-control-v47');
// Errore inconcludente -> invariato; percorso scelto -> invariato.
assert.strictEqual(pathMigrationDecision(
  'C:\\muse-control-v47', 'C:\\', 'timeout').migrated, false);
assert.strictEqual(pathMigrationDecision(
  'D:\\progetto', 'C:\\', 'La cartella non esiste').migrated, false);
// Base ignota -> nessuna migrazione inventata.
assert.strictEqual(pathMigrationDecision('', '', '').migrated, false);

// ---- selftest in toolbar: label propria, stato/istruzione ----
assert.strictEqual(isSelfSemanticElement(
  {role:'Button', name:'Selftest'}, 'Selftest'), true);
assert.strictEqual(isSelfSemanticElement(
  {role:'Button', automation_id:'wsSelftest', name:'X'}, 'X'), true);
const noInfo = selftestStatusText(null);
assert.ok(noInfo.includes('SELFTEST.bat') &&
  noInfo.includes('report.html'), noInfo);

// ---- bozza legacy: contenuto si', corrente no, niente auto-open ----
assert.strictEqual(parseEditorDraft(JSON.stringify(
  {v:53, schema:'v53', text:'x', source:'file'})).schema, 'v53');
assert.strictEqual(parseEditorDraft(JSON.stringify(
  {v:48, schema:'v48', text:'x', source:'file'})).schema, 'legacy');
const EDITOR_DRAFT_KEY = 'muse-editor-draft-v72';
const EDITOR_DRAFT_LEGACY_KEYS = ['muse-editor-draft-v48',
  'muse-editor-draft'];
const EDITOR_DRAFT_MAX = 200000;
const storage = new Map();
const safeStorage = {
  get: (kind, key) => storage.has(key) ? storage.get(key) : null,
  set: (kind, key, value) => { storage.set(key, value); return true; },
  remove: (kind, key) => storage.delete(key),
};
const toggleClasses = new Set();
const els = {
  wsText: {value:''}, wsPath: {value:''},
  wsToggleEditor: {attrs:{}, title:'',
    setAttribute(k, v) { this.attrs[k] = v; },
    classList:{add:c => toggleClasses.add(c),
               remove:c => toggleClasses.delete(c)}},
  wsEditorLabel: {textContent:''},
};
const document = {getElementById: id => els[id] || null};
const $ = id => els[id];
let editorDirty = false, editorLoadedText = '', editorSource = 'empty';
let editorSourcePath = '', editorSourcePaths = [];
let editorBaseLabel = '', editorOverwriteArmed = '', saveConfirmArmed = '';
let editorNewlineStyle = 'none';
let wsSha = '', wsShaPath = '';
let lastHint = '';
function refreshEditorLabel() {}
function setWsHint(text) { lastHint = text; }
// Bozza v48 con marker/path v46: testo conservato, etichetta pulita.
storage.set('muse-editor-draft-v48', JSON.stringify({
  v:48, schema:'v48', text:'testo bozza da conservare',
  loadedText:'testo bozza da conservare', dirty:false, source:'file',
  sourcePath:'C:\\muse-control-v46\\marker.txt',
  path:'C:\\Users\\x\\muse-control-v47',
  label:'Contenuto di C:\\muse-control-v46\\marker.txt',
  sha:'abc', shaPath:'C:\\muse-control-v46\\marker.txt'}));
assert.strictEqual(restoreEditorDraft(), true);
assert.strictEqual(els.wsText.value, 'testo bozza da conservare');
assert.strictEqual(editorSource, 'restored-unknown');
assert.strictEqual(editorSourcePath, '');
assert.deepStrictEqual(editorSourcePaths, []);
assert.strictEqual(editorDirty, true);
assert.strictEqual(wsSha, '');
assert.ok(editorBaseLabel.includes('Legacy draft recovered'),
  editorBaseLabel);
assert.ok(!editorBaseLabel.includes('v46'), editorBaseLabel);
assert.ok(!editorBaseLabel.includes('marker'), editorBaseLabel);
assert.ok(lastHint.includes('not the current file'), lastHint);
assert.strictEqual(els.wsToggleEditor.attrs['aria-pressed'], 'false');
assert.strictEqual(toggleClasses.has('draft-pending'), true);
assert.strictEqual(storage.has('muse-editor-draft-v48'), false);
const migrated = JSON.parse(storage.get(EDITOR_DRAFT_KEY));
assert.strictEqual(migrated.schema, 'v53');
assert.strictEqual(migrated.text, 'testo bozza da conservare');
assert.strictEqual(migrated.source, 'restored-unknown');
assert.strictEqual(migrated.sourcePath, '');
assert.strictEqual(migrated.sha, '');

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
