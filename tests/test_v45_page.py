#!/usr/bin/env python3
"""Regressioni v45 lato pagina (solo page.html).

FAIL coperti:
- Porta qui sostituito da scan transitorio/vuoto/<1 s: fusione stato
  noto + scan nuovo, isteresi rimozione (>=2 conferme su >=1 s),
  identità canonica tra fonti, foreground preservato nel transitorio;
- editor reload: bozza/contenuto ripristinati con dirty/source/path,
  mai editor vuoto se bozza salvata;
- conti footer incoerenti: mostrati+omessi+duplicati+fuori vista =
  totale, fonte unica, incoerenza server dichiarata;
- dedup ricorsivo/triplicazioni e pannello self lato render;
- selezione campo auto: mai campo ambiguo/self auto-selezionato,
  selezione esplicita stabile (anche finestra);
- menu stale: dopo Esc/dismiss/azione overlay menu invalidato
  finché uno scan fresco non lo conferma;
- AltTab: label/stato di ritorno coerenti;
- SICUREZZA target tastiera: Digita/key/type solo con finestra
  target esplicita bloccata (hwnd/processo/titolo), payload con
  target_identity, abort se assente/Brave/chat/self/shell o
  foreground cambiato; fisico armato non basta.

Test statici + harness Node sulle funzioni estratte + node --check
sullo script intero. Nessuna dipendenza dal server Python.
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
    """Estrae una function declaration bilanciando le graffe e
    saltando stringhe/commenti (le regex delle funzioni estratte
    non contengono graffe sbilanciate)."""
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
def test_porta_qui_merge_single_render_static() -> None:
    merge = _function_source("mergeWindows")
    assert "absentComplete >= 2" in merge
    assert "now - entry.absentSince >= 1000" in merge
    assert "now - entry.at >= 1000" in merge
    assert "incomingKeys" in merge  # identità canonica, non chiave grezza
    # refreshFastState: merge prima di select/render (unico render).
    fast = _segment("async function refreshFastState()",
                    "moveHereEl.addEventListener")
    assert fast.index("mergeWindows(state.windows") < \
        fast.index("syncWindowSelect()")
    assert fast.index("mergeWindows(state.windows") < \
        fast.index("renderSemantic()")
    # Porta qui: self esclusa dal render, conti classificati sempre.
    render = _segment("function renderSemantic()",
                      "function mergeWindows")
    assert "isSelfWindow(win)" in render
    assert "windowsSelfExcludedCount" in render
    assert "windowsHiddenCount" in render


def test_editor_draft_static() -> None:
    assert "function persistEditorDraft()" in PAGE
    assert "function restoreEditorDraft()" in PAGE
    assert "function parseEditorDraft(" in PAGE
    assert "restoreEditorDraft()" in PAGE
    # Persistenza a ogni modifica/caricamento/clear/path/pagehide.
    assert PAGE.count("persistEditorDraft()") >= 6
    assert "editorDirty = draft.dirty" in PAGE
    assert "editorSource = draft.source" in PAGE
    assert "editorSourcePath = draft.sourcePath" in PAGE
    # Mai prompt beforeunload (batteria v44).
    assert "addEventListener('beforeunload'" not in PAGE


def test_footer_counts_single_source_static() -> None:
    assert "function semanticCountAccounting(" in PAGE
    assert "controls shown ${acct.shown}/${acct.total}" in PAGE
    assert "omitted ${acct.omitted}" in PAGE
    assert "duplicates removed ${acct.duplicates}" in PAGE
    assert "out of view ${acct.outside}" in PAGE
    assert "inconsistent counts" in PAGE
    assert "total from components" in PAGE
    # Niente denominatore server separato / mascheramento Math.max.
    assert "semanticElementCount = Math.max(" not in PAGE
    assert "semanticRawCount = Math.max(" not in PAGE
    assert "semanticPresentedCount = elements.length" in PAGE
    assert "semanticPreFilteredCount" in PAGE


def test_self_dedup_field_menu_alttab_static() -> None:
    assert "function isSelfSemanticElement(" in PAGE
    assert "function dedupeSemanticCandidates(" in PAGE
    assert "isSelfSemanticElement(item, label)" in PAGE
    # Selezione esplicita: placeholder, niente auto foreground/prima.
    assert "no automatic selection" in PAGE
    assert "windows.find(win => win.foreground) || windows[0]" not in PAGE
    assert "previousMatches.length === 1" in PAGE
    # Menu stale invalidato fino a scan fresco.
    assert "function invalidateMenuOverlay(" in PAGE
    assert "function clearMenuOverlayInvalidation(" in PAGE
    assert "menuOverlayInvalidatedAt && isMenuOverlayItem(item)" in PAGE
    assert "clearMenuOverlayInvalidation(scanStartedAtWall)" in PAGE
    assert "scanAgeMs <= 2500" in PAGE
    # AltTab coerente.
    assert "function altTabOutcome(" in PAGE
    assert "Alt+Tab inconsistent" in PAGE
    assert "outcome.label" in PAGE


def test_type_target_contract_static() -> None:
    # Indicatore esatto e selettore/lock espliciti.
    assert 'id="wsTypeTarget"' in PAGE
    assert 'id="wsLockTypeTarget"' in PAGE
    assert "NO TARGET — Typing blocked" in PAGE
    assert "Keyboard target: ${identity.title} · " in PAGE
    assert "hwnd ${identity.native_handle}" in PAGE
    # Payload contratto unico.
    assert "target_identity:{native_handle:int, " in PAGE
    assert "snapshot.target_identity = gate.identity" in PAGE
    assert "['type','key','key_down','key_up'].includes(snapshot.action)" in PAGE
    assert "typeTargetGate(entry.payload.action" in PAGE  # re-check coda
    # Conferma mostra target; risultato server nomi esatti.
    assert "typeTargetText" in PAGE
    for name in ("typed.target", "typed.foreground_before",
                 "typed.foreground_after", "typed.abort_reason",
                 "typed.typed_chars"):
        assert name in PAGE, name
    # Mai auto dal foreground: lock solo da selezione/automazione.
    assert "lockTypeTarget(win, 'user')" in PAGE
    assert "window.lockTypeTargetByHandle" in PAGE
    assert "mai auto dal foreground generico" in PAGE
    # Default semantic_set_value dichiarato nei blocchi.
    assert "semantic_set_value" in PAGE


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
def test_node_v45_behavior() -> None:
    node = shutil.which("node") or shutil.which("nodejs")
    if not node:
        print("skip: node non disponibile")
        return
    functions = [
        "fmtText", "fmtCount", "fmtBool", "finiteOrNull",
        "asObject", "asObjectArray",
        "normalizeLabelKey", "cleanLabel", "semanticIdentity",
        "isMenuLike", "isSelfWindow", "isSelfSemanticElement",
        "isMenuOverlayItem", "dedupeSemanticCandidates",
        "semanticCountAccounting", "parseEditorDraft",
        "persistEditorDraft", "restoreEditorDraft",
        "cleanWindowTitle", "sameWindowIdentity",
        "mergeWindows", "altTabOutcome",
        "semanticFieldIdentityKey", "syncSemanticFieldSelect",
        "windowSelectLabel", "syncWindowSelect",
        "typeTargetIdentity", "forbiddenTypeTargetReason",
        "typeTargetLabel", "renderTypeTargetIndicator",
        "noteTypeTargetBlocked", "unlockTypeTarget",
        "currentForegroundWindow", "lockTypeTarget",
        "typeTargetGate", "onTypeTargetForegroundChanged",
        "validateOutgoing",
    ]
    harness = "\n".join(_function_source(name) for name in functions)
    harness += r"""
const assert = require('node:assert');
// Globali target dichiarati prima di mergeWindows (come in pagina).
let lockedTypeTarget = null, typeTargetBlockedReason = '';
let typeTargetNoticeAt = 0, lastWindowsMergeAt = 0;
const pressedKeyTargets = new Map();
const TYPE_KEY_ACTIONS = ['type', 'key', 'key_down', 'key_up'];
let physicalArmed = true;

// ---- prefissi ruolo ricorsivi ----
assert.strictEqual(cleanLabel({role:'Button', name:'Button: Button: Start'}), 'Start');
assert.strictEqual(cleanLabel({role:'Button', name:'MenuItem: Button: Start'}), 'Start');
assert.strictEqual(cleanLabel({role:'Edit', name:'Edit: Edit: Edit: Cerca'}), 'Cerca');
assert.strictEqual(cleanLabel({role:'Button', name:'Menu: impostazioni'}), 'Menu: impostazioni');
assert.strictEqual(
  semanticIdentity({role:'Button', name:'Button: Button: Start'}, 'Start').name,
  'Start');

// ---- pannello self ----
let windowsList = [{title:'MUSE//CONTROL v44', native_handle:99,
  is_control_window:true}];
assert.strictEqual(isSelfSemanticElement({role:'Edit', automation_id:'wsText', name:'Contenuto'}, 'Contenuto'), true);
assert.strictEqual(isSelfSemanticElement({role:'Button', name:'Porta qui: Foo'}, 'Porta qui: Foo'), true);
assert.strictEqual(isSelfSemanticElement({role:'Button', is_control_browser:true, name:'Salva'}, 'Salva'), true);
assert.strictEqual(isSelfSemanticElement({role:'Button', native_handle:99, name:'Salva'}, 'Salva'), true);
assert.strictEqual(isSelfSemanticElement({role:'Button', name:'Salva'}, 'Salva'), false);
assert.strictEqual(isSelfWindow({title:'MUSE//CONTROL v44'}), true);
assert.strictEqual(isSelfWindow({title:'Documento'}), false);

// ---- menu overlay ----
assert.strictEqual(isMenuOverlayItem({role:'MenuItem', source:'menu'}), true);
assert.strictEqual(isMenuOverlayItem({role:'ListItem', source:'shell', surface:'start'}), true);
assert.strictEqual(isMenuOverlayItem({role:'Button', source:'shell', surface:'taskbar'}), false);
assert.strictEqual(isMenuOverlayItem({role:'Button', source:'foreground'}), false);

// ---- dedup triplicazioni ----
function cand(label, identity) {
  return {label, keyLabel: normalizeLabelKey(label), identity};
}
const tri = dedupeSemanticCandidates([
  cand('Start', {element_id:'e1', automation_id:'StartButton', native_handle:1, role:'Button'}),
  cand('Button: Start', {element_id:'e2', automation_id:'StartButton', native_handle:2, role:'Text'}),
  cand('Start', {element_id:'e1', automation_id:'', native_handle:0, role:'Custom'}),
  cand('Apri', {element_id:'e3', automation_id:'a', native_handle:3, role:'MenuItem'}),
  cand('Apri', {element_id:'e4', automation_id:'b', native_handle:4, role:'MenuItem'}),
]);
assert.strictEqual(tri.kept.length, 3);
assert.strictEqual(tri.removed, 2);

// ---- conti footer: equazione sempre, incoerenza dichiarata ----
const okAcct = semanticCountAccounting({shown:10, skipped:2, capOmitted:1,
  menuOmitted:1, preFiltered:1, hidden:0, visualDuplicates:2,
  serverDuplicates:3, outside:1, presented:18, elementCount:20,
  rawCount:23});
assert.strictEqual(okAcct.consistent, true, JSON.stringify(okAcct));
assert.strictEqual(okAcct.shown + okAcct.omitted + okAcct.duplicates +
  okAcct.outside, okAcct.total);
assert.strictEqual(okAcct.total, 23);
const badAcct = semanticCountAccounting({shown:10, skipped:0, capOmitted:0,
  menuOmitted:0, preFiltered:0, hidden:0, visualDuplicates:0,
  serverDuplicates:0, outside:0, presented:10, elementCount:4,
  rawCount:99});
assert.strictEqual(badAcct.consistent, false);
assert.ok(badAcct.problems.length >= 2);
assert.strictEqual(badAcct.total, 10); // componenti, non raw/element
assert.strictEqual(badAcct.shown + badAcct.omitted + badAcct.duplicates +
  badAcct.outside, badAcct.total);

// ---- Porta qui: isteresi rimozione, vuoto/transitorio, identità ----
let windowsSeen = new Map();
windowsList = [];
const winA = {title:'A', native_handle:11, x:0, y:0, width:100, height:100, foreground:true};
const winB = {title:'B', native_handle:22, x:200, y:0, width:100, height:100};
mergeWindows([winA, winB], true, 10000);
assert.deepStrictEqual(windowsList.map(w => w.title).sort(), ['A', 'B']);
// Scan <1 s senza B: lista nota non sostituita.
mergeWindows([winA], true, 10200);
assert.ok(windowsList.some(w => w.title === 'B'), 'B rimossa da scan <1s');
mergeWindows([winA], true, 10600);
assert.ok(windowsList.some(w => w.title === 'B'), 'B rimossa senza 1s di conferme');
mergeWindows([winA], true, 11500);
assert.ok(!windowsList.some(w => w.title === 'B'), 'B non rimossa dopo conferme');
// Scan vuoto transitorio non svuota.
mergeWindows([], true, 11600);
assert.ok(windowsList.some(w => w.title === 'A'), 'vuoto transitorio svuota');
mergeWindows([], true, 12000);
assert.ok(windowsList.some(w => w.title === 'A'));
mergeWindows([], true, 13000);
assert.strictEqual(windowsList.length, 0);
// Stessa finestra con chiave diversa si fonde, triplicata una volta.
windowsSeen = new Map(); windowsList = [];
mergeWindows([{title:'Impostazioni', native_handle:123, x:0, y:0,
  width:800, height:600}], true, 20000);
mergeWindows([{title:'Impostazioni', x:0, y:0, width:800, height:600,
  class_name:'ApplicationFrameWindow'},
  {title:'Impostazioni', native_handle:123, x:0, y:0, width:800, height:600},
  {title:'Impostazioni', native_handle:123, x:0, y:0, width:800, height:600}],
  true, 20400);
assert.strictEqual(windowsList.length, 1);
// Foreground preservato nel transitorio, perso solo dopo conferma 1 s.
windowsSeen = new Map(); windowsList = [];
mergeWindows([{...winA}, {...winB}], true, 30000);
mergeWindows([{...winA, foreground:false}, {...winB, foreground:false}],
  true, 30200);
assert.strictEqual(windowsList.find(w => w.title === 'A').foreground, true);
mergeWindows([{...winA, foreground:false}, {...winB, foreground:false}],
  true, 31500);
assert.strictEqual(windowsList.find(w => w.title === 'A').foreground, false);

// ---- editor draft: parse + persist/restore con DOM finto ----
const legacy = parseEditorDraft(JSON.stringify({text:'ciao', path:'C:\\a.txt'}));
assert.strictEqual(legacy.source, 'restored-unknown');
assert.strictEqual(legacy.dirty, true);
assert.strictEqual(legacy.path, 'C:\\a.txt');
assert.strictEqual(parseEditorDraft('non json'), null);
assert.strictEqual(parseEditorDraft(JSON.stringify({text:42})), null);

const EDITOR_DRAFT_KEY = 'muse-editor-draft';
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
let wsSha = '', wsShaPath = '';
function refreshEditorLabel() {}
// Bozza dirty da file: reload ripristina tutto, mai vuoto.
els.wsText.value = 'testo modificato';
els.wsPath.value = 'C:\\doc.txt';
editorLoadedText = 'testo originale'; editorDirty = true;
editorSource = 'file'; editorSourcePath = 'C:\\doc.txt';
editorSourcePaths = ['C:\\doc.txt'];
editorBaseLabel = 'Contenuto di C:\\doc.txt';
wsSha = 'abc'; wsShaPath = 'C:\\doc.txt';
assert.strictEqual(persistEditorDraft(), true);
// Simula reload: stato pagina azzerato, storage resta.
els.wsText.value = ''; els.wsPath.value = '';
editorLoadedText = ''; editorDirty = false; editorSource = 'empty';
editorSourcePath = ''; editorSourcePaths = []; wsSha = ''; wsShaPath = '';
assert.strictEqual(restoreEditorDraft(), true);
assert.strictEqual(els.wsText.value, 'testo modificato');
assert.strictEqual(editorDirty, true);
assert.strictEqual(editorSource, 'file');
assert.strictEqual(editorSourcePath, 'C:\\doc.txt');
assert.strictEqual(els.wsPath.value, 'C:\\doc.txt');
assert.strictEqual(wsSha, 'abc');
// Contenuto pulito caricato: anche lui sopravvive al reload.
els.wsText.value = editorLoadedText; editorDirty = false;
persistEditorDraft();
els.wsText.value = ''; editorSource = 'empty';
assert.strictEqual(restoreEditorDraft(), true);
assert.strictEqual(els.wsText.value, 'testo originale');
assert.strictEqual(editorDirty, false);

// ---- selezione campo/finestra: mai auto, esplicita stabile ----
class FakeSelect {
  constructor() { this.options = []; this.value = ''; }
  set textContent(v) { if (v === '') { this.options = []; this.value = ''; } }
  get textContent() { return ''; }
  appendChild(option) {
    this.options.push(option);
    if (this.options.length === 1) this.value = option.value;
  }
}
const fieldSelect = new FakeSelect();
const windowSelect = new FakeSelect();
els.wsSemanticField = fieldSelect;
els.wsWindow = windowSelect;
document.createElement = () => ({value:'', textContent:''});
let semanticElements = [
  {role:'Edit', name:'Cerca', automation_id:'q1', element_id:'f1', x:0, y:0, width:100, height:20, source:'foreground'},
  {role:'Edit', name:'Cerca', automation_id:'q1', element_id:'f1', x:0, y:0, width:100, height:20, source:'foreground'},
  {role:'Edit', name:'Cerca', automation_id:'q2', element_id:'f2', x:0, y:50, width:100, height:20, source:'foreground'},
  {role:'Edit', name:'Contenuto file', automation_id:'wsText', element_id:'self1', x:0, y:90, width:100, height:20},
];
let semanticError = '', semanticSource = '', semanticErrorKind = '';
let lastSemanticTarget = null;
syncSemanticFieldSelect();
// Placeholder + 2 campi unici (triplicato dedup, self escluso), valore vuoto.
assert.strictEqual(fieldSelect.options.length, 3);
assert.strictEqual(fieldSelect.value, '');
// Scelta esplicita stabile tra scan.
fieldSelect.value = fieldSelect.options[2].value;
syncSemanticFieldSelect();
assert.strictEqual(fieldSelect.value, fieldSelect.options[2].value);
// Target noto ambiguo/assente non auto-seleziona.
fieldSelect.value = '';
lastSemanticTarget = {role:'Edit', name:'Cerca', automation_id:'q9',
  element_id:'zz', native_handle:0, source:'foreground'};
syncSemanticFieldSelect();
assert.strictEqual(fieldSelect.value, '');

windowsList = [
  {title:'MUSE//CONTROL v44', native_handle:99, is_control_window:true, process_name:'brave'},
  {title:'A', native_handle:11, foreground:true, process_name:'notepad'},
  {title:'A', native_handle:11, foreground:true, process_name:'notepad'},
  {title:'B', native_handle:22, process_name:'code'},
  {title:'Chat - Brave', native_handle:33, process_name:'brave', is_brave:true},
  {title:'WhatsApp', native_handle:44, process_name:'whatsapp'},
  {title:'Program Manager', native_handle:55, process_name:'explorer'},
];
syncWindowSelect();
assert.strictEqual(windowSelect.options.length, 3); // placeholder + A + B
assert.strictEqual(windowSelect.value, ''); // niente auto foreground
windowSelect.value = '22';
syncWindowSelect();
assert.strictEqual(windowSelect.value, '22'); // esplicita stabile

// ---- AltTab coerente ----
let outcome = altTabOutcome({verified:true, mouse_used:false,
  keyboard_used:true, foreground_after:{title:'B'}}, 'A');
assert.strictEqual(outcome.verified, true);
assert.strictEqual(outcome.label, 'Alt+Tab → B');
outcome = altTabOutcome({verified:true, foreground_after:{title:'A'}}, 'A');
assert.strictEqual(outcome.verified, false);
assert.strictEqual(outcome.coherent, false);
assert.strictEqual(outcome.label, 'Alt+Tab');
assert.strictEqual(outcome.mouse, 'n/a');
outcome = altTabOutcome({verified:true,
  foreground_after:{title:'MUSE//CONTROL v44'}}, 'A');
assert.strictEqual(outcome.verified, false);
outcome = altTabOutcome({verified:false, note:'no'}, 'A');
assert.strictEqual(outcome.verified, false);
assert.strictEqual(outcome.coherent, true);


// ---- target tastiera bloccato (sicurezza) ----
lockedTypeTarget = null; typeTargetBlockedReason = '';
typeTargetNoticeAt = 0; lastWindowsMergeAt = Date.now();
physicalArmed = true;
const CONTRACT_VERSION = 'v45-test';
const ACTION_REQUIRED = {type:['text'], key:['key'],
  key_down:['key'], key_up:['key'], sequence:['steps']};
els.wsTypeTarget = {textContent:'', title:'',
  classList:{toggle(){}}};
els.wsLockTypeTarget = {textContent:'', setAttribute(){}};
function showError() {}
function wsShow() {}
function cancelPendingInput() { return 0; }
function invalidateTextConfirm() {}
let releaseAllSent = 0;
function send() { releaseAllSent += 1; return Promise.resolve({}); }

const notepad = {title:'note.txt - Blocco note', native_handle:111,
  process_name:'notepad', window_key:'wk-111', foreground:true,
  x:0, y:0, width:800, height:600};
const code = {title:'main.py - Code', native_handle:222,
  process_name:'code', window_key:'wk-222', foreground:false,
  x:0, y:0, width:800, height:600};
windowsList = [notepad, code];
lastWindowsMergeAt = Date.now();
// Fisico armato da solo non basta: nessun target = bloccato.
let gate = typeTargetGate('type', {action:'type', text:'ciao'});
assert.strictEqual(gate.ok, false);
assert.ok(gate.reason.includes('no keyboard target'));
// v46: lock = identità esplicita anche non-foreground (server raise
// all'azione armata); finestra ignota rifiutata, mai auto-foreground.
assert.ok(lockTypeTarget(code, 'utente'));
unlockTypeTarget('test');
assert.strictEqual(lockTypeTarget({native_handle:999}, 'utente'), null);
assert.strictEqual(lockedTypeTarget, null);
assert.strictEqual(els.wsTypeTarget.textContent,
  'NO TARGET — Typing blocked');
// Lock esplicito della finestra scelta in foreground.
const locked = lockTypeTarget(notepad, 'utente');
assert.deepStrictEqual(
  {native_handle:locked.native_handle, process_name:locked.process_name,
   title:locked.title, window_key:locked.window_key},
  {native_handle:111, process_name:'notepad',
   title:'note.txt - Blocco note', window_key:'wk-111'});
assert.strictEqual(els.wsTypeTarget.textContent,
  'Keyboard target: note.txt - Blocco note · notepad · hwnd 111');
gate = typeTargetGate('type', {action:'type', text:'ciao'});
assert.strictEqual(gate.ok, true);
assert.deepStrictEqual(gate.identity,
  {native_handle:111, process_name:'notepad',
   title:'note.txt - Blocco note', window_key:'wk-111',
   class_name:'', pid:0});
assert.strictEqual(typeof gate.identity.native_handle, 'number');
// Payload con target diversa dal lock: abort.
gate = typeTargetGate('key', {action:'key', key:'Enter',
  target_identity:{native_handle:222, process_name:'code',
    title:'main.py - Code', window_key:'wk-222'}});
assert.strictEqual(gate.ok, false);
// Disarmato: bloccato anche con target.
physicalArmed = false;
assert.strictEqual(typeTargetGate('type', {}).ok, false);
physicalArmed = true;
// Scan finestre vecchio: foreground non confermato, lock conservato.
lastWindowsMergeAt = Date.now() - 10000;
gate = typeTargetGate('type', {});
assert.strictEqual(gate.ok, false);
assert.ok(lockedTypeTarget);
lastWindowsMergeAt = Date.now();
// v46: foreground Brave/altra finestra non sblocca: server raise+verifica.
windowsList = [{...notepad, foreground:false},
               {...code, foreground:true}];
gate = typeTargetGate('type', {});
assert.strictEqual(gate.ok, true);
onTypeTargetForegroundChanged();
assert.ok(lockedTypeTarget);
unlockTypeTarget('test');
assert.strictEqual(typeTargetGate('type', {}).ok, false);
// Brave/chat/self/shell mai target.
for (const bad of [
  {title:'Chat - Brave', native_handle:1, process_name:'brave', is_brave:true, foreground:true},
  {title:'WhatsApp', native_handle:2, process_name:'whatsapp', foreground:true},
  {title:'MUSE//CONTROL v44', native_handle:3, process_name:'brave', is_control_window:true, foreground:true},
  {title:'Program Manager', native_handle:4, process_name:'explorer', foreground:true},
  {title:'Discord', native_handle:5, process_name:'discord', foreground:true},
]) {
  assert.ok(forbiddenTypeTargetReason(bad), bad.title);
  windowsList = [bad];
  assert.strictEqual(lockTypeTarget(bad, 'utente'), null, bad.title);
  assert.strictEqual(lockedTypeTarget, null);
}
// key_up di rilascio con stessa identità anche dopo sblocco.
pressedKeyTargets.set('KeyA',
  {native_handle:111, process_name:'notepad',
   title:'note.txt - Blocco note', window_key:'wk-111'});
gate = typeTargetGate('key_up', {action:'key_up', key:'a', code:'KeyA'});
assert.strictEqual(gate.ok, true);
assert.strictEqual(gate.identity.native_handle, 111);
// Contratto validateOutgoing: senza target_identity mai.
assert.throws(() => validateOutgoing({action:'type', text:'x'}),
  /target_identity/);
assert.throws(() => validateOutgoing({action:'key', key:'Enter'}),
  /target_identity/);
assert.throws(() => validateOutgoing({action:'sequence', steps:[
  {action:'type', text:'x'}]}), /target_identity/);
validateOutgoing({action:'type', text:'x', target_identity:{
  native_handle:111, process_name:'notepad',
  title:'note.txt - Blocco note', window_key:'wk-111'}});

console.log('node harness v45 ok');
"""
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "v45.js"
        script.write_text(harness, encoding="utf-8")
        result = subprocess.run(
            [node, str(script)], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "node harness v45 ok" in result.stdout


if __name__ == "__main__":
    for _name, _fn in sorted(list(globals().items())):
        if _name.startswith("test_") and callable(_fn):
            _fn()
            print(_name, "ok")
