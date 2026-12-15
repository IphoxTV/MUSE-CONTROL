"""Contratti condivisi pagina <-> server <-> worker UIA.

Causa sistemica regressioni (audit v39): payload/result erano dict
liberi in tre linguaggi (JS, Python, PowerShell worker). Ogni campo
rinominato/omesso/tipo sbagliato diventava un FAIL solo sul PC reale,
perche' i mock accettavano tutto. Qui lo schema e' uno solo:

- ``ACTION_CONTRACTS``: per ogni azione supportata, campi richiesti
  con tipo, campi opzionali, chiavi risultato garantite e se
  ``verified`` e' obbligatorio (azione senza verifica = bug, non
  successo dichiarato).
- ``validate_payload`` fail-fast PRIMA di lock/gate/effetti: azione
  sconosciuta, campo mancante, tipo sbagliato (bool non e' int)
  sollevano ``ContractError`` con kind=contract_violation.
- ``validate_result`` invarianti stato: envelope dict, verified bool
  se richiesto/presente, complete/truncated coerenti, conteggi
  total>=shown>=0, omitted coerente o dichiarato.
- La pagina dichiara la stessa ``CONTRACT_VERSION`` e valida le
  azioni in uscita; status/capabilities la espongono: mismatch =
  banner, mai comportamento a sorpresa.
"""
from __future__ import annotations

from typing import Any

CONTRACT_VERSION = "v81.1"

# Campi globali ammessi su ogni payload (trasporto/pagina).
GLOBAL_FIELDS = {
    "action", "client_id", "tab_id", "seq", "command_id", "monitor",
    "physical_armed", "physical_client_id", "sent_at_ms", "type_source",
    "text_length", "text_sha256",
    # v77-A read-before-act (guard opt-in sulle azioni GUI/comando).
    "read_before_act", "expected_text", "expected_window",
    "require_stable_frame", "stable_timeout_ms",
    "snapshot_budget_ms", "monitor_alias_from",
}

#: v77-A alias vista mosaico: canonicalizzati a "all" qui, una volta.
MONITOR_ALIASES = {"mosaic": "all", "mosaico": "all", "tutti": "all",
                   "both": "all", "virtual": "all",
                   "virtual-desktop": "all", "desktop": "all",
                   "principale": "primary"}

# Tipi: str, int, number, bool, list, dict, any.
# (required, optional, result_keys, verified_required)
_IDENTITY = {
    "name": "str", "role": "str", "automation_id": "str",
    "element_id": "str", "native_handle": "int", "source": "str",
    "bounds": "dict", "query": "str", "editable_only": "bool",
    "force": "bool", "patterns": "list", "patterns_known": "bool",
    "editable_unknown": "bool", "owner_monitor": "int",
    "targeted_window": "bool",
}
ACTION_CONTRACTS: dict[str, dict[str, Any]] = {}


def _c(action, required=None, optional=None, result=(),
       verified=False):
    ACTION_CONTRACTS[action] = {
        "required": dict(required or {}),
        "optional": dict(optional or {}),
        "result_keys": tuple(result),
        "verified_required": bool(verified),
    }


_DIRECT_RESULT = ("verified", "method", "mouse_used", "keyboard_used",
                  "cursor_moved", "hud_used", "input_mode", "target")
_c("direct_click", {"x": "int", "y": "int"},
   {"button": "str", "double": "bool"}, result=_DIRECT_RESULT,
   verified=True)
_c("direct_drag", {"x": "int", "y": "int", "x2": "int", "y2": "int"},
   {"button": "str"}, result=_DIRECT_RESULT, verified=True)
_c("direct_scroll", {"x": "int", "y": "int"},
   {"delta_x": "int", "delta_y": "int"}, result=_DIRECT_RESULT,
   verified=True)
_c("direct_type", {"text": "str"}, result=_DIRECT_RESULT + (
   "typed_chars", "leak_chars", "text_length", "text_sha256",
   "type_source", "abort_reason"), verified=True)
_c("direct_key", {"key": "str"}, result=_DIRECT_RESULT + (
   "key", "leak_chars", "abort_reason"), verified=True)
_c("heartbeat", optional={"client_id": "str"})
_c("status", result=("app_version", "supported_actions"))
_c("ui_tree", optional={"force": "bool", "budget_ms": "int"}, result=("ui",))
_c("capabilities", result=("supported_actions", "app_version"))
_c("list_monitors", result=("monitors", "mosaic"))
_c("read_snapshot",
   optional={"expected_text": "any", "expected_window": "any",
             "require_stable_frame": "bool",
             "stable_timeout_ms": "int", "snapshot_budget_ms": "int"},
   result=("snapshot", "verified", "readable"), verified=True)
_ZOOM_OPTIONAL = {"text": "str", "query": "str", "name": "str",
                  "element": "str", "label": "str", "window": "str",
                  "title": "str", "process": "str",
                  "process_name": "str", "role": "str",
                  "automation_id": "str", "element_id": "str",
                  "native_handle": "int", "click": "bool",
                  "invoke": "bool", "include_image": "bool",
                  "keep_lens": "bool", "hold": "bool",
                  "args": "dict", "verb": "str"}
_ZOOM_RESULT = ("verified", "readable", "target", "lens", "monitor",
                "image_data_url", "native_pixels",
                "coordinates_requested", "hud_controls_used",
                "transient_lens", "returned_to_previous_view",
                "returned_to_mosaic", "return_view", "previous_monitor",
                "return_monitor")
_c("zoom", optional=_ZOOM_OPTIONAL, result=_ZOOM_RESULT, verified=True)
_c("lens", optional=_ZOOM_OPTIONAL, result=_ZOOM_RESULT, verified=True)
_c("zoom_click", optional=_ZOOM_OPTIONAL,
   result=_ZOOM_RESULT + ("click", "after_snapshot"), verified=True)
_c("switch_monitor", optional={"monitor": "str"})
_c("dismiss_shell", result=("dismissed", "verified", "mouse_used",
                            "keyboard_used", "input_mode"), verified=True)
_c("context_menu", {"x": "int", "y": "int"}, _IDENTITY,
   result=("context_menu", "verified", "mouse_used", "mouse_restored",
           "input_mode"), verified=True)
_c("semantic_context_menu", optional={**_IDENTITY, "x": "int", "y": "int"},
   result=("verified", "mouse_used", "input_mode"), verified=True)
_c("semantic_select_field", optional=_IDENTITY,
   result=("selected", "identity", "verified", "mouse_used",
           "keyboard_used"), verified=True)
_c("list_windows", optional={"force": "bool"},
   result=("windows", "total", "mouse_used"))
_PHYSICAL_RESULT = ("physical_armed", "physical_consent", "verified",
                    "mouse_used", "keyboard_used")
_c("set_physical_input", {"armed": "bool"},
   {"ttl_seconds": "int", "target_identity": "dict", "reason": "str"},
   result=_PHYSICAL_RESULT, verified=True)
_c("request_physical_input", {"reason": "str"},
   {"target_identity": "dict", "ttl_seconds": "int",
    "request_ttl_seconds": "int"},
   result=_PHYSICAL_RESULT, verified=True)
_c("decide_physical_input", {"approved": "bool"},
   {"request_id": "str"}, result=_PHYSICAL_RESULT, verified=True)
_c("semantic_click", {"x": "int", "y": "int"},
   {**_IDENTITY, "button": "str"},
   result=("verified", "mouse_used", "mouse_restored", "input_mode"),
   verified=True)
_c("semantic_invoke", optional={**_IDENTITY, "expand_only": "bool"},
   result=("verified", "mouse_used", "input_mode"), verified=True)
_c("semantic_hover", optional={**_IDENTITY, "x": "int", "y": "int",
                               "dwell_ms": "int",
                               "expand_submenu": "bool"},
   result=("verified", "mouse_used", "input_mode"), verified=True)
_c("semantic_expand", optional=_IDENTITY,
   result=("verified", "mouse_used", "input_mode"), verified=True)
_c("semantic_set_value", {"text": "str"}, _IDENTITY,
   result=("verified", "mouse_used", "type_source", "text_length",
           "text_sha256"), verified=True)
_c("semantic_focus", optional=_IDENTITY,
   result=("verified", "mouse_used"), verified=True)
_c("alt_tab", optional={"reverse": "bool"},
   result=("verified", "method", "mouse_used", "keyboard_used",
           "input_mode"), verified=True)
_c("background_window", {"window_action": "str"},
   {"native_handle": "int", "expected_title": "str",
    "expected_process": "str", "expected_window_key": "str",
    "title": "str", "process_name": "str"},
   result=("verified", "title", "mouse_used", "keyboard_used",
           "input_mode"), verified=True)
_c("virtual_workspace", result=("virtual_monitor", "virtual_hid"))
_c("raise_taskbar", result=("verified", "mouse_used", "mouse_restored",
                            "input_mode"), verified=True)
_c("move_foreground_to_monitor", result=("verified", "inside_monitor"),
   verified=True)
_c("move_window_to_monitor", {"native_handle": "int"},
   {"expected_title": "str", "expected_process": "str",
    "expected_window_key": "str"},
   result=("verified", "inside_monitor"), verified=True)
_c("window_action", {"native_handle": "int", "window_action": "str"},
   result=("verified", "mouse_used", "keyboard_used", "input_mode"),
   verified=True)
_c("open_desktop_file", optional={"name": "str", "path": "str"})
_c("rename_desktop_file",
   optional={"name": "str", "path": "str", "new_name": "str"})
_c("create_desktop_text_file",
   optional={"name": "str", "folder": "str", "text": "str"})
_c("launch_app", {"app": "str"},
   {"monitor": "str", "verify_timeout_ms": "int"})
_c("open_app_path", optional={"path": "str", "uri": "str",
                              "app_query": "str", "name": "str"})
_c("app_catalog", optional={"query": "str", "refresh": "bool",
                            "app_query": "str"},
   result=("apps", "total", "shown", "raw_total",
           "duplicates_removed", "counts_consistent"))
_c("list_dir", {"path": "str"},
   result=("entries", "total", "shown", "omitted"))
_c("read_text", {"path": "str"})
_c("write_text", {"path": "str", "text": "str"},
   {"create_parent": "bool", "expected_sha256": "str",
    "confirmation_token": "str", "content": "str", "body": "str"})
_c("replace_text", {"path": "str", "old_text": "str",
                    "new_text": "str"},
   {"expected_sha256": "str", "confirmation_token": "str"})
_c("git_status", {"path": "str"},
   result=("is_repository", "error_code", "diagnosis", "success",
           "exit_code"))
_c("search_text", {"path": "str", "query": "str"},
   {"regex": "bool", "case_sensitive": "bool",
    "max_seconds": "number", "timeout_seconds": "number",
    "max_results": "int", "limit": "int", "pattern": "str"},
   result=("results", "matches", "shown", "total", "omitted",
           "omitted_detail", "omitted_count", "omitted_text",
           "truncated", "complete"))
_c("read_many", {"paths": "list"}, {"base_path": "str"},
   result=("files", "results", "total", "shown", "omitted"))
_c("project_snapshot", {"path": "str"},
   result=("path", "path_absolute", "results", "tree", "shown",
           "total", "omitted", "omitted_detail", "omitted_count",
           "omitted_text", "truncated", "complete"))
_c("apply_patch", optional={"path": "str", "changes": "list",
                            "test_command": "str",
                            "test_path": "str"})
_c("clipboard", optional={"operation": "str", "text": "str",
                          "value": "str"})
_c("run_project_command", {"command": "str", "path": "str"},
   result=("returncode", "exit_code", "success", "summary"))
_c("run_script", optional={"path": "str", "args": "list",
                           "text": "str", "language": "str",
                           "content": "str", "code": "str",
                           "command": "str", "script": "str",
                           "lang": "str"},
   result=("returncode", "exit_code", "success", "summary", "cwd"))
_c("start_job", {"command": "str", "path": "str"},
   {"client_request_id": "str"},
   result=("job_id", "running"))
_c("job_status", {"job_id": "str"},
   {"offset": "int", "stdout_offset": "int", "stderr_offset": "int"},
   result=("job_id", "running"))
_c("cancel_job", {"job_id": "str"})
_c("list_jobs", result=("jobs", "total"))
_c("cancel_command")
_c("capture_region", optional={"x_percent": "number",
                               "y_percent": "number",
                               "fraction": "number", "clear": "bool",
                               "monitor": "str", "region": "dict",
                               "transient_lens": "bool",
                               "return_to_previous_view": "bool",
                               "dezoom": "bool", "reason": "str",
                               "return_to_mosaic": "bool"})
_c("media_action", optional={"operation": "str", "action_name": "str",
                             "media_action": "str", "preset": "str",
                             "fit": "str", "overwrite": "bool",
                             "dry_run": "bool", "preview": "bool",
                             "save_path": "str",
                             "planned_destination": "str",
                             "preview_id": "str", "preview_token": "str",
                             "expected_output_sha256": "str",
                             "freeze_destination": "bool",
                             "path": "str", "value": "any",
                             "text": "str"})
_c("audio_level")
_c("command", optional={"verb": "str", "args": "dict", "text": "str",
                        "steps": "list", "dry_run": "bool",
                        "idempotency_key": "str"},
   result=("ok", "verb", "verified", "mouse_used", "hud_used", "result"),
   verified=True)
_c("macro", {"steps": "list"},
   {"stop_on_error": "bool", "dry_run": "bool",
    "idempotency_key": "str"},
   result=("ok", "verified", "complete", "results", "mouse_used", "hud_used"),
   verified=True)
_c("command_catalog", result=("verbs", "examples", "verified"), verified=True)
_c("sequence", {"steps": "list"}, result=("sequence", "complete"))
_c("screenshot", result=("screen",))
_c("click", {"x": "int", "y": "int"}, {"button": "str", "count": "int"},
   result=("mouse_used", "mouse_restored", "input_mode"))
_c("double_click", {"x": "int", "y": "int"}, {"button": "str"},
   result=("mouse_used", "mouse_restored", "input_mode"))
_c("type", {"text": "str", "target_identity": "dict"},
   result=("mouse_used", "keyboard_used", "input_mode", "type_source",
           "text_length", "text_sha256", "target", "typed_chars",
           "abort_reason", "leak_chars"))
_c("key", {"key": "str"}, {"target_identity": "dict"},
   result=("mouse_used", "keyboard_used", "input_mode", "target",
           "abort_reason", "leak_chars"))
_c("mouse_move", {"x": "int", "y": "int"},
   result=("mouse_used", "mouse_restored", "input_mode"))
_c("mouse_down", {"x": "int", "y": "int"}, {"button": "str"},
   result=("mouse_used", "mouse_restored", "input_mode"))
_c("mouse_up", {"x": "int", "y": "int"}, {"button": "str"},
   result=("mouse_used", "mouse_restored", "input_mode"))
_c("scroll", optional={"x": "int", "y": "int", "delta_x": "int",
                       "delta_y": "int", "delta": "int",
                       "ticks": "int"},
   result=("mouse_used", "mouse_restored", "input_mode"))
_c("key_down", {"target_identity": "dict"},
   {"key": "str", "code": "str"},
   result=("mouse_used", "keyboard_used", "input_mode", "target"))
_c("key_up", optional={"key": "str", "code": "str",
                       "target_identity": "dict"},
   result=("mouse_used", "keyboard_used", "input_mode"))
_c("release_all")
_c("selftest_status", optional={"report_dir": "str",
                                "generate_quick": "bool",
                                "quick": "bool"},
   result=("status", "terminal", "summary"))
_c("audit_catalog", result=("checks", "total"))
_c("audit_start", optional={"checks": "list", "exclude": "list",
                            "timeouts": "dict",
                            "total_timeout_seconds": "number",
                            "workspace_path": "str", "monitor": "str",
                            "selftest_report_dir": "str"},
   result=("job_id", "status", "progress"))
_c("audit_status", optional={"job_id": "str"},
   result=("found", "status", "progress", "counts", "checks"))
_c("audit_cancel", optional={"job_id": "str"},
   result=("job_id", "status"))
_c("audit_report", optional={"job_id": "str", "format": "str"},
   result=("filename", "content_type", "content", "verdict"))
for _delete in ("delete", "delete_file", "remove", "remove_file",
                "trash", "trash_file"):
    _c(_delete, {"path": "str"})


class ContractError(ValueError):
    """Violazione contratto: fail-fast, nessun effetto eseguito."""

    kind = "contract_violation"
    status = 400


def _type_ok(value: Any, kind: str) -> bool:
    if kind == "any":
        return True
    if kind == "str":
        return isinstance(value, str)
    if kind == "bool":
        return isinstance(value, bool)
    if kind == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return (isinstance(value, (int, float))
                and not isinstance(value, bool))
    if kind == "list":
        return isinstance(value, list)
    if kind == "dict":
        return isinstance(value, dict)
    return False


ACTION_ALIASES = {
    "batch": "macro", "ps": "run_script",
    "powershell": "run_script", "shell": "run_script",
    "cmd": "run_script", "write": "write_text",
    "search": "search_text", "paste": "command",
    "enter": "direct_key", "lente": "zoom",
    "lens_click": "zoom_click",
}
_TEXT_ALIASES = ("content", "body", "data", "code", "command", "script")

def _alias_text(payload, action):
    values = [payload[k] for k in ("text",) + _TEXT_ALIASES
              if isinstance(payload.get(k), str) and payload.get(k)]
    if len(set(values)) > 1:
        raise ContractError(
            f"{action}: text/content aliases disagree; send one")
    if values:
        payload["text"] = values[0]
    elif "text" not in payload:
        for key in _TEXT_ALIASES:
            if isinstance(payload.get(key), str):
                payload["text"] = payload[key]
                break

def normalize_payload(payload):
    """v76: one coherent alias layer before contract validation.

    Field evidence: batch/ps/shell were rejected as out of contract,
    write {content:...} produced a 0-byte file because only text was
    read. Aliases canonicalize here, never silently drop content.
    """
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    raw_action = str(out.get("action") or "").strip().lower()
    action = ACTION_ALIASES.get(raw_action, raw_action)
    if raw_action:
        out["action"] = action
        if action != raw_action:
            out.setdefault("alias_from", raw_action)
    # v77-A: monitor mosaic/mosaico -> all (dichiarato, non perso).
    if isinstance(out.get("monitor"), str):
        alias = MONITOR_ALIASES.get(out["monitor"].strip().lower())
        if alias:
            out.setdefault("monitor_alias_from",
                           out["monitor"].strip().lower())
            out["monitor"] = alias
    if raw_action in {"ps", "powershell"}:
        out.setdefault("language", "powershell")
    if raw_action in {"shell", "cmd"}:
        out.setdefault("language", "cmd")
    if raw_action == "paste":
        args = dict(out.get("args") or {})
        for key in ("text", "content", "submit", "enter"):
            if key in out and key not in args:
                args[key] = out[key]
        out.update({"verb": "paste", "args": args})
    if raw_action == "enter":
        out.setdefault("key", "Enter")
    if action in {"write_text", "run_script", "direct_type", "type",
                  "semantic_set_value", "clipboard"}:
        _alias_text(out, action)
    if action == "run_script" and out.get("lang") and not out.get("language"):
        out["language"] = out["lang"]
    if action == "search_text":
        if not out.get("query"):
            out["query"] = str(out.get("pattern") or out.get("regex_query") or "")
        if "is_regex" in out and "regex" not in out:
            out["regex"] = bool(out["is_regex"])
    if action == "command":
        verb = str(out.get("verb") or "").strip().lower()
        verb = {"batch": "macro", "powershell": "ps",
                "cmd": "shell"}.get(verb, verb)
        if verb:
            out["verb"] = verb
        args = out.get("args")
        if isinstance(args, dict):
            args = dict(args)
            if isinstance(args.get("monitor"), str):
                alias = MONITOR_ALIASES.get(
                    args["monitor"].strip().lower())
                if alias:
                    args.setdefault("monitor_alias_from",
                                    args["monitor"].strip().lower())
                    args["monitor"] = alias
            if verb in {"write", "paste", "script", "ps", "shell"}:
                _alias_text(args, verb)
            out["args"] = args
    if action in {"macro", "sequence"} and isinstance(out.get("steps"), list):
        steps = []
        for step in out["steps"]:
            if isinstance(step, dict) and step.get("action"):
                steps.append(normalize_payload(step))
            elif isinstance(step, dict):
                step = dict(step)
                verb = str(step.get("verb") or "").strip().lower()
                step["verb"] = {"batch": "macro", "powershell": "ps",
                                "cmd": "shell"}.get(verb, verb)
                if isinstance(step.get("args"), dict):
                    args = dict(step["args"])
                    if step["verb"] in {"write", "paste", "script", "ps", "shell"}:
                        _alias_text(args, step["verb"])
                    step["args"] = args
                steps.append(step)
            else:
                steps.append(step)
        out["steps"] = steps
    return out

def validate_payload(action: str, payload: dict[str, Any]) -> None:
    """Fail-fast su azione/campi/tipi prima di qualsiasi effetto."""
    contract = ACTION_CONTRACTS.get(action)
    if contract is None:
        raise ContractError(
            f"Azione fuori contratto: {action!r} "
            f"(contratto {CONTRACT_VERSION})")
    if not isinstance(payload, dict):
        raise ContractError("Payload azione non e' un oggetto")
    for field, kind in contract["required"].items():
        if field not in payload or payload[field] is None:
            raise ContractError(
                f"{action}: campo richiesto mancante {field}")
        if not _type_ok(payload[field], kind):
            raise ContractError(
                f"{action}: campo {field} deve essere {kind}, "
                f"ricevuto {type(payload[field]).__name__}")
    for field, kind in contract["optional"].items():
        if field in payload and payload[field] is not None and \
                not _type_ok(payload[field], kind):
            raise ContractError(
                f"{action}: campo {field} deve essere {kind}, "
                f"ricevuto {type(payload[field]).__name__}")
    strict = {
        "set_physical_input", "semantic_click", "semantic_invoke",
        "semantic_hover", "semantic_expand", "semantic_set_value",
        "semantic_focus", "semantic_select_field",
        "semantic_context_menu", "context_menu", "background_window",
        "move_window_to_monitor", "window_action", "raise_taskbar",
        "dismiss_shell",
        "alt_tab", "list_windows", "click", "double_click",
        "mouse_move", "mouse_down", "mouse_up", "scroll", "type",
        "key", "key_down", "key_up",
    }
    if action in strict:
        allowed = GLOBAL_FIELDS | set(contract["required"]) | set(
            contract["optional"])
        unknown = sorted(set(payload) - allowed)
        if unknown:
            raise ContractError(
                f"{action}: campi sconosciuti {', '.join(unknown)}")
    if "physical_armed" in payload and not isinstance(
            payload["physical_armed"], bool):
        raise ContractError("physical_armed deve essere bool")
    # v77-A tipi guard read-before-act: mai expected malformato che
    # il guard ignorerebbe in silenzio agendo alla cieca.
    for _flag in ("read_before_act", "require_stable_frame"):
        if _flag in payload and not isinstance(payload[_flag], bool):
            raise ContractError(f"{_flag} deve essere bool")
    for _ms in ("stable_timeout_ms", "snapshot_budget_ms"):
        if _ms in payload and (not _type_ok(payload[_ms], "int")
                               or not 0 <= payload[_ms] <= 10000):
            raise ContractError(f"{_ms} deve essere int 0..10000")
    if "expected_text" in payload and payload["expected_text"] is not None:
        _et = payload["expected_text"]
        if not (isinstance(_et, str) or (
                isinstance(_et, list) and _et and all(
                    isinstance(v, str) and v.strip() for v in _et))):
            raise ContractError(
                "expected_text deve essere str o lista di str")
    if "expected_window" in payload and \
            payload["expected_window"] is not None:
        _ew = payload["expected_window"]
        if not (isinstance(_ew, str) and _ew.strip()) and not (
                isinstance(_ew, dict) and any(
                    _ew.get(k) for k in (
                        "title", "process_name", "process",
                        "native_handle"))):
            raise ContractError(
                "expected_window deve essere titolo str o dict "
                "{title/process_name/native_handle[, foreground]}")
    if action == "background_window":
        if payload.get("window_action") not in {"minimize", "restore"}:
            raise ContractError(
                "background_window: window_action minimize|restore")
        if not any(payload.get(k) for k in (
                "native_handle", "expected_window_key", "expected_title",
                "title", "expected_process", "process_name")):
            raise ContractError(
                "background_window: finestra esplicita richiesta")
    if action in {"semantic_invoke", "semantic_expand",
                  "semantic_set_value", "semantic_focus",
                  "semantic_select_field"} and not any(
            payload.get(k) for k in (
                "name", "automation_id", "element_id", "native_handle",
                "query")):
        raise ContractError(f"{action}: identita' richiesta")
    if action in {"type", "semantic_set_value"} or (
            action == "clipboard" and payload.get("operation") == "set"):
        source = payload.get("type_source")
        allowed_sources = {"editor", "clipboard", "field", "keyboard"}
        if action != "type":
            allowed_sources.discard("keyboard")
        if source not in allowed_sources:
            raise ContractError(
                f"{action}: type_source esplicita richiesta "
                f"({'|'.join(sorted(allowed_sources))})")
        if source != "keyboard":
            import hashlib as _hashlib
            text = payload.get("text")
            if not isinstance(text, str):
                raise ContractError(f"{action}: text richiesto")
            if payload.get("text_length") != len(text):
                raise ContractError(
                    f"{action}: text_length non coincide "
                    f"({payload.get('text_length')!r} != {len(text)})")
            digest = _hashlib.sha256(text.encode("utf-8")).hexdigest()
            if payload.get("text_sha256") != digest:
                raise ContractError(
                    f"{action}: text_sha256 non coincide; "
                    "nessuna azione eseguita")
    if action in {"type", "key", "key_down"}:
        key_name = str(payload.get("key") or "").strip().lower()
        alt_tab = action == "key" and key_name in {
            "alt+tab", "alt-tab", "shift+alt+tab", "lalt+tab",
            "ralt+tab"}
        if not alt_tab:
            target = payload.get("target_identity")
            if not isinstance(target, dict) or not (
                    target.get("native_handle")
                    or target.get("window_key")) or not (
                    target.get("process_name")
                    or target.get("process")) or not target.get("title"):
                raise ContractError(
                    f"{action}: target_identity esplicita richiesta "
                    "(native_handle/window_key + process_name + title); "
                    "mai foreground generico, fisico armato non basta. "
                    "Default sicuro: semantic_set_value")
    if action == "clipboard" and payload.get(
            "operation", "get") not in {"get", "set", "clear"}:
        raise ContractError("clipboard: operation get|set|clear")
    if action == "set_physical_input":
        ttl = payload.get("ttl_seconds", 120)
        if not _type_ok(ttl, "int") or not 5 <= ttl <= 900:
            raise ContractError("ttl_seconds deve essere intero 5..900")
    if action == "macro":
        steps = payload.get("steps") or []
        if not steps or len(steps) > 50:
            raise ContractError("macro: servono 1-50 passi")
        for step in steps:
            if not isinstance(step, dict):
                raise ContractError("macro: passo non oggetto")
            if step.get("action") in {"macro", "batch"} or step.get("verb") in {"macro", "batch"}:
                raise ContractError("macro: annidata non consentita")
            if step.get("action") and step["action"] not in {"command"}:
                _step = normalize_payload(step)
                validate_payload(str(_step["action"]), _step)
    if action == "sequence":
        steps = payload.get("steps") or []
        if not steps or len(steps) > 50:
            raise ContractError("sequence: servono 1-50 passi")
        for step in steps:
            if not isinstance(step, dict):
                raise ContractError("sequence: passo non oggetto")
            step = normalize_payload(step)
            step_action = str(step.get("action", "")).strip()
            if step_action == "wait":
                if not _type_ok(step.get("ms", 0), "int"):
                    raise ContractError("wait: ms deve essere int")
                continue
            if step_action == "sequence":
                raise ContractError("sequence: annidata non consentita")
            validate_payload(step_action, step)


def validate_result(action: str, result: Any) -> list[str]:
    """Invarianti risultato; ritorna violazioni (vuoto = ok).

    Non solleva: il chiamante decide fail-fast. Un'azione con
    verified obbligatorio senza verified bool e' una violazione:
    successo senza verifica end-to-end non deve passare.
    """
    problems: list[str] = []
    if not isinstance(result, dict):
        return [f"{action}: risultato non oggetto"]
    contract = ACTION_CONTRACTS.get(action) or {}
    inner = result.get("result") if isinstance(
        result.get("result"), dict) else result
    for key in contract.get("result_keys", ()):
        if key not in inner and key not in result:
            problems.append(f"{action}: chiave risultato assente {key}")
    if contract.get("verified_required"):
        verified = inner.get("verified", result.get("verified"))
        if not isinstance(verified, bool):
            problems.append(
                f"{action}: verified obbligatorio bool, "
                f"ricevuto {verified!r}")
    elif "verified" in inner and not isinstance(
            inner["verified"], bool):
        problems.append(f"{action}: verified non bool")
    if isinstance(inner.get("truncated"), bool) and \
            isinstance(inner.get("complete"), bool) and \
            inner["truncated"] and inner["complete"]:
        problems.append(f"{action}: truncated e complete insieme")
    for key in ("returncode", "exit_code"):
        if key in inner and inner[key] is not None and (
                not isinstance(inner[key], int)
                or isinstance(inner[key], bool)):
            problems.append(f"{action}: {key} non int|null")
    if "success" in inner and not isinstance(inner["success"], bool):
        problems.append(f"{action}: success non bool")
    if "summary" in inner and not (
            isinstance(inner["summary"], str) and inner["summary"]):
        problems.append(f"{action}: summary vuota/non stringa")
    # v43 invarianti conti fail-fast: interi stretti, equazioni.
    import math as _math
    def _count(key):
        value = inner.get(key)
        if value is None:
            return None
        if type(value) is not int or not _math.isfinite(value) or value < 0:
            problems.append(f"{action}: conteggio {key} non intero>=0: {value!r}")
            return None
        return value
    total, shown = _count("total"), _count("shown")
    omitted = _count("omitted")
    if total is not None and shown is not None and shown > total:
        problems.append(f"{action}: shown {shown} > total {total}")
    # v45: omitted/results tipi per OGNI azione (batteria: snapshot/
    # search omitted dict, results assente). omitted presente =
    # int>=0|null (null = sconosciuti, solo se dichiarato da
    # truncated/complete=false/errore); il dettaglio vive in
    # omitted_detail (dict di int>=0|null), mai in omitted.
    # results presente = list, mai dict/str/None.
    for container in ((inner,) if inner is result else (inner, result)):
        if "omitted" in container and container["omitted"] is not None \
                and (type(container["omitted"]) is not int
                     or container["omitted"] < 0):
            problems.append(
                f"{action}: omitted deve essere int>=0|null, "
                f"ricevuto {type(container['omitted']).__name__}")
        if "results" in container and not isinstance(
                container["results"], list):
            problems.append(
                f"{action}: results deve essere list, "
                f"ricevuto {type(container['results']).__name__}")
    if "omitted" in inner and inner["omitted"] is None and not (
            inner.get("truncated") is True
            or inner.get("complete") is False
            or inner.get("error") or inner.get("error_code")):
        problems.append(
            f"{action}: omitted null non dichiarato "
            "(serve truncated/complete=false/errore)")
    if "omitted_detail" in inner:
        detail = inner["omitted_detail"]
        if not isinstance(detail, dict):
            problems.append(f"{action}: omitted_detail non dict")
        else:
            for key, value in detail.items():
                if value is not None and (
                        type(value) is not int or value < 0):
                    problems.append(
                        f"{action}: omitted_detail[{key!r}] "
                        f"non int>=0|null: {value!r}")
    if "omitted_count" in inner:
        count = _count("omitted_count")
        if "omitted" in inner and count != omitted:
            problems.append(
                f"{action}: omitted_count {count!r} != "
                f"omitted {omitted!r}")
    if "omitted_text" in inner:
        text = inner["omitted_text"]
        if not (isinstance(text, str) and text):
            problems.append(f"{action}: omitted_text vuota/non stringa")
        elif omitted is not None and text != str(omitted):
            problems.append(
                f"{action}: omitted_text {text!r} != {str(omitted)!r}")
        elif "omitted" in inner and omitted is None and \
                "sconosciut" not in text.lower():
            problems.append(
                f"{action}: omitted null ma omitted_text {text!r} "
                "non dichiara sconosciuti")
    # Equazione generica quando i tre conti sono noti; read_many
    # conta anche i duplicati rimossi nel totale (sotto).
    if action != "read_many" and None not in (total, shown, omitted) \
            and total != shown + omitted:
        problems.append(
            f"{action}: total {total} != shown {shown} + "
            f"omitted {omitted}")
    if action in ("search_text", "project_snapshot", "read_many"):
        results = inner.get("results")
        if isinstance(results, list) and shown is not None \
                and len(results) != shown:
            problems.append(
                f"{action}: len(results) {len(results)} != "
                f"shown {shown}")
    if action in ("search_text", "project_snapshot"):
        # shown/total/omitted sempre presenti (result_keys); shown
        # int vero, total/omitted int o entrambi null (troncata:
        # totale e omessi sconosciuti dichiarati, mai uno solo).
        if shown is None:
            problems.append(f"{action}: shown deve essere int>=0")
        if (total is None) != (omitted is None):
            problems.append(
                f"{action}: total {total!r} e omitted {omitted!r} "
                "devono essere entrambi int o entrambi null")
        if inner.get("complete") is True and (
                omitted != 0 or total != shown):
            problems.append(
                f"{action}: complete ma total {total!r} != "
                f"shown {shown!r} / omitted {omitted!r} != 0")
        alias_key = "matches" if action == "search_text" else "tree"
        alias = inner.get(alias_key)
        if not isinstance(alias, list):
            problems.append(f"{action}: {alias_key} deve essere list")
        elif isinstance(inner.get("results"), list) \
                and inner["results"] != alias:
            problems.append(
                f"{action}: results non e' alias di {alias_key}")
    if action == "app_catalog":
        raw, dup = _count("raw_total"), _count("duplicates_removed")
        if None not in (raw, dup, total) and raw != total + dup:
            problems.append(
                f"app_catalog: raw {raw} != total {total} + duplicati {dup}")
        if inner.get("counts_consistent") is False:
            problems.append("app_catalog: counts_consistent=false")
        apps = inner.get("apps")
        if isinstance(apps, list) and shown is not None and len(apps) != shown:
            problems.append(f"app_catalog: len(apps) {len(apps)} != shown {shown}")
    if action == "read_many":
        dup = _count("duplicates_removed")
        if None not in (total, shown, omitted, dup) \
                and total != shown + omitted + dup:
            problems.append(
                f"read_many: total {total} != shown {shown} + omitted {omitted} + dup {dup}")
    if action == "ui_tree":
        ui = inner.get("ui") if isinstance(inner.get("ui"), dict) else inner
        raw, dup = ui.get("raw_count"), ui.get("duplicates_removed")
        count = ui.get("element_count")
        self_excluded = ui.get("self_excluded") or 0
        desktop_omitted = ui.get("desktop_list_omitted") or 0
        if all(type(v) is int for v in (
                raw, dup, count, self_excluded, desktop_omitted)) \
                and raw != count + dup + self_excluded + desktop_omitted:
            problems.append(
                f"ui_tree: raw {raw} != elementi {count} + duplicati {dup} "
                f"+ self {self_excluded} + Desktop omessi {desktop_omitted}")
    return problems


def contract_summary() -> dict[str, Any]:
    return {
        "contract_version": CONTRACT_VERSION,
        "actions": sorted(ACTION_CONTRACTS),
        "action_aliases": dict(ACTION_ALIASES),
        "monitor_aliases": dict(MONITOR_ALIASES),
        "default_monitor": "all",
        "read_before_act_fields": [
            "read_before_act", "expected_text", "expected_window",
            "require_stable_frame"],
        "verified_required": sorted(
            name for name, spec in ACTION_CONTRACTS.items()
            if spec["verified_required"]),
    }
