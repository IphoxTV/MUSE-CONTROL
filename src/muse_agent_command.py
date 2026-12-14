"""Command/macro API v64: percorso primario di lavoro via web.

Audit v62 (punto di vista Brio via Brave DOM): comando sepolto nel
workspace compatto dell'HUD recupero (invisibile a riposo), sintassi
testo solo 6 verbi, output solo testo umano troncato, verifica launch
finta (qualsiasi finestra foreground), write non eseguito dichiarato
ok, nessun dry-run/idempotenza/undo/autocomplete/template, dettagli
errore persi in pagina.

v63: barra comandi fuori HUD (pagina), risultato JSON strutturato nel
DOM, suggest/template, dry-run con piano, idempotenza con replay,
undo scritture con token, verifica onesta (finestra corrispondente,
readback, returncode), errori strutturati con hint. Niente shell
libera, niente mouse/HUD nel percorso normale.
"""
from __future__ import annotations

import copy
import difflib
import hashlib
import json
import re
import secrets
import shlex
import time
import unicodedata
from pathlib import Path
from typing import Any

from muse_agent_apps import AppsMixin
from muse_agent_common import (AgentError,
    clamp_window_rect_to_monitor, is_protected_write_path)
from muse_agent_snapshot import guard_requested

COMMAND_VERBS = {
    "catalog": "Command/macro verbs, examples and templates",
    "suggest": "Autocomplete verbs/apps/templates by query",
    "apps": "Installed-app catalogue, query search",
    "launch": "Launch an app by name/query/path/uri, verify its window",
    "open": "Open a file/folder/program/uri",
    "list": "List a folder",
    "read": "Read a text file",
    "write": "Write a text file with SHA readback and undo_token",
    "replace": "Replace unique text with readback and undo_token",
    "undo": "Undo a write with undo_token",
    "run": "Closed project command (git/pytest/npm/cargo/dotnet)",
    "script": "Existing script or inline text, scripts gate",
    "windows": "Open windows",
    "focus": "Focus a window by handle/title/process",
    "move": "Move a window to a monitor",
    "window": "Minimize/restore/close a window",
    "status": "Agent/monitor/gate status",
    "macro": "Sequence of verbs in one call",
    "wait": "Bounded wait inside a macro",
    "wait_for": "Wait until a window title/process exists (no polling clicks)",
    "snap": "Snap a window visible on Monitor 1 (or chosen monitor) + focus",
    "paste": "Paste a whole text block in chunks to the direct target",
    "screenshot": "Force-fresh screenshot; with title/process, bring that window foreground first and verify it",
    "search": "Start-search replacement: resolve app catalog by query (never type into Start), launch=true opens best match",
    "launch_type": "Composite: launch + wait_for + snap/focus + paste + verify",
    "batch": "Alias of macro: semantic steps in one call, zero clicks",
    "read_snapshot": "Read-before-act snapshot: semantic UIA + stable 2-frame hash + OCR if available (honest if not)",
    "zoom": "Momentary lens: zoom <visible text> (or zoom alone=last/foreground); native crop, then back to the exact previous view; Shift+click does the same",
    "zoom_click": "Momentary lens + semantic click: zoom click <visible text>; read-before-act, re-read verify, then back to the exact previous view",
    "mosaic": "Switch view to all screens mosaic (alias monitor=all); labels/bounds in result",
    "monitor": "List monitors or switch view (mosaic/all/1/2/primary)",
    "ps": "Run PowerShell text/file (absolute interpreter resolver)",
    "shell": "Run cmd/batch text/file (honest error if cmd missing)",
}
ALIASES = {"app": "apps", "installed": "apps", "start": "launch",
           "run-app": "launch", "ls": "list", "cat": "read",
           "save": "write", "exec": "run", "powershell": "ps",
           "cmd": "shell",
           "complete": "suggest", "autocomplete": "suggest", "batch": "macro",
           "snapshot": "read_snapshot", "observe": "read_snapshot",
"mosaico": "mosaic", "schermi": "mosaic",
           "lens": "zoom", "lente": "zoom", "lens_click": "zoom_click",
           "start_search": "search", "find_app": "search",
           "app_search": "search", "cerca": "search"}

COMMAND_TEMPLATES = [
    {"name": "installed-apps", "label": "Installed apps",
     "text": "apps", "read_only": True},
    {"name": "windows", "label": "Open windows",
     "text": "windows", "read_only": True},
    {"name": "status", "label": "Agent status",
     "text": "status", "read_only": True},
    {"name": "launch-app", "label": "Launch app (edit the name)",
     "text": "launch Blocco note", "read_only": False},
    {"name": "write-read", "label": "Macro write+read file",
     "text": json.dumps({"action": "macro", "steps": [
         {"verb": "write", "args": {
             "path": "C:\\Users\\Public\\muse-example.txt",
             "text": "hello from Muse", "create_parent": True}},
         {"verb": "read", "args": {
             "path": "C:\\Users\\Public\\muse-example.txt"}}]},
         ensure_ascii=False),
     "read_only": False},
    {"name": "apps-windows", "label": "Macro apps+windows",
     "text": json.dumps({"action": "macro", "steps": [
         {"verb": "apps", "args": {"query": "blocco note"}},
         {"verb": "windows", "args": {}}]}, ensure_ascii=False),
     "read_only": True},
]

_IDEM_TTL_S = 600.0
_IDEM_CAP = 100
_UNDO_CAP = 50
# v73: OBS was visible after the old 3 s verifier had already failed
# the macro. Slow apps get a real wait; a macro gets one extra recheck
# before stop-on-error. Explicit verify_timeout_ms is always honoured.
LAUNCH_VERIFY_DEFAULT_TIMEOUT_MS = 20000
LAUNCH_VERIFY_MAX_TIMEOUT_MS = 60000
LAUNCH_MACRO_RECHECK_TIMEOUT_MS = 5000
LAUNCH_EXISTING_GRACE_MS = 1500


def re_split_words(text):
    return re.split(r'[^0-9a-zà-ÿ]+', text.lower())


class CommandMixin:
    def _read_before_act_guard(self, action, payload):
        """Guard v77-A; mixin standalone (test fake) senza snapshot:
        nessun guard richiesto = None, guard richiesto senza
        lettore = stop onesto, mai azione alla cieca."""
        fn = getattr(self, "read_before_act_guard", None)
        if callable(fn):
            return fn(action, payload)
        if guard_requested(payload):
            raise AgentError(
                "Read-before-act STOP: snapshot non disponibile "
                "in questo contesto; nessuna azione eseguita", 409,
                details={"kind": "read_before_act_unreadable",
                         "executed": False, "action": action})
        return None

    def _concrete_monitor_value(self, value=None):
        fn = getattr(self, "concrete_monitor", None)
        if callable(fn):
            return fn(value)
        selected = str(value or getattr(
            getattr(self, "config", None), "monitor", "") or "all")
        return "primary" if selected in {
            "all", "mosaic", "mosaico"} else selected

    @staticmethod
    def _unwrap(result: Any) -> dict[str, Any]:
        """_perform_guarded restituisce envelope {ok,action,result}.

        v62 lo trattava come risultato: readback vuoto, verifica
        falsa ma ok dichiarato. Qui si scarta l'envelope una volta.
        """
        if isinstance(result, dict) and isinstance(
                result.get("result"), dict) and "action" in result:
            return dict(result["result"])
        return dict(result) if isinstance(result, dict) else {
            "value": result}

    # -- catalogo / suggest ------------------------------------------
    def command_catalog(self) -> dict[str, Any]:
        return {
            "verified": True, "mouse_used": False, "keyboard_used": False,
            "hud_used": False, "input_mode": "command-api",
            "features": {
                "command_bar_outside_hud": True,
                "structured_json_result_dom": True,
                "suggest": True, "templates": True, "dry_run": True,
                "idempotency_key": True, "undo_write": True,
                "honest_verification": True,
                "launch_catalog_entry_verified": True,
                "launch_candidates_on_error": True,
                "launch_verify_default_timeout_ms":
                    LAUNCH_VERIFY_DEFAULT_TIMEOUT_MS,
                "launch_verify_existing_window": True,
                "launch_verify_process_title_match": True,
                "launch_slow_or_tray_declared": True,
                "macro_launch_recheck": True,
                "structured_errors": True,
                "web_mode_errors_doc": "docs/ERRORS-WEB-MODE.md",
                "typing_iterative_chunks": True,
                "focus_clamp_visible_monitor": True,
                "exact_window_focus": True,
                "screenshot_force_fresh": True,
                "keyboard_focus_verify_retry": True,
                "modifier_combo_no_char_leak": True,
                "start_search_via_command": True,
                "screenshot_foreground_verify": True,
                "mosaic_default_view": True,
                "mosaic_alias": "mosaic=all",
                "global_coordinates": "virtual_screen_pixels",
                "read_before_act": True,
                "read_snapshot_verb": True,
                "stable_frame_2_hash": True,
                "ocr_if_available_honest": True,
                "lens_zoom_no_coordinates": True,
                "lens_zoom_no_hud_controls": True,
                "lens_native_crop": True,
                "zoom_click_semantic_verified": True,
                "lens_transient": True,
                "lens_gesture": "Shift+click",
                "lens_return_view": "previous",
                "lens_return_previous_view": True,
                "lens_dezoom_restores_exact_previous_view": True,
                "mosaic_two_monitors_default": True,
            },
            "verbs": [{"verb": k, "description": v}
                      for k, v in COMMAND_VERBS.items()],
            "templates": COMMAND_TEMPLATES,
            "examples": [
                {"action": "command", "verb": "apps",
                 "args": {"query": "blocco note"}},
                {"action": "command", "verb": "launch",
                 "args": {"app": "Blocco note", "monitor": "mosaic"}},
                {"action": "command", "text": "zoom Save"},
                {"action": "command", "text": "zoom click Save"},
                {"action": "command", "verb": "zoom",
                 "args": {"text": "Save", "click": True}},
                {"action": "command", "verb": "read_snapshot",
                 "args": {"expected_text": "Blocco note"}},
                {"action": "command", "verb": "launch",
                 "args": {"app": "Blocco note",
                          "expected_window": {"title": "Blocco note"}}},
                {"action": "command", "text": "apps blocco note"},
                {"action": "command", "text": "write C:\\tmp\\a.txt :: ciao"},
                {"action": "command", "verb": "launch", "dry_run": True,
                 "args": {"app": "Blocco note"}},
                {"action": "macro", "idempotency_key": "job-1", "steps": [
                    {"verb": "write", "args": {
                        "path": "C:\\Users\\Public\\prova.txt",
                        "text": "ciao", "create_parent": True}},
                    {"verb": "read", "args": {
                        "path": "C:\\Users\\Public\\prova.txt"}}]},
            ],
            "text_syntax": (
                "apps [query] | launch <app> | open <path> | list <path> | "
                "read <path> | write <path> :: <testo> | run <cmd> <path> | "
                "script <path> | focus <titolo> | windows | status | "
                "suggest <query> | undo <token> | {JSON command/macro}"),
        }

    def _suggest(self, query: str) -> dict[str, Any]:
        q = str(query or "").strip().lower()
        # "launch bloc" / "apps bloc": query app dopo il verbo.
        app_query = q
        for prefix in ("launch ", "apps ", "open ", "start "):
            if q.startswith(prefix):
                app_query = q[len(prefix):].strip()
                break
        suggestions: list[dict[str, Any]] = []
        for verb, desc in COMMAND_VERBS.items():
            if not q or verb.startswith(q) or q in verb:
                suggestions.append({
                    "kind": "verb", "label": f"{verb} — {desc}",
                    "text": verb + " "})
        for tpl in COMMAND_TEMPLATES:
            if not q or q in tpl["name"] or q in tpl["label"].lower():
                suggestions.append({
                    "kind": "template", "label": tpl["label"],
                    "text": tpl["text"], "read_only": tpl["read_only"]})
        apps: list[dict[str, Any]] = []
        if len(app_query) >= 2:
            try:
                catalog = self._unwrap(self._perform_guarded(
                    "app_catalog",
                    {"action": "app_catalog", "query": app_query}))
                apps = list(catalog.get("apps") or [])[:8]
            except Exception:
                apps = []
            for app in apps:
                name = str(app.get("name") or "")
                if name:
                    launch_name = str(app.get("label") or name)
                    suggestions.append({
                        "kind": "app", "label": f"Launch {launch_name}",
                        "text": f"launch {launch_name}", "app": app})
        return {"query": query, "suggestions": suggestions[:24],
                "shown": min(len(suggestions), 24),
                "total": len(suggestions),
                "omitted": max(0, len(suggestions) - 24),
                "omitted_reason": "cap suggest" if len(suggestions) > 24 else "",
                "verified": True}

    # -- parsing ------------------------------------------------------
    @staticmethod
    def _parse_command_text(text: str) -> tuple[str, dict[str, Any]]:
        raw = str(text or "").strip()
        if raw.startswith("{"):
            try:
                payload = json.loads(raw)
            except ValueError as exc:
                raise AgentError(f"JSON comando non valido: {exc}", 400,
                                 details={"kind": "command_json_invalid"})
            if not isinstance(payload, dict):
                raise AgentError("JSON comando non oggetto", 400,
                                 details={"kind": "command_json_invalid"})
            verb = ALIASES.get(str(payload.get("verb") or "").lower(),
                               str(payload.get("verb") or "").lower())
            if payload.get("action") == "macro" or verb == "macro":
                return "macro", {"steps": payload.get("steps") or [],
                                 "stop_on_error": payload.get(
                                     "stop_on_error", True),
                                 "dry_run": bool(payload.get("dry_run")),
                                 "idempotency_key": str(
                                     payload.get("idempotency_key") or "")}
            if verb:
                return verb, dict(payload.get("args") or {})
            raise AgentError("JSON comando senza verb/action macro", 400,
                             details={"kind": "command_json_invalid"})
        # write <path> :: <testo> (testo libero, anche con spazi)
        low = raw.lower()
        if low.startswith("write ") and " :: " in raw:
            path, _, body = raw[6:].partition(" :: ")
            return "write", {"path": path.strip().strip('"'),
                             "text": body}
        parts = shlex.split(raw, posix=False)
        if not parts:
            raise AgentError("Comando vuoto", 400,
                             details={"kind": "command_empty"})
        verb = ALIASES.get(parts[0].lower(), parts[0].lower())
        rest = " ".join(p.strip('"') for p in parts[1:])
        if verb in {"ps", "shell", "script"}:
            # Raw remainder, not shlex-stripped: code keeps quotes.
            code = raw[len(parts[0]):].strip()
            return verb, {"text": code}
        if verb == "paste":
            return verb, {"text": raw[len(parts[0]):].strip()}
        if verb == "apps":
            return verb, {"query": rest}
        if verb == "search":
            return verb, {"query": rest}
        if verb in {"zoom", "zoom_click"}:
            click = verb == "zoom_click"
            text = rest
            if text.lower().startswith("click "):
                click, text = True, text[6:].strip()
            elif text.lower() == "click":
                click, text = True, ""
            return ("zoom_click" if click else "zoom"), {
                "text": text, "click": click}
        if verb == "launch":
            return verb, {"app": rest}
        if verb in {"open", "list", "read", "script"}:
            return verb, {"path": rest}
        if verb == "suggest":
            return verb, {"query": rest}
        if verb == "undo":
            return verb, {"undo_token": rest}
        if verb == "focus":
            return verb, {"title": rest}
        if verb == "run":
            bits = rest.split(None, 1)
            return verb, {"command": bits[0] if bits else "",
                          "path": bits[1] if len(bits) > 1 else ""}
        if verb in {"windows", "status", "catalog", "mosaic",
                    "read_snapshot", "zoom", "zoom_click"}:
            if verb in {"zoom", "zoom_click"}:
                return verb, {"text": "", "click": verb == "zoom_click"}
            return verb, {}
        if verb == "monitor":
            return verb, {"monitor": rest} if rest else {}
        close = difflib.get_close_matches(verb, COMMAND_VERBS, n=3)
        raise AgentError(
            f"Verbo testo non supportato: {verb}."
            + (f" Forse: {', '.join(close)}." if close else "")
            + " Usa verb+args JSON o catalog.",
            400, details={"kind": "command_verb_unsupported",
                          "verbs": sorted(COMMAND_VERBS),
                          "did_you_mean": close})

    def _command_payload(self, verb: str, args: dict[str, Any],
                         monitor: str | None) -> dict[str, Any] | None:
        a = dict(args or {})
        if verb == "apps":
            return {"action": "app_catalog", "query": str(a.get("query") or ""),
                    "refresh": bool(a.get("refresh"))}
        if verb == "launch":
            # Risoluzione catalogo in _resolve_launch: mai vecchia
            # allowlist launch_app (v63 Blocco note launchable ma
            # "App non consentita").
            return {"action": "open_app_path", "path": "", "uri": "",
                    "app_query": str(a.get("app") or a.get("query")
                                     or a.get("name") or ""),
                    "monitor": str(a.get("monitor") or monitor or "")}
        if verb == "open":
            if a.get("app") or a.get("query"):
                return self._command_payload("launch", a, monitor)
            path = str(a.get("path") or "")
            uri = str(a.get("uri") or "")
            if uri or (path and Path(path).suffix):
                return {"action": "open_app_path", "path": path, "uri": uri}
            if path:
                return {"action": "open_desktop_file", "path": path}
            raise AgentError("open richiede path/uri/app", 400,
                             details={"kind": "command_args_missing"})
        if verb == "list":
            return {"action": "list_dir", "path": str(a.get("path") or "")}
        if verb == "read":
            return {"action": "read_text", "path": str(a.get("path") or "")}
        if verb == "write":
            return {"action": "write_text", "path": str(a.get("path") or ""),
                    "text": str(a.get("text") or a.get("content")
                                or a.get("body") or ""),
                    "create_parent": bool(a.get("create_parent", True)),
                    "expected_sha256": str(a.get("expected_sha256") or ""),
                    "confirmation_token": str(a.get("confirmation_token") or "")}
        if verb == "replace":
            return {"action": "replace_text", "path": str(a.get("path") or ""),
                    "old_text": str(a.get("old_text") or ""),
                    "new_text": str(a.get("new_text") or ""),
                    "expected_sha256": str(a.get("expected_sha256") or ""),
                    "confirmation_token": str(a.get("confirmation_token") or "")}
        if verb == "run":
            return {"action": "run_project_command",
                    "command": str(a.get("command") or ""),
                    "path": str(a.get("path") or "")}
        if verb in {"script", "ps", "shell"}:
            lang = str(a.get("language") or a.get("lang") or "")
            if verb == "ps" and not lang:
                lang = "powershell"
            if verb == "shell" and not lang:
                lang = "cmd"
            return {"action": "run_script", "path": str(a.get("path") or ""),
                    "text": str(a.get("text") or a.get("content")
                                or a.get("code") or a.get("command")
                                or a.get("script") or ""),
                    "language": lang,
                    "args": list(a.get("args") or [])}
        if verb == "windows":
            return {"action": "list_windows", "force": bool(a.get("force", True))}
        if verb == "status":
            return {"action": "status"}
        return None

    def _resolve_window(self, args: dict[str, Any]) -> dict[str, Any]:
        handle = int(args.get("native_handle") or 0)
        windows = self.list_windows()
        if handle:
            match = [w for w in windows
                     if int(w.get("native_handle") or 0) == handle]
        else:
            title = str(args.get("title") or "").strip().lower()
            proc = str(args.get("process_name") or args.get("process") or "").strip().lower()
            def _exact_window(w):
                wtitle = str(w.get("title") or "").strip().lower()
                wproc = str(w.get("process_name") or "").strip().lower()
                if proc and proc not in {wproc, wproc.removesuffix(".exe")}:
                    return False
                if not title:
                    return bool(proc)
                # v73: substring focus opened the wrong app (e.g. a
                # chat tab title containing the query). Exact title,
                # or title starting with the query as a whole phrase.
                return (wtitle == title or wtitle.startswith(title + " ") or wtitle.startswith(title + " -") or wtitle.startswith(title + " |") or (" " in title and (wtitle.endswith(" " + title) or (" - " + title) in wtitle)))
            match = [w for w in windows if _exact_window(w)]
        if not match:
            raise AgentError("Finestra non trovata", 404,
                             details={"kind": "command_window_not_found",
                                      "hint": "windows per elencare, poi "
                                              "focus con native_handle",
                                      "windows": windows[:20]})
        if len(match) > 1 and not handle:
            fg = [w for w in match if w.get("foreground")]
            if len(fg) == 1:
                return {**fg[0], "candidates": match}
            raise AgentError("Finestra ambigua: usa native_handle", 409,
                             details={"kind": "command_window_ambiguous",
                                      "hint": "scegli native_handle dai "
                                              "candidati",
                                      "candidates": match[:20]})
        return match[0]

    def _resolve_launch(self, args: dict[str, Any]) -> dict[str, Any]:
        """Entry catalogo verificata per launch (nome/id/path/uri)."""
        catalog = self._unwrap(self._perform_guarded(
            "app_catalog", {"action": "app_catalog", "query": "",
                            "refresh": bool(args.get("refresh"))}))
        apps = list(catalog.get("apps") or [])
        resolved = AppsMixin.resolve_app_entry(
            apps,
            query=str(args.get("app") or args.get("query")
                      or args.get("name") or ""),
            app_id=str(args.get("app_id") or args.get("aumid") or ""),
            path=str(args.get("path") or ""),
            uri=str(args.get("uri") or ""),
            label=str(args.get("label") or ""))
        entry = resolved["entry"]
        target = resolved["target"]
        mapped = {"action": "open_app_path",
                  "path": target.get("path") or "",
                  "uri": target.get("uri") or "",
                  "app_query": str(entry.get("name") or ""),
                  "name": str(entry.get("name") or "")}
        return {**resolved, "mapped": mapped,
                "catalog_total": catalog.get("total", len(apps))}

    # -- dry-run / idempotenza / undo ---------------------------------
    def _dry_run_plan(self, verb: str, args: dict[str, Any],
                      monitor: str | None) -> dict[str, Any]:
        plan: dict[str, Any] = {"verb": verb, "executed": False,
                                "dry_run": True, "verified": True,
                                "side_effects": []}
        mapped = None
        if verb in {"focus", "move", "window"}:
            plan["mapped_action"] = verb
            try:
                plan["window"] = self._resolve_window(args)
            except AgentError as exc:
                plan["verified"] = False
                plan["problem"] = str(exc)
                plan["details"] = getattr(exc, "details", {})
            plan["side_effects"] = [f"{verb} finestra"]
            return plan
        try:
            mapped = self._command_payload(verb, args, monitor)
        except AgentError as exc:
            plan["verified"] = False
            plan["problem"] = str(exc)
            plan["details"] = getattr(exc, "details", {})
            return plan
        if mapped is None:
            plan["mapped_action"] = verb
            return plan
        plan["mapped_action"] = mapped["action"]
        safe = {k: (f"<{len(str(v))} chars sha256="
                    f"{hashlib.sha256(str(v).encode()).hexdigest()[:12]}>"
                    if k in {"text", "old_text", "new_text"} else v)
                for k, v in mapped.items() if k != "action"}
        plan["args"] = safe
        path = str(mapped.get("path") or "")
        if path:
            p = Path(path)
            plan["target"] = {"path": path, "exists": p.exists(),
                              "is_dir": p.is_dir(), "is_file": p.is_file()}
            if verb in {"write", "replace", "open"}:
                plan["target"]["protected_write"] = bool(
                    is_protected_write_path(p))
                if plan["target"]["protected_write"] and verb != "open":
                    plan["verified"] = False
                    plan["problem"] = "scrittura in cartella di sistema " \
                                      "protetta: verrebbe bloccata"
        if verb == "launch":
            try:
                resolved = self._resolve_launch(args)
                plan["mapped_action"] = "open_app_path"
                plan["args"] = {k: v for k, v in
                                resolved["mapped"].items()
                                if k != "action"}
                plan["app_candidates"] = resolved["candidates"]
                plan["app_resolved"] = AppsMixin.app_entry_summary(
                    resolved["entry"])
                plan["app_match_kind"] = resolved["match_kind"]
                plan["app_launch_target"] = resolved["target"]
            except AgentError as exc:
                plan["verified"] = False
                plan["problem"] = str(exc)
                plan["details"] = getattr(exc, "details", {})
                plan["app_candidates"] = plan["details"].get(
                    "candidates", [])
                plan["app_resolved"] = None
            except Exception as exc:
                plan["verified"] = False
                plan["app_candidates"] = []
                plan["problem"] = f"catalogo non verificabile: {exc}"
        mutating = {"launch", "open", "write", "replace", "run", "script"}
        if verb in mutating:
            plan["side_effects"] = [f"{verb} reale (non eseguito)"]
        return plan

    def _idem_store(self) -> dict[str, Any]:
        store = getattr(self, "_command_idem", None)
        if store is None:
            store = self._command_idem = {}
        return store

    def _idem_check(self, key: str, payload: dict[str, Any]):
        if not key:
            return None
        canonical = {k: v for k, v in payload.items()
                     if k not in {"idempotency_key", "command_id",
                                  "seq", "client_id", "sent_at_ms"}}
        digest = hashlib.sha256(json.dumps(
            canonical, sort_keys=True, ensure_ascii=False,
            default=str).encode()).hexdigest()
        store = self._idem_store()
        now = time.monotonic()
        for old in [k for k, v in store.items()
                    if now - v[2] > _IDEM_TTL_S]:
            store.pop(old, None)
        hit = store.get(key)
        if hit is None:
            return digest
        if hit[0] != digest:
            raise AgentError(
                "idempotency_key gia' usata con payload diverso", 409,
                details={"kind": "idempotency_conflict",
                         "hint": "usa una chiave nuova per un comando "
                                 "diverso"})
        replay = copy.deepcopy(hit[1])
        replay["replayed"] = True
        replay["summary"] = str(replay.get("summary") or "") + \
            " · replay idempotente (non rieseguito)"
        return replay

    def _idem_save(self, key: str, digest: Any, result: dict) -> None:
        if not key or not isinstance(digest, str):
            return
        if not result.get("ok"):
            return  # errori non cachati: retry legittimo
        store = self._idem_store()
        store[key] = (digest, copy.deepcopy(result), time.monotonic())
        while len(store) > _IDEM_CAP:
            store.pop(next(iter(store)), None)

    def _undo_capture(self, path: str) -> dict[str, Any] | None:
        p = Path(path)
        try:
            if p.is_file() and p.stat().st_size <= 1_000_000:
                previous = p.read_text(encoding="utf-8", errors="strict")
                return {"path": path, "existed": True,
                        "previous_text": previous}
            if not p.exists():
                return {"path": path, "existed": False,
                        "previous_text": None}
        except (OSError, UnicodeDecodeError):
            return None
        return None

    def _undo_register(self, capture: dict | None,
                       sha_after: str) -> str | None:
        if capture is None:
            return None
        store = getattr(self, "_command_undo", None)
        if store is None:
            store = self._command_undo = {}
        token = secrets.token_urlsafe(18)
        store[token] = {**capture, "sha_after": sha_after,
                        "created_at": time.time()}
        while len(store) > _UNDO_CAP:
            store.pop(next(iter(store)), None)
        return token

    def _undo(self, args: dict[str, Any]) -> dict[str, Any]:
        token = str(args.get("undo_token") or args.get("token") or "")
        store = getattr(self, "_command_undo", {}) or {}
        entry = store.get(token)
        if not entry:
            raise AgentError("undo_token sconosciuto o scaduto", 404,
                             details={"kind": "undo_token_unknown",
                                      "hint": "usa undo_token restituito "
                                              "da write/replace"})
        path = str(entry["path"])
        p = Path(path)
        current_sha = (hashlib.sha256(p.read_bytes()).hexdigest()
                       if p.is_file() else "")
        if entry.get("sha_after") and current_sha != entry["sha_after"]:
            raise AgentError(
                "File cambiato dopo la scrittura: undo rifiutato", 409,
                details={"kind": "undo_conflict", "path": path,
                         "hint": "rileggi il file prima di decidere"})
        if entry["existed"]:
            result = self._unwrap(self._perform_guarded("write_text", {
                "action": "write_text", "path": path,
                "text": entry["previous_text"] or "",
                "expected_sha256": current_sha}))
            verified = bool(result.get("written", True))
        else:
            resolver = getattr(self, "resolve_allowed_path", None)
            target = resolver(path, write=True) if resolver else p
            Path(target).unlink(missing_ok=True)
            result = {"path": path, "deleted_created_file": True}
            verified = not Path(target).exists()
        store.pop(token, None)
        return {**result, "undone": True, "verified": verified}

    # -- esecuzione ----------------------------------------------------
    def command(self, payload: dict[str, Any]) -> dict[str, Any]:
        started = time.monotonic()
        verb = ""
        try:
            return self._command_inner(payload, started)
        except AgentError as exc:
            verb = ALIASES.get(
                str(payload.get("verb") or "").strip().lower(),
                str(payload.get("verb") or "").strip().lower())
            details = dict(getattr(exc, "details", {}) or {})
            return {
                "ok": False, "verb": verb or "command",
                "mapped_action": verb or "command", "verified": False,
                "mouse_used": False, "keyboard_used": False,
                "cursor_moved": False, "hud_used": False,
                "input_mode": "command-api", "executed": False,
                "elapsed_ms": int((time.monotonic() - started) * 1000),
                "summary": f"command {verb or '?'} ERRORE: {exc} · "
                           "mouse=unchanged · HUD=no",
                "error": {"kind": details.pop(
                              "kind", getattr(exc, "kind", "agent_error")),
                          "message": str(exc),
                          "status": getattr(exc, "status", 400),
                          "details": details,
                          "hint": details.get("hint", "")},
                "result": {},
            }

    def _command_inner(self, payload: dict[str, Any],
                       started: float) -> dict[str, Any]:
        verb = ALIASES.get(str(payload.get("verb") or "").strip().lower(),
                           str(payload.get("verb") or "").strip().lower())
        args = dict(payload.get("args") or {})
        if payload.get("text") and not verb:
            verb, parsed = self._parse_command_text(str(payload["text"]))
            args = {**parsed, **args}
        elif payload.get("text") and verb and not args:
            _v, args = self._parse_command_text(
                f"{verb} {payload['text']}")
        if verb not in COMMAND_VERBS:
            close = difflib.get_close_matches(verb, COMMAND_VERBS, n=3)
            raise AgentError(
                f"Verbo command sconosciuto: {verb or '(vuoto)'}"
                + (f". Forse: {', '.join(close)}" if close else ""),
                400, details={"kind": "command_verb_unknown",
                              "verbs": sorted(COMMAND_VERBS),
                              "did_you_mean": close,
                              "hint": "catalog elenca verbi e template"})
        monitor = str(payload.get("monitor") or args.get("monitor") or "") or None
        dry_run = bool(payload.get("dry_run") or args.get("dry_run"))
        idem_key = str(payload.get("idempotency_key")
                       or args.get("idempotency_key") or "")
        if verb == "macro":
            return self.macro({
                "steps": args.get("steps") or payload.get("steps") or [],
                "stop_on_error": args.get("stop_on_error", True),
                "monitor": monitor, "dry_run": dry_run,
                "idempotency_key": idem_key})
        digest = self._idem_check(idem_key, payload) if not dry_run else None
        if isinstance(digest, dict):
            return digest
        # v77-A read-before-act per comando: snapshot semantico +
        # frame stabile + expected_*; stop dichiarato, zero effetti.
        # Dry-run e meta-verbi non leggono lo schermo.
        guard_report = None
        if not dry_run and verb not in {
                "catalog", "suggest", "read_snapshot", "mosaic",
                "monitor", "zoom", "zoom_click"}:
            guard_payload = {**payload, "args": args,
                             "monitor": monitor}
            guard_report = self._read_before_act_guard(
                "command", guard_payload)
        if verb == "read_snapshot":
            snapshot = self.read_snapshot(
                {**args, "monitor": monitor})
            result = self._command_wrap(verb, {
                "snapshot": snapshot,
                "verified": bool(snapshot["verified"]),
                "readable": bool(snapshot["readable"])}, started)
        elif verb in {"mosaic", "monitor"}:
            wanted = ("all" if verb == "mosaic" else str(
                args.get("monitor") or monitor or ""))
            if wanted:
                out = self.switch_monitor(wanted)
            else:
                out = self.list_monitors_action()
            result = self._command_wrap(
                verb, {**out, "verified": True}, started)
        elif verb == "catalog":
            result = self._command_wrap(verb, self.command_catalog(),
                                        started)
        elif verb == "suggest":
            result = self._command_wrap(
                verb, self._suggest(str(args.get("query") or "")), started)
        elif dry_run:
            plan = self._dry_run_plan(verb, args, monitor)
            result = self._command_wrap(verb, plan, started,
                                        mapped_action=str(
                                            plan.get("mapped_action")
                                            or verb))
            result["dry_run"] = True
            result["executed"] = False
            result["summary"] = (
                f"command {verb} DRY-RUN piano verificato="
                f"{plan.get('verified')} · niente eseguito · "
                "mouse=unchanged · HUD=no")
        elif verb == "wait":
            ms = max(0, min(5000, int(args.get("ms") or 0)))
            time.sleep(ms / 1000.0)
            result = self._command_wrap(
                verb, {"wait_ms": ms, "verified": True}, started)
        elif verb == "undo":
            result = self._command_wrap(verb, self._undo(args), started)
        elif verb in {"wait_for", "snap", "paste", "screenshot",
                      "launch_type", "search", "zoom", "zoom_click"}:
            result = self._command_wrap(
                verb, self._convenience(verb, args, monitor), started)
        elif verb in {"focus", "move", "window"}:
            window = self._resolve_window(args)
            handle = int(window["native_handle"])
            if verb == "focus":
                # v73: focus must land visible on the selected
                # monitor; clamp/move first if mostly outside it.
                moved = None
                target_monitor = self._concrete_monitor_value(
                    args.get("monitor") or monitor)
                try:
                    bounds = self.monitor_bounds(target_monitor)
                    clamped = clamp_window_rect_to_monitor(window, bounds)
                    if clamped["visible_fraction_before"] < 0.99:
                        moved = self.move_window_to_monitor(
                            handle, target_monitor,
                            expected_title=str(window.get("title") or ""),
                            expected_process=str(
                                window.get("process_name") or ""))
                except Exception as exc:
                    moved = {"moved": False, "warning": str(exc)}
                activation = self._activate_window_hwnd(handle)
                if not activation.get("verified"):
                    activation = self._activate_window_hwnd(handle)
                fg = self._foreground_window()
                fg_ok = bool(fg and int(fg.get("native_handle") or 0)
                             == handle)
                out = {"window": window, "activation": activation,
                       "moved": moved, "foreground_window": fg,
                       "foreground_verified": fg_ok,
                       "verified": bool(activation.get("verified")
                                        and fg_ok)}
            elif verb == "move":
                out = self.move_window_to_monitor(
                    handle, self._concrete_monitor_value(
                        args.get("monitor") or monitor),
                    expected_title=str(window.get("title") or ""),
                    expected_process=str(window.get("process_name") or ""))
                out = {**out, "window": window}
            else:
                out = self.window_action(
                    handle, str(args.get("window_action")
                                or args.get("action_name") or "restore"))
                out = {**out, "window": window}
            result = self._command_wrap(verb, out, started)
        else:
            result = self._command_mapped(verb, args, monitor, started)
        if guard_report is not None and isinstance(result, dict):
            result["read_before_act"] = guard_report
            inner = result.get("result")
            if isinstance(inner, dict):
                inner["read_before_act"] = guard_report
        self._idem_save(idem_key, digest, result)
        return result

    def _command_mapped(self, verb, args, monitor, started):
        launch_resolved = None
        if verb == "launch" or (verb == "open" and
                                (args.get("app") or args.get("query")
                                 or args.get("app_id"))):
            launch_resolved = self._resolve_launch(args)
            mapped = dict(launch_resolved["mapped"])
            verb = "launch"
        else:
            mapped = self._command_payload(verb, args, monitor)
        if mapped is None:
            raise AgentError(f"Verbo non mappato: {verb}", 400)
        if monitor and "monitor" not in mapped:
            mapped["monitor"] = monitor
        before_windows: list[dict[str, Any]] = []
        before_handles: set[int] = set()
        if verb in {"launch", "open"}:
            try:
                before_windows = [dict(w) for w in self.list_windows()
                                  if isinstance(w, dict)]
                before_handles = {int(w.get("native_handle") or 0)
                                  for w in before_windows}
            except Exception:
                before_windows = []
                before_handles = set()
        undo_capture = (self._undo_capture(str(args.get("path") or ""))
                        if verb in {"write", "replace"} else None)
        # _perform_guarded applica gate/delete/contratto senza
        # riprendere action_lock (deadlock command->perform).
        result = self._unwrap(
            self._perform_guarded(mapped["action"], mapped))
        if launch_resolved is not None:
            entry = launch_resolved["entry"]
            result = {**result,
                      "launched": entry.get("name"),
                      "app_resolved": AppsMixin.app_entry_summary(entry),
                      "app_candidates": launch_resolved["candidates"],
                      "app_match_kind": launch_resolved["match_kind"],
                      "app_launch_target": launch_resolved["target"],
                      "resolved_from": "app_catalog"}
        if verb in {"write", "replace"}:
            written = bool(result.get("written", True)) and not \
                result.get("requires_confirmation")
            if not written:
                result = {**result, "verified": False,
                          "verification": {"written": False,
                                           "matches_expected": False}}
                return self._command_wrap(
                    verb, result, started, mapped_action=mapped["action"])
            if args.get("verify_readback", True):
                rb = self._unwrap(self._perform_guarded("read_text", {
                    "action": "read_text",
                    "path": str(args.get("path") or "")}))
                text = str(rb.get("text") or rb.get("content") or "")
                if verb == "write":
                    matches = text == str(args.get("text") or "")
                else:
                    matches = str(args.get("new_text") or "") in text \
                        and str(args.get("old_text") or "") not in text
                result = {**result, "verification": {
                    "readback_sha256": hashlib.sha256(
                        text.encode()).hexdigest(),
                    "readback_chars": len(text),
                    "matches_expected": matches},
                    "verified": bool(matches)}
            token = self._undo_register(
                undo_capture, str(result.get("sha256") or ""))
            if token:
                result = {**result, "undo_token": token,
                          "undo_hint": f"undo {token}"}
        if verb in {"run", "script"}:
            rc = result.get("returncode")
            if isinstance(rc, int):
                result = {**result, "verified": rc == 0,
                          "verification": {"returncode": rc}}
        if verb in {"launch", "open"} and args.get("verify_window", True):
            verify_args = dict(args)
            verify_args["_launch_result"] = dict(result)
            verify_args["_before_windows"] = before_windows
            if launch_resolved is not None:
                verify_args["_app_entry"] = launch_resolved["entry"]
            verification = self._verify_launch(
                verify_args, mapped, before_handles)
            matched = verification.get("matched_window") or {}
            target_monitor = str(args.get("monitor") or monitor or "")
            if launch_resolved is not None and target_monitor and matched:
                try:
                    verification["moved"] = self.move_window_to_monitor(
                        int(matched["native_handle"]), target_monitor,
                        expected_title=str(matched.get("title") or ""),
                        expected_process=str(
                            matched.get("process_name") or ""))
                except Exception as exc:
                    verification["moved"] = None
                    verification["move_warning"] = str(exc)
            result = {**result, "verification": verification}
            result["verified"] = bool(
                verification.get("window_matched"))
        return self._command_wrap(verb, result, started,
                                  mapped_action=mapped["action"])

    @staticmethod
    def _launch_norm(value: Any) -> str:
        text = unicodedata.normalize("NFKD", str(value or ""))
        text = "".join(c for c in text if not unicodedata.combining(c))
        return re.sub(r"\s+", " ", text).strip().casefold()

    @classmethod
    def _launch_words(cls, value: Any) -> list[str]:
        return [w for w in re.split(
            r"[^0-9a-z]+", cls._launch_norm(value)) if w]

    @classmethod
    def _launch_expected(cls, args, mapped):
        """Expected process/title identity for a launched app.

        The catalogue display name is not the process name (OBS Studio
        runs as obs64.exe and titles itself "OBS 32.2.2 - ..."), so
        identity comes from the resolved entry, the mapped path and
        the actual launch result (target_path/working directory),
        with title phrases/tokens as a scored fallback.
        """
        entry = args.get("_app_entry") or {}
        launch_result = args.get("_launch_result") or {}
        query = str(args.get("app") or args.get("query")
                    or mapped.get("app") or mapped.get("name") or "")
        aliases = [str(a) for a in (entry.get("aliases") or [])
                   if isinstance(entry.get("aliases"), (list, tuple))]
        phrases = []
        for value in (query, entry.get("name"), entry.get("label"),
                      entry.get("display_name"), *aliases):
            phrase = cls._launch_norm(value)
            if phrase and phrase not in phrases:
                phrases.append(phrase)
        generic = {"exe", "app", "apps", "windows", "microsoft",
                   "system32", "program", "files", "the", "di", "del",
                   "studio", "visual", "code", "desktop", "client",
                   "launcher", "update", "updater", "setup", "install"}
        name_tokens: list[str] = []
        for phrase in phrases:
            for token in cls._launch_words(phrase):
                if len(token) >= 3 and token not in name_tokens:
                    name_tokens.append(token)
        distinctive = [t for t in name_tokens if t not in generic]

        process_stems: list[str] = []

        def add_stem(value: Any, *, executable_only: bool = True):
            raw = str(value or "").strip().strip('"')
            if not raw:
                return
            base = raw.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
            stem, dot, suffix = base.rpartition(".")
            if dot and suffix:
                if executable_only and suffix.casefold() not in {
                        "exe", "com", "bat", "cmd"}:
                    return
                base = stem
            stem = cls._launch_norm(base).replace(" ", "")
            if stem and stem not in process_stems:
                process_stems.append(stem)

        for value in (
                launch_result.get("target_path"),
                entry.get("target_path"),
                mapped.get("path"), args.get("path"),
                entry.get("path"), entry.get("path_absolute"),
                launch_result.get("path"),
                launch_result.get("opened_app")):
            add_stem(value)
        # Squirrel-style shortcuts: Update.exe --processStart App.exe.
        for arguments in (entry.get("target_arguments"),
                          launch_result.get("target_arguments")):
            match = re.search(
                r"--processStart(?:=|\s+)\"?([^\s\"]+\.exe)",
                str(arguments or ""), re.IGNORECASE)
            if match:
                add_stem(match.group(1))
        # Known display-name -> process identities, plus generic
        # variants (obs -> obs64/obs32, concatenated name).
        known = {
            "obs studio": ("obs64", "obs32", "obs"),
            "obs": ("obs64", "obs32", "obs"),
            "visual studio code": ("code",),
            "blocco note": ("notepad",), "notepad": ("notepad",),
            "impostazioni": ("systemsettings",),
            "settings": ("systemsettings",),
            "calcolatrice": ("calculatorapp", "calculator"),
            "calculator": ("calculatorapp", "calculator"),
            "esplora file": ("explorer",),
            "file explorer": ("explorer",), "explorer": ("explorer",),
            "terminale": ("windowsterminal", "wt"),
            "windows terminal": ("windowsterminal", "wt"),
        }
        for phrase in phrases:
            for stem in known.get(phrase, ()):
                add_stem(stem, executable_only=False)
        for token in distinctive:
            if len(token) <= 5:
                add_stem(token + "64", executable_only=False)
                add_stem(token + "32", executable_only=False)
        if len(name_tokens) > 1:
            add_stem("".join(name_tokens), executable_only=False)
        # A document/folder open: its stem is the expected title.
        open_path = str(mapped.get("path") or args.get("path") or "")
        if open_path and not phrases:
            stem = open_path.replace("\\", "/").rstrip("/") \
                .rsplit("/", 1)[-1]
            stem = stem.rpartition(".")[0] or stem
            if stem:
                phrases.append(cls._launch_norm(stem))
                for token in cls._launch_words(stem):
                    if len(token) >= 3 and token not in name_tokens:
                        name_tokens.append(token)
                        if token not in generic:
                            distinctive.append(token)
        return {
            "phrases": phrases,
            "name_tokens": name_tokens,
            "distinctive_tokens": distinctive,
            "process_stems": process_stems,
        }

    @classmethod
    def _launch_window_score(cls, window, expected):
        """Score one window; 0 = not this app. Reasons are explicit."""
        if not isinstance(window, dict):
            return 0, []
        title = cls._launch_norm(window.get("title"))
        if not title or window.get("is_control_window") \
                or window.get("is_control_browser") \
                or "muse//control" in title:
            return 0, []
        class_name = cls._launch_norm(window.get("class_name"))
        if class_name in {"shell_traywnd", "shell_secondarytraywnd",
                          "progman", "workerw"}:
            return 0, []
        process = cls._launch_norm(window.get("process_name"))
        process_stem = process.replace("\\", "/").rsplit("/", 1)[-1]
        process_stem = process_stem.rpartition(".")[0] or process_stem
        process_stem = process_stem.replace(" ", "")
        title_words = set(cls._launch_words(title))
        score = 0
        reasons: list[str] = []
        stems = expected.get("process_stems") or []
        if process_stem and process_stem in stems:
            score = max(score, 100)
            reasons.append("process_exact")
        elif process_stem and any(
                re.fullmatch(re.escape(stem) + r"\d+", process_stem)
                or re.fullmatch(re.escape(process_stem) + r"\d+", stem)
                for stem in stems if len(stem) >= 3):
            score = max(score, 85)
            reasons.append("process_variant")
        for phrase in expected.get("phrases") or []:
            if phrase and phrase in title:
                score = max(score, 75)
                reasons.append("title_phrase")
                break
        name_tokens = expected.get("name_tokens") or []
        if name_tokens and all(t in title_words for t in name_tokens):
            score = max(score, 65)
            reasons.append("title_all_name_tokens")
        distinctive = expected.get("distinctive_tokens") or []
        if any(t in title_words for t in distinctive):
            score = max(score, 45)
            reasons.append("title_distinctive_token")
        if process_stem and any(
                t == process_stem or process_stem.startswith(t)
                for t in distinctive if len(t) >= 3):
            score = max(score, 55)
            reasons.append("process_distinctive_token")
        return (score, reasons) if score >= 45 else (0, [])

    def _verify_launch(self, args, mapped, before_handles,
                       expected_override=None):
        expected = expected_override or self._launch_expected(args, mapped)
        explicit_timeout = "verify_timeout_ms" in args
        try:
            timeout_ms = int(args.get(
                "verify_timeout_ms",
                LAUNCH_VERIFY_DEFAULT_TIMEOUT_MS))
        except (TypeError, ValueError):
            timeout_ms = LAUNCH_VERIFY_DEFAULT_TIMEOUT_MS
            explicit_timeout = False
        timeout_ms = max(0, min(LAUNCH_VERIFY_MAX_TIMEOUT_MS,
                                timeout_ms))
        before_windows = [w for w in (args.get("_before_windows") or [])
                          if isinstance(w, dict)]
        before_foreground = {
            int(w.get("native_handle") or 0) for w in before_windows
            if w.get("foreground")}
        started = time.monotonic()
        deadline = started + timeout_ms / 1000.0
        grace_ms = min(LAUNCH_EXISTING_GRACE_MS, timeout_ms)
        matched = None
        match_score = 0
        match_reasons: list[str] = []
        matched_existing = False
        windows: list[dict[str, Any]] = []
        polls = 0
        list_errors = 0
        last_list_error = ""
        existing_since = None
        while True:
            polls += 1
            try:
                windows = [dict(w) for w in self.list_windows()
                           if isinstance(w, dict)]
            except Exception as exc:  # keep waiting: slow shell scan
                windows = []
                list_errors += 1
                last_list_error = str(exc)
            candidates = []
            for window in windows:
                score, reasons = self._launch_window_score(
                    window, expected)
                if not score:
                    continue
                handle = int(window.get("native_handle") or 0)
                existing = handle in before_handles
                rank = score + (0 if existing else 15) \
                    + (5 if window.get("foreground") else 0)
                candidates.append((rank, score, existing, reasons,
                                   window))
            candidates.sort(key=lambda item: item[0], reverse=True)
            now = time.monotonic()
            if candidates:
                _rank, score, existing, reasons, window = candidates[0]
                handle = int(window.get("native_handle") or 0)
                if not existing:
                    matched, match_score = window, score
                    match_reasons, matched_existing = reasons, False
                    break
                # Already open counts as verified, but give a new
                # instance a short grace period to appear first. If
                # the launch focused the existing window, that focus
                # change is itself the observed effect.
                if existing_since is None:
                    existing_since = now
                focused_by_launch = bool(
                    window.get("foreground")
                    and handle not in before_foreground)
                if focused_by_launch or timeout_ms == 0 or \
                        (now - existing_since) * 1000 >= grace_ms or \
                        now >= deadline:
                    matched, match_score = window, score
                    match_reasons, matched_existing = reasons, True
                    break
            if now >= deadline:
                break
            time.sleep(min(0.25, max(0.0, deadline - now)))
        waited_ms = int((time.monotonic() - started) * 1000)
        new_windows = [w for w in windows
                       if int(w.get("native_handle") or 0)
                       not in before_handles]
        if matched is not None:
            launch_state = ("existing_window" if matched_existing
                            else "new_window")
            warning = ""
        else:
            launch_state = "no_window_observed_slow_or_tray"
            warning = (
                f"No matching window observed within {timeout_ms} ms; "
                "the app may still be starting (slow), be tray-only, "
                "or already be open elsewhere. Launch was executed "
                "but the window is not verified.")
        return {
            "window_matched": matched is not None,
            "matched_window": matched,
            "matched_existing": bool(matched) and matched_existing,
            "launch_state": launch_state,
            "slow_or_tray_possible": matched is None,
            "match_score": match_score,
            "match_reasons": match_reasons,
            "expected_process_stems": expected.get("process_stems"),
            "expected_title_phrases": expected.get("phrases"),
            "expected_title_tokens": expected.get("name_tokens"),
            "verify_timeout_ms": timeout_ms,
            "verify_timeout_explicit": explicit_timeout,
            "waited_ms": waited_ms,
            "polls": polls,
            "list_windows_errors": list_errors,
            "list_windows_last_error": last_list_error,
            "new_windows": new_windows[:5],
            "windows_total": len(windows),
            "foreground": next((w for w in windows
                                if w.get("foreground")), None),
            "warning": warning,
        }

    def _macro_recheck_launch(self, item, step):
        """One extra window recheck before a macro stops on launch.

        Only for the default (non-explicit) verify timeout: an
        explicit verify_timeout_ms=0 means the caller asked for no
        wait, and that choice is honoured.
        """
        if not isinstance(item, dict) or item.get("ok"):
            return item
        if item.get("verb") not in {"launch", "open"}:
            return item
        result = item.get("result") or {}
        verification = result.get("verification") or {}
        if verification.get("window_matched") or \
                verification.get("verify_timeout_explicit"):
            return item
        args = dict((step or {}).get("args") or {})
        if args.get("verify_window") is False:
            return item
        expected = {
            "phrases": verification.get("expected_title_phrases") or [],
            "name_tokens": verification.get("expected_title_tokens")
                           or [],
            "distinctive_tokens": [
                t for t in (verification.get("expected_title_tokens")
                            or [])
                if t not in {"studio", "visual", "code", "windows",
                             "microsoft", "app", "desktop"}],
            "process_stems":
                verification.get("expected_process_stems") or [],
        }
        # Handles seen at the end of the first wait are the baseline:
        # anything matching now is the slow window finally appearing.
        baseline = {int(w.get("native_handle") or 0)
                    for w in (verification.get("new_windows") or [])}
        foreground = verification.get("foreground") or {}
        if foreground.get("native_handle"):
            baseline.add(int(foreground["native_handle"]))
        recheck = self._verify_launch(
            {"verify_timeout_ms": LAUNCH_MACRO_RECHECK_TIMEOUT_MS,
             "_before_windows": [foreground] if foreground else []},
            {}, baseline, expected_override=expected)
        if not recheck.get("window_matched"):
            verification["macro_rechecked"] = True
            verification["macro_recheck_waited_ms"] = \
                recheck.get("waited_ms")
            return item
        merged = {**verification, **recheck,
                  "macro_rechecked": True,
                  "macro_recheck_waited_ms": recheck.get("waited_ms"),
                  "verify_timeout_ms":
                      verification.get("verify_timeout_ms"),
                  "verify_timeout_explicit": False,
                  "waited_ms": int(verification.get("waited_ms") or 0)
                               + int(recheck.get("waited_ms") or 0)}
        result = {**result, "verification": merged, "verified": True}
        item = {**item, "ok": True, "verified": True,
                "result": result,
                "summary": f"command {item.get('verb')} ok "
                           "(window appeared on macro recheck) · "
                           "mouse=unchanged · HUD=no"}
        return item

    def _command_wrap(self, verb, result, started, mapped_action=""):
        verified = result.get("verified") if isinstance(result, dict) else None
        if verified is None:
            verified = bool(result.get("success", True)) \
                if isinstance(result, dict) else True
        ok = bool(verified) and not (
            isinstance(result, dict)
            and (result.get("success") is False
                 or result.get("requires_confirmation")))
        return {
            "ok": ok, "verb": verb,
            "mapped_action": mapped_action or verb,
            "verified": bool(verified), "mouse_used": False,
            "keyboard_used": False, "cursor_moved": False,
            "hud_used": False, "input_mode": "command-api",
            "executed": True, "dry_run": False, "replayed": False,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "summary": f"command {verb} {'ok' if ok else 'NON verificato'}"
                       " · mouse=unchanged · HUD=no",
            "result": result,
        }



    def _foreground_window(self):
        try:
            probe = self._foreground_probe_identity()
        except Exception:
            probe = {}
        if probe and probe.get("native_handle"):
            return probe
        try:
            return next((w for w in self.list_windows()
                         if w.get("foreground")), None)
        except Exception:
            return None

    def _bring_foreground_verified(self, window, monitor):
        """Snap to monitor + activate with retry + foreground proof.

        v75 Island: screenshot showed VS Code/chat because the app
        window was never brought foreground. Verified only when
        GetForegroundWindow/list_windows says this exact handle.
        """
        handle = int(window["native_handle"])
        moved, warning = None, ""
        try:
            moved = self.move_window_to_monitor(
                handle, self._concrete_monitor_value(monitor),
                expected_title=str(window.get("title") or ""),
                expected_process=str(window.get("process_name") or ""))
        except Exception as exc:
            warning = str(exc)
        activation = {}
        fg = None
        for _attempt in range(3):
            activation = self._activate_window_hwnd(handle)
            fg = self._foreground_window()
            if fg and int(fg.get("native_handle") or 0) == handle:
                break
            time.sleep(0.12)
        fg_ok = bool(fg and int(fg.get("native_handle") or 0) == handle)
        return {"window": window, "moved": moved, "move_warning": warning,
                "activation": activation, "foreground_window": fg,
                "foreground_verified": fg_ok, "verified": fg_ok}

    def _convenience(self, verb, args, monitor):
        """AI-convenience: semantic composites, zero clicks."""
        if verb == "search":
            # v75: Start/Search typing silently never arrived.
            # Resolve the installed-app catalog instead; optionally
            # launch the best match. Zero keyboard, zero Start.
            query = str(args.get("query") or args.get("app")
                        or args.get("text") or "").strip()
            if not query:
                raise AgentError("search richiede query", 400,
                                 details={"kind": "command_args_missing"})
            catalog = self._unwrap(self._perform_guarded(
                "app_catalog", {"action": "app_catalog",
                                "query": query}))
            apps = list(catalog.get("apps") or [])
            out = {"query": query, "apps": apps[:12],
                   "total": catalog.get("total", len(apps)),
                   "best": apps[0] if apps else None,
                   "start_typed": False, "keyboard_used": False,
                   "verified": bool(apps), "clicks_after": 0,
                   "hint": "launch <name> opens the match; never "
                           "type into Start/Search"}
            if args.get("launch") and apps:
                launched = self.command({
                    "verb": "launch",
                    "args": {"app": query,
                             "monitor": args.get("monitor")
                             or monitor or "all"}})
                out["launch_result"] = launched
                out["verified"] = bool(launched.get("ok"))
            return out
        if verb in {"zoom", "zoom_click"}:
            return self.zoom_lens({**args, "verb": verb,
                                   "monitor": args.get("monitor") or monitor})
        if verb == "screenshot":
            target_monitor = str(args.get("monitor") or monitor
                                 or getattr(getattr(
                                     self, "config", None),
                                     "monitor", "all"))
            bring = bool(args.get("bring_to_front")
                         or args.get("focus") or args.get("title")
                         or args.get("process")
                         or args.get("native_handle"))
            foreground = None
            if bring:
                window = self._resolve_window(args)
                foreground = self._bring_foreground_verified(
                    window, target_monitor)
            info = self.capture_screenshot(target_monitor)
            verified = True if foreground is None else bool(
                foreground.get("foreground_verified"))
            return {**info, "force_fresh": True, "verified": verified,
                    "foreground": foreground,
                    "foreground_verified": (
                        None if foreground is None else verified),
                    "window_visible_claim": verified if bring else None,
                    "clicks_after": 0}
        if verb == "wait_for":
            want_t = str(args.get("title") or "").lower()
            want_p = str(args.get("process") or "").lower()
            timeout = max(0.1, min(30.0, float(
                args.get("timeout_s") or 10)))
            deadline = time.monotonic() + timeout
            while True:
                for w in self.list_windows():
                    if want_t and want_t not in str(
                            w.get("title") or "").lower():
                        continue
                    if want_p and want_p not in str(
                            w.get("process_name") or "").lower():
                        continue
                    return {"window": w, "verified": True,
                            "clicks_after": 0}
                if time.monotonic() >= deadline:
                    return {"verified": False,
                            "error": "wait_for timeout",
                            "clicks_after": 0}
                time.sleep(0.25)
        if verb == "snap":
            window = self._resolve_window(args)
            target = self._concrete_monitor_value(
                args.get("monitor") or monitor)
            out = self._bring_foreground_verified(window, target)
            return {**out, "monitor": target, "clicks_after": 0}
        if verb == "paste":
            text = str(args.get("text") or args.get("content") or "")
            source = "text" if text else "clipboard"
            if not text:
                clip = self.clipboard("get")
                text = str(clip.get("clipboard") or clip.get("text") or "")
            submit = bool(args.get("submit") or args.get("enter"))
            if len(text) > 20000:
                raise AgentError("paste oltre 20000 caratteri", 413)
            if not text and not submit:
                raise AgentError(
                    "paste: no text and clipboard is empty; nothing pasted",
                    400, details={"kind": "paste_empty",
                                  "pasted_chars": 0, "submitted": False})
            chunks = [text[i:i+256] for i in range(0, len(text), 256)]
            for chunk in chunks:
                self.direct_type(chunk)
            submitted = False
            if submit:
                # v73: submit/enter was ignored, especially empty paste.
                self.direct_key("Enter")
                submitted = True
            return {"pasted_chars": len(text), "chunks": len(chunks),
                    "source": source if text else "none",
                    "submitted": submitted, "enter_sent": submitted,
                    "verified": True, "clicks_after": 0}
        # launch_type composite: one call instead of launch click +
        # focus click + type + verify screenshot clicks.
        app = str(args.get("app") or args.get("query") or "")
        steps = [{"verb": "launch", "args": {"query": app}}]
        if args.get("title") or args.get("process"):
            steps.append({"verb": "wait_for", "args": {
                "title": args.get("title") or "",
                "process": args.get("process") or "",
                "timeout_s": args.get("timeout_s") or 15}})
            steps.append({"verb": "snap", "args": {
                "title": args.get("title") or "",
                "process": args.get("process") or "",
                "monitor": self._concrete_monitor_value(
                    args.get("monitor") or monitor)}})
        if args.get("text"):
            steps.append({"verb": "paste",
                          "args": {"text": args["text"],
                                   "submit": bool(args.get("submit")
                                                  or args.get("enter"))}})
        if args.get("verify_screenshot", True):
            steps.append({"verb": "screenshot", "args": {
                "monitor": args.get("monitor") or monitor or "all",
                "title": args.get("title") or "",
                "process": args.get("process") or "",
                "bring_to_front": bool(args.get("title")
                                       or args.get("process"))}})
        out = self.macro({"steps": steps, "monitor": monitor})
        return {**out, "composite": "launch+wait+snap+paste+verify",
                "clicks_before_estimate": 8, "clicks_after": 0,
                "calls_before_estimate": len(steps), "calls_after": 1}

    def macro(self, payload: dict[str, Any]) -> dict[str, Any]:
        started = time.monotonic()
        steps = payload.get("steps") or []
        if not isinstance(steps, list) or not steps or len(steps) > 50:
            raise AgentError("macro richiede 1-50 passi", 400,
                             details={"kind": "macro_steps_invalid"})
        stop = bool(payload.get("stop_on_error", True))
        dry_run = bool(payload.get("dry_run"))
        idem_key = str(payload.get("idempotency_key") or "")
        digest = self._idem_check(idem_key, payload) if not dry_run else None
        if isinstance(digest, dict):
            return digest
        # v77-A: guard a livello macro (una lettura prima del
        # primo passo); i passi possono dichiarare il proprio.
        macro_guard = None
        if not dry_run:
            macro_guard = self._read_before_act_guard("macro", payload)
        results = []
        for index, step in enumerate(steps):
            if not isinstance(step, dict):
                raise AgentError(f"macro passo {index} non oggetto", 400)
            try:
                if step.get("action") and step["action"] not in {
                        "command", "macro"}:
                    if dry_run:
                        item = {"index": index, "ok": True, "dry_run": True,
                                "executed": False,
                                "action": step["action"],
                                "result": {"verified": True,
                                           "executed": False}}
                    else:
                        result = self._unwrap(self._perform_guarded(
                            str(step["action"]), dict(step)))
                        item = {"index": index, "action": step["action"],
                                "ok": True, "result": result}
                else:
                    if step.get("action") == "macro" or \
                            step.get("verb") == "macro":
                        raise AgentError("macro annidata non consentita",
                                         400)
                    step_payload = {
                        **step,
                        "monitor": step.get("monitor")
                        or payload.get("monitor"),
                        "dry_run": dry_run or bool(step.get("dry_run"))}
                    if idem_key and not step_payload.get(
                            "idempotency_key"):
                        step_payload["idempotency_key"] = \
                            f"{idem_key}:{index}"
                    item = {"index": index,
                            **self.command(step_payload)}
            except Exception as exc:
                details = dict(getattr(exc, "details", {}) or {})
                item = {"index": index, "ok": False,
                        "verb": step.get("verb"),
                        "action": step.get("action"),
                        "error": {"kind": details.pop(
                                      "kind", type(exc).__name__),
                                  "message": str(exc),
                                  "details": details,
                                  "hint": details.get("hint", "")}}
            if not item.get("ok") and stop and not dry_run:
                # Slow app: the window may appear just after the
                # launch wait. Recheck once before stopping the macro.
                item = self._macro_recheck_launch(item, step)
            results.append(item)
            if not item.get("ok") and stop:
                break
        complete = len(results) == len(steps) and \
            all(r.get("ok") for r in results)
        out = {
            "ok": complete, "verb": "macro", "verified": complete,
            "complete": complete, "steps": len(steps),
            "shown": len(results), "total": len(steps),
            "omitted": len(steps) - len(results),
            "omitted_reason": "stop_on_error"
            if len(results) < len(steps) else "",
            "mouse_used": False, "keyboard_used": False,
            "cursor_moved": False, "hud_used": False,
            "input_mode": "command-api", "executed": not dry_run,
            "dry_run": dry_run, "replayed": False,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "summary": f"macro {len(results)}/{len(steps)}"
                       f"{' DRY-RUN' if dry_run else ''}"
                       " · mouse=unchanged · HUD=no",
            "results": results,
            "clicks_before_estimate": len(steps) * 2,
            "clicks_after": 0, "calls_after": 1,
            "read_before_act": macro_guard,
        }
        self._idem_save(idem_key, digest, out)
        return out
