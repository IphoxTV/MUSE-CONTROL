"""Semantic UI invocation, hover and expand behaviour for LocalAgent.

Methods are moved verbatim from LocalAgent; the mixin is not usable
standalone and relies on LocalAgent state initialised in agent.py.
"""

from __future__ import annotations

import hashlib

from typing import Any
import ctypes
import platform
import re
import subprocess
import time

from muse_agent_common import (
    AgentError, _clean_powershell_error, _powershell_file_command,
    child_env,
)
from muse_agent_shell import forbidden_input_reason, target_identity


def safe_int(value) -> int:
    try:
        return int(float(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


class SemanticMixin:
    def window_action(self, native_handle: int, action_name: str) -> dict[str, Any]:
        self._require_input()
        if platform.system() != "Windows":
            # Linux/Xvfb: focus esplicito verificato (target tastiera).
            if action_name != "focus":
                raise AgentError(
                    "Azioni finestra Linux: solo focus disponibile")
            import shutil as _shutil
            xdotool = _shutil.which("xdotool")
            if not xdotool or not int(native_handle or 0):
                raise AgentError("Focus finestra Linux non disponibile")
            done = subprocess.run(
                [xdotool, "windowfocus", "--sync",
                 str(int(native_handle))],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=5, check=False)
            foreground = self._foreground_probe_identity()
            verified = bool(
                done.returncode == 0
                and int(foreground.get("native_handle") or 0)
                == int(native_handle))
            self._invalidate_ui_cache()
            return {"window_action": action_name,
                    "native_handle": int(native_handle),
                    "verified": verified,
                    "foreground_after": foreground,
                    "mouse_used": False, "keyboard_used": False,
                    "input_mode": "xdotool-windowfocus",
                    "scanned_at": time.time()}
        user32 = ctypes.windll.user32
        self._win32_prototypes(user32)
        hwnd = int(native_handle)
        if not hwnd or not user32.IsWindow(hwnd):
            raise AgentError("Finestra non più esistente")
        class_buffer = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, class_buffer, 256)
        title_buffer = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, title_buffer, 512)
        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if self._is_shell_or_control_window(
                class_buffer.value,
                self._process_name_for_pid(int(pid.value)),
                title_buffer.value):
            raise AgentError(
                "Azione finestra rifiutata su shell/controllo", 403)
        commands = {
            "focus": None, "minimize": 6, "maximize": 3, "restore": 9,
        }
        activation = None
        if action_name == "close":
            user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
            time.sleep(0.25)
            verified = not bool(user32.IsWindow(hwnd))
        elif action_name in commands:
            if action_name == "minimize":
                user32.ShowWindow(hwnd, commands[action_name])
                verified = False
                for _ in range(10):
                    time.sleep(0.05)
                    verified = bool(user32.IsIconic(hwnd))
                    if verified:
                        break
            else:
                if commands[action_name] is not None:
                    user32.ShowWindow(hwnd, commands[action_name])
                # v53: focus/restore/maximize attivano hwnd con
                # sequenza anti-foreground-lock e verifica reale;
                # prima verified era solo IsWindow (successo finto
                # mentre Brave restava foreground).
                activation = self._activate_window_hwnd(
                    hwnd, timeout=1.8)
                verified = bool(activation.get("verified"))
                if action_name == "maximize":
                    verified = bool(verified and user32.IsZoomed(hwnd))
                elif action_name == "restore":
                    verified = bool(verified
                                    and not user32.IsIconic(hwnd))
        else:
            raise AgentError(f"Azione finestra non consentita: {action_name}")
        self._invalidate_ui_cache()
        return {"window_action": action_name, "native_handle": hwnd,
                "verified": verified,
                "verified_exists": bool(user32.IsWindow(hwnd)),
                "activation": activation,
                "foreground_after": self._semantic_foreground_identity(),
                "mouse_used": False, "keyboard_used": False,
                "input_mode": "win32-api",
                "scanned_at": time.time()}

    # -- invoke/hover/expand semantici -----------------------------------
    @staticmethod
    def _is_start_candidate(name: str, automation_id: str,
                            source: str = "") -> bool:
        """Pulsante Start Windows, non un omonimo qualsiasi.

        ``RestartButton`` contiene "start" ma non è Start; un
        pulsante "Start" dentro un'app foreground non deve alzare la
        taskbar né entrare nella verifica anti-doppio-toggle.
        L'etichetta nuda conta solo da scope shell/taskbar (o
        identità senza source, compatibilità chiamanti vecchi).
        """
        label = re.sub(r"[&\s]+", " ", str(name or "")).strip().lower()
        aid = "".join(ch for ch in str(automation_id or "").lower()
                      if ch.isalnum())
        if aid in {"start", "startbutton", "startmenu",
                   "startmenubutton"} or (
                aid.endswith("startbutton")
                and "restart" not in aid):
            return True
        return label in {"start", "avvio"} and str(source or "") in {
            "", "shell", "taskbar"}

    def _start_open_now(self) -> bool | None:
        """Start aperto secondo EnumWindows (None fuori Windows)."""
        if platform.system() != "Windows":
            return None
        try:
            return any(w.get("surface") == "start"
                       for w in self._visible_shell_windows())
        except Exception:
            return None

    @staticmethod
    def _uia_error_kind(exc: BaseException) -> str:
        kind = str(getattr(exc, "kind", "") or "").strip().lower()
        if not kind and isinstance(getattr(exc, "details", None), dict):
            kind = str(exc.details.get("kind") or "").strip().lower()
        message = str(exc).lower()
        if not kind:
            for candidate in ("physical_not_armed", "verify_failed",
                              "password", "read_only", "no_pattern",
                              "not_found", "ambiguous"):
                if candidate in message:
                    kind = candidate
                    break
        if kind in {"stale_reference", "stale", "element_not_available",
                    "elementnotavailable"} or any(marker in message for marker in (
                        "stale_reference", "stale reference",
                        "elementnotavailable", "element not available",
                        "riferimento obsoleto", "non è più disponibile",
                        "non e' piu' disponibile", "elemento non disponibile")):
            return "stale_reference"
        return kind or "error"

    def _semantic_invoke_once(self, name: str, role: str,
                              automation_id: str, element_id: str,
                              native_handle: int,
                              expand_only: bool = False,
                              allow_physical: bool = False,
                              source: str = "",
                              expected_bounds: dict[str, Any] | None = None
                              ) -> dict[str, Any]:
        if self.uia_client is not None:
            # Il client dichiara da solo unavailable fuori Windows.
            kwargs = {"element_id": element_id,
                      "native_handle": native_handle,
                      "allow_physical_input": bool(allow_physical),
                      "source": source,
                      "expected_bounds": expected_bounds}
            if expand_only:
                kwargs["expand_only"] = True
            return self.uia_client.semantic_invoke(
                name, role, automation_id, **kwargs)
        if platform.system() != "Windows":
            raise AgentError("Invoke semantico disponibile solo su Windows")
        env = child_env()
        env["MUSE_CONTROL_UI_NAME"] = name
        env["MUSE_CONTROL_UI_ROLE"] = role
        env["MUSE_CONTROL_UI_AUTOMATION_ID"] = automation_id
        env["MUSE_CONTROL_UI_EXPAND_ONLY"] = "1" if expand_only else ""
        env["MUSE_CONTROL_UI_ELEMENT_ID"] = str(element_id or "")
        env["MUSE_CONTROL_UI_HANDLE"] = str(int(native_handle or 0))
        script = r"""
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$name=$env:MUSE_CONTROL_UI_NAME; $role=$env:MUSE_CONTROL_UI_ROLE; $aid=$env:MUSE_CONTROL_UI_AUTOMATION_ID
$expandOnly=[bool]$env:MUSE_CONTROL_UI_EXPAND_ONLY
$root=[System.Windows.Automation.AutomationElement]::RootElement
$conditions=@()
if ($name) { $conditions += New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty,$name) }
if ($aid) { $conditions += New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::AutomationIdProperty,$aid) }
if ($conditions.Count -eq 0) { throw 'Nome o automation_id mancante' }
elseif ($conditions.Count -eq 1) { $condition=$conditions[0] }
else { $condition=New-Object System.Windows.Automation.AndCondition([System.Windows.Automation.Condition[]]$conditions) }
# Mai primo omonimo da root: top-level, element_id/handle vincoli,
# ambiguita' rifiutata (stesso contratto set_value/focus v39).
$elementId=$env:MUSE_CONTROL_UI_ELEMENT_ID
$handle=[int64]$env:MUSE_CONTROL_UI_HANDLE
$walker=[System.Windows.Automation.TreeWalker]::RawViewWalker
function Get-Rid2($el) { try { return (($el.GetRuntimeId() | ForEach-Object { [string]$_ }) -join '.') } catch { return '' } }
function Test-Ancestor2($el) {
  if ($handle -le 0) { return $true }
  $cur=$el
  for ($i=0; $i -lt 40 -and $null -ne $cur; $i++) {
    try {
      if ([int64]$cur.Current.NativeWindowHandle -eq $handle) { return $true }
      $cur=$walker.GetParent($cur)
    } catch { return $false }
  }
  return $false
}
$matches=New-Object System.Collections.ArrayList
$seen=@{}
$tops = if ($handle -gt 0) {
  # v53 targeted fallback: solo finestra hwnd via FromHandle.
  @([System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$handle))
} else {
  $root.FindAll([System.Windows.Automation.TreeScope]::Children,[System.Windows.Automation.Condition]::TrueCondition)
}
foreach ($top in $tops) {
  try {
    foreach ($item in $top.FindAll([System.Windows.Automation.TreeScope]::Descendants,$condition)) {
      try {
        $itemRole=$item.Current.ControlType.ProgrammaticName.Replace('ControlType.','')
        if ($role -and $itemRole -ne $role) { continue }
        $rid=Get-Rid2 $item
        if ($elementId -and $rid -ne $elementId) { continue }
        if (-not (Test-Ancestor2 $item)) { continue }
        $key=if ($rid) { $rid } else { "$($item.Current.Name)|$($item.Current.AutomationId)|$($item.Current.BoundingRectangle.X),$($item.Current.BoundingRectangle.Y)" }
        if ($seen.ContainsKey($key)) { continue }
        $seen[$key]=$true; [void]$matches.Add($item)
      } catch { continue }
    }
  } catch { continue }
}
if ($matches.Count -eq 0) { throw "stale_reference|Controllo non trovato: $role $name" }
if ($matches.Count -gt 1) { throw "ambiguous|Piu controlli corrispondono a $role ${name}: selezione non univoca" }
$target=$matches[0]
$pattern=$null
if ($expandOnly -and $target.TryGetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern,[ref]$pattern)) {
  $state=$pattern.Current.ExpandCollapseState
  if ($state -eq [System.Windows.Automation.ExpandCollapseState]::Expanded) { 'already-expanded'; exit 0 }
  $pattern.Expand(); 'expand'; exit 0
}
if ($target.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern,[ref]$pattern)) { $pattern.Invoke(); 'invoke'; exit 0 }
if ($target.TryGetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern,[ref]$pattern)) {
  $state=$pattern.Current.ExpandCollapseState
  if ($state -eq [System.Windows.Automation.ExpandCollapseState]::Collapsed -or $state -eq [System.Windows.Automation.ExpandCollapseState]::PartiallyExpanded) { $pattern.Expand(); 'expand'; exit 0 }
  if ($expandOnly -or $role -in @('MenuItem','Menu','ComboBox','SplitButton')) { 'already-expanded'; exit 0 }
  $pattern.Collapse(); 'collapse'; exit 0
}
if ($target.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern,[ref]$pattern)) { $pattern.Select(); 'select'; exit 0 }
if ($target.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern,[ref]$pattern)) { $pattern.Toggle(); 'toggle'; exit 0 }
$target.SetFocus(); 'focus'
"""
        completed = subprocess.run(
            _powershell_file_command(script, "semantic-invoke"),
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, env=env, check=False,
        )
        if completed.returncode != 0:
            detail = _clean_powershell_error(
                completed.stderr.strip() or completed.stdout.strip())
            if "stale_reference" in detail.lower():
                raise AgentError(
                    "Riferimento controllo obsoleto (stale_reference): "
                    + detail, 404,
                    details={"kind": "stale_reference",
                             "ambiguous_action": False})
            raise AgentError("Invoke semantico non riuscito: " + detail)
        method = (completed.stdout.strip().splitlines()[-1]
                  if completed.stdout.strip() else "")
        return {"invoked": method not in {"focus", "already-expanded"},
                "acted": method not in {"focus", "already-expanded"},
                "verified": method in {"invoke", "expand", "select",
                                       "toggle", "already-expanded"},
                "mouse_used": False, "keyboard_used": False,
                "input_mode": "semantic-uia",
                "name": name, "role": role, "method": method}

    def _start_semantic_fallback(
            self, name: str, role: str, automation_id: str,
            expand_only: bool, expected_bounds: Any,
            start_before: bool | None,
            first_error: BaseException) -> dict[str, Any] | None:
        """Fallback Start semantico (v45): identita' alternativa
        StartButton/Button o Start/Custom via pattern UIA, mai
        key_down/coordinate disarmati. Solo se lo stato Start non
        e' gia' cambiato (niente doppio toggle)."""
        if start_before is not None:
            start_now = self._start_open_now()
            if start_now is not None and start_now != start_before:
                self._invalidate_ui_cache()
                return {"invoked": True, "acted": True, "name": name,
                        "role": role, "method": "start-state-toggled",
                        "verified": True, "is_start": True,
                        "start_open_before": start_before,
                        "start_open_after": start_now,
                        "mouse_used": False, "keyboard_used": False,
                        "input_mode": "semantic-uia",
                        "fallback": "semantic-state-check"}
        aid_norm = "".join(
            ch for ch in str(automation_id or "").lower()
            if ch.isalnum())
        if aid_norm != "startbutton":
            alt_name, alt_role, alt_aid = "Start", "Button", "StartButton"
        else:
            alt_name, alt_role, alt_aid = "Start", "Custom", ""
        if (alt_name, alt_role, alt_aid) == (name, role, automation_id):
            return None
        try:
            result = self._semantic_invoke_once(
                alt_name, alt_role, alt_aid, "", 0,
                expand_only=expand_only, allow_physical=False,
                source="shell", expected_bounds=expected_bounds)
        except Exception:
            return None
        if not isinstance(result, dict):
            return None
        result = self._normalize_semantic_result(result)
        result["fallback"] = "semantic-start-identity"
        result["fallback_from"] = str(first_error)[:200]
        result["keyboard_used"] = False
        if not result.get("mouse_used"):
            result["input_mode"] = "semantic-uia"
        self._invalidate_ui_cache()
        return result

    def semantic_invoke(self, name: str, role: str, automation_id: str = "",
                        element_id: str = "",
                        native_handle: int = 0,
                        expand_only: bool = False,
                        source: str = "",
                        expected_bounds: dict[str, Any] | None = None,
                        allow_physical: bool = False,
                        monitor: str | None = None
                        ) -> dict[str, Any]:
        """Invoke con retry sicuro su riferimento obsoleto.

        Batteria v32: Start rispondeva ``stale_reference`` e l'errore
        arrivava in pagina senza kind ne' retry. Qui: un solo retry,
        solo se l'errore e' stale (o not_found con identita' di
        snapshot) E l'azione non puo' essere gia' partita
        (``ambiguous_action`` False). Il retry scarta element_id e
        native_handle (l'identita' obsoleta) e riusa nome/ruolo/
        automation_id. Per Start lo stato aperto/chiuso e' rilevato
        prima e dopo l'errore: se e' cambiato, il toggle e' avvenuto
        nonostante l'errore e NON si ritenta (niente doppio toggle).
        """
        self._require_input()
        name = str(name or ""); role = str(role or "")
        automation_id = str(automation_id or "")
        element_id = str(element_id or "")
        is_start = self._is_start_candidate(name, automation_id, source)
        taskbar_raise = None
        if is_start or source in {"shell", "taskbar"}:
            # Invoke su Start/taskbar auto-hide senza raise = no-op
            # (v40). Raise prima, anche disarmato via Win32 API.
            try:
                taskbar_raise = self.raise_taskbar(
                    monitor, allow_physical=allow_physical)
            except Exception as exc:
                taskbar_raise = {"taskbar": "raise_failed",
                                 "verified": False,
                                 "error": f"{type(exc).__name__}: {exc}"}
        start_before = self._start_open_now() if is_start else None
        try:
            result = self._semantic_invoke_once(
                name, role, automation_id, element_id,
                int(native_handle or 0), expand_only=expand_only,
                allow_physical=allow_physical, source=source,
                expected_bounds=expected_bounds)
            if isinstance(result, dict):
                result = self._normalize_semantic_result(result)
                result.setdefault("retried", False)
                if taskbar_raise is not None:
                    result["taskbar_raise"] = taskbar_raise
            # Azione eseguita: menu/snapshot pre-azione stale.
            self._invalidate_ui_cache()
            return result
        except AgentError as exc:
            kind = self._uia_error_kind(exc)
            if kind != "stale_reference" or \
                    (exc.details or {}).get("ambiguous_action"):
                if is_start and kind in {
                        "not_found", "no_pattern",
                        "physical_not_armed"} and not (
                        exc.details or {}).get("ambiguous_action"):
                    fallback = self._start_semantic_fallback(
                        name, role, automation_id, expand_only,
                        expected_bounds, start_before, exc)
                    if fallback is not None:
                        if taskbar_raise is not None:
                            fallback["taskbar_raise"] = taskbar_raise
                        return fallback
                self._invalidate_ui_cache()
                raise
            first_error = exc
        except Exception as exc:  # UIAError del client
            kind = self._uia_error_kind(exc)
            ambiguous = bool(getattr(exc, "ambiguous_action", False))
            stale_identity = bool(element_id or native_handle) and \
                kind in {"not_found", "stale_reference"}
            if ambiguous or not (kind == "stale_reference"
                                 or stale_identity):
                if is_start and not ambiguous and kind in {
                        "not_found", "no_pattern",
                        "physical_not_armed"}:
                    fallback = self._start_semantic_fallback(
                        name, role, automation_id, expand_only,
                        expected_bounds, start_before, exc)
                    if fallback is not None:
                        if taskbar_raise is not None:
                            fallback["taskbar_raise"] = taskbar_raise
                        return fallback
                self._invalidate_ui_cache()
                status = {"not_found": 404, "stale_reference": 404,
                          "ambiguous": 409, "not_enabled": 409,
                          "no_pattern": 409, "timeout": 408,
                          "physical_not_armed": 403,
                          "unavailable": 503, "transport": 503}.get(
                              kind, getattr(exc, "status", 409))
                raise AgentError(str(exc), status, details={
                    "kind": kind, "ambiguous_action": ambiguous,
                    "candidates": list(getattr(exc, "candidates", [])
                                       or [])[:20],
                    "retried": False}) from exc
            first_error = exc
        # Errore stale prima dell'azione: per Start verifica che il
        # toggle non sia comunque avvenuto.
        if is_start and start_before is not None:
            time.sleep(0.25)
            start_after = self._start_open_now()
            if start_after is not None and start_after != start_before:
                self._invalidate_ui_cache()
                return {"invoked": True, "acted": True, "name": name,
                        "role": role, "method": "stale-reference-toggled",
                        "verified": True, "is_start": True,
                        "start_open_before": start_before,
                        "start_open_after": start_after,
                        "retried": False,
                        "first_error_kind": "stale_reference",
                        "note": ("errore stale ma Start ha cambiato "
                                 "stato: nessun retry, niente doppio "
                                 "toggle")}
        if not (name or automation_id):
            raise AgentError(
                "Riferimento controllo obsoleto (stale_reference) e "
                "nessun nome/automation_id per ritentare: riscansiona "
                "l'albero UI", 404,
                details={"kind": "stale_reference",
                         "ambiguous_action": False, "retried": False,
                         "retryable": False}) from first_error
        # Retry vincolato: un omonimo in altra source/bounds non
        # deve essere invocato al posto del controllo stale.
        if source or expected_bounds:
            try:
                candidate = self._find_semantic_element(
                    name, role, automation_id, "", 0, force=True)
            except AgentError:
                candidate = None
            ok = candidate is not None
            if ok and source and str(candidate.get("source") or "") \
                    not in {source, ""}:
                ok = False
            if ok and expected_bounds:
                try:
                    dx = abs(int(candidate.get("x") or 0) -
                             int(expected_bounds.get("x") or 0))
                    dy = abs(int(candidate.get("y") or 0) -
                             int(expected_bounds.get("y") or 0))
                    ok = dx <= 80 and dy <= 80
                except Exception:
                    ok = False
            if not ok:
                raise AgentError(
                    "Riferimento controllo obsoleto (stale_reference): "
                    "nessun candidato fresco nella stessa source/bounds",
                    404, details={"kind": "stale_reference",
                                  "ambiguous_action": False,
                                  "retried": False,
                                  "mouse_used": False}) from first_error
        self._invalidate_ui_cache()
        time.sleep(0.15)
        try:
            result = self._semantic_invoke_once(
                name, role, automation_id, "", 0,
                expand_only=expand_only, allow_physical=allow_physical,
                source=source, expected_bounds=expected_bounds)
        except AgentError:
            raise
        except Exception as exc:
            kind = self._uia_error_kind(exc)
            raise AgentError(str(exc), 404 if kind in {
                "not_found", "stale_reference"} else 409, details={
                    "kind": kind,
                    "ambiguous_action": bool(
                        getattr(exc, "ambiguous_action", False)),
                    "candidates": list(getattr(exc, "candidates", [])
                                       or [])[:20],
                    "retried": True,
                    "first_error_kind": "stale_reference"}) from exc
        if isinstance(result, dict):
            result = self._normalize_semantic_result(result)
            if taskbar_raise is not None:
                result["taskbar_raise"] = taskbar_raise
            result["retried"] = True
            result["retry_reason"] = "stale_reference"
            result["first_error"] = str(first_error)[:300]
            if is_start:
                result.setdefault("start_open_before", start_before)
        self._invalidate_ui_cache()
        return result

    @staticmethod
    def _normalize_semantic_result(result: dict[str, Any]) -> dict[str, Any]:
        result = dict(result or {})
        method = str(result.get("method") or "").lower()
        coordinate = any(marker in method for marker in (
            "coordinate", "hover-move", "click-at", "physical"))
        if "mouse_used" not in result:
            result["mouse_used"] = coordinate
        if coordinate:
            result["mouse_used"] = True
            result.setdefault("mouse_restored", False)
            result["input_mode"] = "physical-sendinput"
        else:
            result.setdefault("input_mode", "semantic-uia")
        result.setdefault("keyboard_used", False)
        if not isinstance(result.get("verified"), bool):
            result["verified"] = bool(result.get("acted") or
                                      result.get("invoked") or
                                      result.get("hovered") or
                                      result.get("expanded"))
        return result


    def _activate_semantic_window(self, native_handle):
        """Attivazione hwnd verificata se disponibile (ShellMixin)."""
        activate = getattr(self, "_activate_window_hwnd", None)
        if not callable(activate) or not int(native_handle or 0):
            return None
        try:
            return activate(int(native_handle), timeout=1.8)
        except Exception as exc:
            return {"verified": False, "abort_reason": "activation_error",
                    "error": f"{type(exc).__name__}: {exc}"}

    def _semantic_select_field_targeted(self, payload):
        """Scoperta campo in UNA finestra hwnd, senza scan globale.

        v53: con native_handle esplicito non si chiama ui_tree():
        stale-cache/budget:shell dello scan globale non deve
        nascondere il campo Blocco note. window_fields usa
        AutomationElement.FromHandle + discendenti; selezione solo
        univoca, editabile Value, non password/read-only/self/chat.
        Ritorna None solo se il client non espone window_fields
        (fake/legacy): il chiamante ricade sullo scan globale.
        """
        pinned = int(payload.get("native_handle") or 0)
        client = getattr(self, "uia_client", None)
        window_fields = getattr(client, "window_fields", None)
        if not pinned or not callable(window_fields):
            return None
        query = str(payload.get("query") or payload.get("name") or "")
        role = str(payload.get("role") or "")
        editable_roles = {"Edit", "Document", "ComboBox", "Custom"}
        foreground_before = self._semantic_foreground_identity()
        try:
            discovered = window_fields(pinned)
        except Exception as exc:
            kind = str(getattr(exc, "kind", "") or "not_found")
            raise AgentError(
                f"Scoperta campo targeted hwnd {pinned} fallita: {exc}",
                404 if kind in ("not_found", "stale_reference") else 409,
                details={"kind": kind, "mouse_used": False,
                         "keyboard_used": False, "candidates": [],
                         "target": target_identity(native_handle=pinned),
                         "foreground_before": foreground_before,
                         "foreground_after": foreground_before,
                         "abort_reason": kind, "typed_chars": 0,
                         "discovery": "uia-from-handle"}) from exc
        process_name = str(discovered.get("process_name") or "")
        window_title = str(discovered.get("window_title")
                           or discovered.get("title") or "")
        target = target_identity(native_handle=pinned,
                                 process_name=process_name,
                                 title=window_title)
        forbidden = forbidden_input_reason(target)
        if forbidden or "muse//control" in window_title.lower():
            raise AgentError(
                "Finestra targeted vietata per campo UIA "
                f"({forbidden or 'foreground_is_control'}): "
                "mai Brave/chat/MUSE//CONTROL", 403,
                details={"kind": "forbidden_target",
                         "mouse_used": False, "keyboard_used": False,
                         "target": target,
                         "foreground_before": foreground_before,
                         "foreground_after": foreground_before,
                         "abort_reason": forbidden or "foreground_is_control",
                         "typed_chars": 0,
                         "discovery": "uia-from-handle"})
        matches = []
        for item in discovered.get("fields") or []:
            if not isinstance(item, dict):
                continue
            item_role = str(item.get("role") or "")
            if payload.get("editable_only", True) and \
                    item_role not in editable_roles:
                continue
            if role and item_role.lower() != role.lower():
                patterns0 = [str(x) for x in (item.get("patterns") or [])]
                if not (role in editable_roles
                        and item_role in editable_roles
                        and ("Value" in patterns0 or item.get("editable"))):
                    continue
            if payload.get("element_id") and str(
                    item.get("element_id") or item.get("id") or "") != \
                    str(payload["element_id"]):
                continue
            if payload.get("automation_id") and str(
                    item.get("automation_id") or "") != \
                    str(payload["automation_id"]):
                continue
            label = self._semantic_label(
                item.get("display_name") or item.get("name"))
            if query and self._semantic_label(query) not in label:
                continue
            if item.get("password") or item.get("read_only"):
                continue
            if item_role == "Custom" and str(
                    item.get("name") or "").strip().lower() in {
                    "rebar band", "taskbar", "barra delle applicazioni"}:
                continue
            patterns = [str(x) for x in (item.get("patterns") or [])]
            proven = bool(item.get("set_value_capable")
                          or item.get("editable")
                          or "Value" in patterns)
            if not proven:
                continue
            matches.append(dict(item, _proven_editable=True))
        # Duplicati stessa identita'/bounds: uno solo.
        dedup = getattr(self, "_dedup_semantic_elements", None)
        if callable(dedup) and len(matches) > 1:
            matches, _removed = dedup(matches)
        candidates = [{
            "name": m.get("name"), "role": m.get("role"),
            "automation_id": m.get("automation_id"),
            "element_id": m.get("element_id") or m.get("id"),
            "native_handle": pinned,
            "owner_native_handle": pinned,
            "source": "target-window",
            "bounds": m.get("bounds") or {
                "x": m.get("x"), "y": m.get("y"),
                "width": m.get("width"), "height": m.get("height")},
            "patterns": m.get("patterns") or [],
            "patterns_known": True, "editable_unknown": False,
            "proven_editable": True, "set_value_capable": True,
            "text_only": False, "target": target,
            "discovery": "uia-from-handle",
        } for m in matches[:20]]
        if not matches:
            raise AgentError(
                f"Nessun campo UIA editabile nella finestra hwnd "
                f"{pinned} ({window_title or process_name or 'target'}): "
                "scoperta targeted FromHandle, scan globale non usato. "
                "Nessun clic eseguito.", 404,
                details={"kind": "not_found", "mouse_used": False,
                         "keyboard_used": False, "candidates": [],
                         "target": target,
                         "foreground_before": foreground_before,
                         "foreground_after": foreground_before,
                         "abort_reason": "not_found", "typed_chars": 0,
                         "discovery": "uia-from-handle",
                         "fields_total": len(
                             discovered.get("fields") or [])})
        if len(matches) > 1:
            raise AgentError(
                f"Campo UIA ambiguo nella finestra hwnd {pinned}: "
                f"{len(matches)} candidati targeted, specifica "
                "name/automation_id/element_id. Nessun clic eseguito.",
                409, details={"kind": "ambiguous", "mouse_used": False,
                              "keyboard_used": False, "target": target,
                              "foreground_before": foreground_before,
                              "foreground_after": foreground_before,
                              "abort_reason": "ambiguous",
                              "typed_chars": 0,
                              "candidates": candidates,
                              "discovery": "uia-from-handle"})
        identity = candidates[0]
        # Resolve targeted reale (FromHandle), non claim da elenco.
        resolve = getattr(client, "resolve", None)
        if callable(resolve):
            try:
                resolved = resolve(
                    name=str(identity.get("name") or ""),
                    role=str(identity.get("role") or ""),
                    automation_id=str(
                        identity.get("automation_id") or ""),
                    element_id=str(identity.get("element_id") or ""),
                    native_handle=pinned, source="target-window",
                    expected_bounds=identity.get("bounds"),
                    targeted_window=True)
            except TypeError:
                resolved = resolve(
                    name=str(identity.get("name") or ""),
                    role=str(identity.get("role") or ""),
                    automation_id=str(
                        identity.get("automation_id") or ""),
                    element_id=str(identity.get("element_id") or ""),
                    native_handle=pinned, source="target-window",
                    expected_bounds=identity.get("bounds"))
            except Exception as exc:
                kind = str(getattr(exc, "kind", "") or "not_found")
                raise AgentError(
                    f"Campo targeted non risolto, nessuna selezione: {exc}",
                    404 if kind == "not_found" else 422,
                    details={"kind": kind, "mouse_used": False,
                             "keyboard_used": False,
                             "candidates": candidates,
                             "discovery": "uia-from-handle"}) from exc
            if not resolved.get("resolved") or \
                    not resolved.get("verified") or \
                    not resolved.get("set_value_capable"):
                raise AgentError(
                    "Campo targeted risolto ma non scrivibile/verificato: "
                    "selezione rifiutata", 422,
                    details={"kind": "not_editable", "mouse_used": False,
                             "keyboard_used": False,
                             "candidates": candidates,
                             "discovery": "uia-from-handle"})
        return {"selected": True, "resolved": True,
                "resolve_method": "uia-from-handle",
                "discovery": "uia-from-handle",
                "targeted_window": True,
                "identity": identity, **identity, "verified": True,
                "mouse_used": False, "keyboard_used": False,
                "focus_used": False, "input_mode": "semantic-uia",
                "foreground_before": foreground_before,
                "foreground_after": foreground_before,
                "abort_reason": "", "typed_chars": 0,
                "expires_in_seconds": 120,
                "note": "selezione targeted hwnd senza scan globale/clic"}

    def semantic_select_field(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Seleziona un campo UIA via API: nessun clic/focus/mouse."""
        query = str(payload.get("query") or payload.get("name") or "")
        role = str(payload.get("role") or "")
        editable_roles = {"Edit", "Document", "ComboBox", "Custom"}
        if int(payload.get("native_handle") or 0):
            targeted = self._semantic_select_field_targeted(payload)
            if targeted is not None:
                return targeted
        tree = self.ui_tree(force=bool(payload.get("force")))
        elements = [e for e in (tree.get("elements") or [])
                    if isinstance(e, dict)]
        # v45 selezione auto: solo univoca, editabile, non-self.
        pinned = int(payload.get("native_handle") or 0)
        control_handles = {
            int(w.get("native_handle") or 0)
            for w in (tree.get("windows") or [])
            if isinstance(w, dict) and (
                w.get("is_control_window")
                or w.get("is_control_browser")
                or "muse//control" in str(
                    w.get("title") or w.get("name") or "").lower())}
        control_handles.discard(0)
        foreground_window = next(
            (w for w in (tree.get("windows") or [])
             if isinstance(w, dict) and w.get("foreground")), None)
        foreground_before = target_identity(foreground_window)
        # Auto-selezione mai in Brave/chat/controllo foreground:
        # the field could be the chat the user is typing in.
        foreground_forbidden = bool(
            tree.get("foreground_is_control")
            or forbidden_input_reason(foreground_before))
        matches = []
        for item in elements:
            item_role = str(item.get("role") or "")
            if payload.get("editable_only", True) and item_role not in editable_roles:
                continue
            if role and item_role.lower() != role.lower():
                # Edit riclassificato Document/ComboBox/Custom con
                # Value provato e' lo stesso campo; altro ruolo no.
                patterns0 = [str(p) for p in (item.get("patterns") or [])]
                if not (role in editable_roles
                        and item_role in editable_roles
                        and ("Value" in patterns0
                             or item.get("editable"))):
                    continue
            if payload.get("element_id") and str(item.get("id") or "") != str(payload["element_id"]):
                continue
            if payload.get("automation_id") and str(item.get("automation_id") or "") != str(payload["automation_id"]):
                continue
            if payload.get("native_handle") and int(item.get("native_handle") or 0) != int(payload["native_handle"]):
                continue
            if payload.get("source") and str(item.get("source") or "") != str(payload["source"]):
                continue
            label = self._semantic_label(item.get("display_name") or item.get("name"))
            if query and self._semantic_label(query) not in label:
                continue
            if item.get("password"):
                continue
            handle = int(item.get("native_handle") or 0)
            if not (pinned and handle == pinned):
                if item.get("is_control_window") or \
                        item.get("is_control_browser"):
                    continue
                if handle and handle in control_handles:
                    continue
                if any("muse//control" in str(
                        item.get(key) or "").lower()
                        for key in ("name", "display_name",
                                    "help_text", "title")):
                    continue
                if foreground_forbidden and str(
                        item.get("source") or "") in (
                        "foreground", "focused", "window"):
                    continue
                if forbidden_input_reason(target_identity(
                        native_handle=handle,
                        process_name=item.get("process_name"),
                        title=item.get("window_title")
                        or item.get("title"))):
                    continue
            if item_role == "Custom" and str(
                    item.get("name") or "").strip().lower() in {
                    "rebar band", "taskbar", "barra delle applicazioni"}:
                continue
            patterns = [str(p) for p in (item.get("patterns") or [])]
            if item.get("read_only"):
                continue
            # TextPattern è sola lettura: proven solo Value/editable.
            proven_editable = bool(
                item.get("editable") or "Value" in patterns)
            if item_role == "Custom" and not proven_editable:
                continue
            if item_role in {"Edit", "Document", "ComboBox"} and (
                    patterns and not proven_editable
                    and item.get("patterns_known") is not False
                    and not item.get("editable_unknown")):
                continue
            item = dict(item)
            item["_proven_editable"] = proven_editable
            if not proven_editable:
                item["editable_unknown"] = True
            matches.append(item)
        # Duplicati stessa identita' (voce 1/2-2/2, prefissi ruolo)
        # non sono ambiguita': dedup prima del conteggio univoco.
        dedup = getattr(self, "_dedup_semantic_elements", None)
        if callable(dedup) and len(matches) > 1:
            matches, _removed = dedup(matches)
        proven = [m for m in matches if m.get("_proven_editable")]
        if proven and len(proven) < len(matches):
            matches = proven
        candidates = [{
            "name": m.get("name"), "role": m.get("role"),
            "automation_id": m.get("automation_id"),
            "element_id": m.get("id"),
            "native_handle": m.get("native_handle"),
            "source": m.get("source"),
            "bounds": {"x": m.get("x"), "y": m.get("y"),
                       "width": m.get("width"), "height": m.get("height")},
            "patterns": m.get("patterns") or [],
            "patterns_known": m.get("patterns_known"),
            "editable_unknown": bool(m.get("editable_unknown")),
            "proven_editable": bool(m.get("_proven_editable")),
            "set_value_capable": bool(
                "Value" in (m.get("patterns") or [])
                or m.get("editable")),
            "text_only": bool(
                "Text" in (m.get("patterns") or [])
                and "Value" not in (m.get("patterns") or [])),
            "target": target_identity(
                native_handle=m.get("native_handle"),
                process_name=m.get("process_name"),
                title=m.get("window_title") or m.get("title")),
        } for m in matches[:20]]
        if not matches:
            raise AgentError(
                "Nessun campo UIA editabile trovato via API: scan "
                f"{tree.get('shown', 0)}/{tree.get('total', 0)}, "
                f"source={tree.get('source')}, errore={tree.get('error') or 'nessuno'}. "
                "Nessun clic eseguito.", 404,
                details={"kind": "not_found", "mouse_used": False,
                         "keyboard_used": False, "candidates": [],
                         "target": target_identity(),
                         "foreground_before": foreground_before,
                         "foreground_after": foreground_before,
                         "abort_reason": "not_found", "typed_chars": 0,
                         "ui_error_full": tree.get("error_full"),
                         "ui_attempts": tree.get("attempts")})
        if len(matches) > 1:
            raise AgentError(
                f"Campo UIA ambiguo: {len(matches)} candidati, specifica "
                "element_id/automation_id/bounds. Nessun clic eseguito.",
                409, details={"kind": "ambiguous", "mouse_used": False,
                              "keyboard_used": False,
                              "target": target_identity(),
                              "foreground_before": foreground_before,
                              "foreground_after": foreground_before,
                              "abort_reason": "ambiguous",
                              "typed_chars": 0,
                              "candidates": candidates})
        item = matches[0]
        identity = candidates[0]
        # v47 claim solo dopo resolve worker reale: snapshot da solo
        # non prova SearchTextBox (v46 not_found + claim stale).
        resolve = getattr(self.uia_client, "resolve", None)
        if not callable(resolve):
            raise AgentError(
                "Resolve UIA non disponibile: campo non selezionato", 503,
                details={"kind": "unavailable", "mouse_used": False,
                         "keyboard_used": False})
        try:
            resolved = resolve(
                name=str(item.get("name") or item.get("display_name") or ""),
                role=str(item.get("role") or ""),
                automation_id=str(item.get("automation_id") or ""),
                element_id=str(item.get("id") or item.get("element_id") or ""),
                native_handle=safe_int(item.get("native_handle")),
                source=str(item.get("source") or ""),
                expected_bounds={
                    "x": safe_int(item.get("x")), "y": safe_int(item.get("y")),
                    "width": safe_int(item.get("width")),
                    "height": safe_int(item.get("height"))},
                targeted_window=bool(
                    safe_int(item.get("native_handle"))))
        except Exception as exc:
            kind = str(getattr(exc, "kind", "") or "not_found")
            raise AgentError(
                f"Campo non risolto, nessuna selezione: {exc}",
                404 if kind == "not_found" else 422,
                details={"kind": kind, "mouse_used": False,
                         "keyboard_used": False,
                         "candidates": candidates}) from exc
        if not resolved.get("resolved") or not resolved.get("verified"):
            raise AgentError(
                "Campo non risolto, nessuna selezione", 404,
                details={"kind": "not_found", "mouse_used": False,
                         "keyboard_used": False})
        if not resolved.get("set_value_capable"):
            raise AgentError(
                "Campo risolto ma senza ValuePattern scrivibile: "
                "selezione rifiutata", 422,
                details={"kind": "not_editable", "mouse_used": False,
                         "keyboard_used": False})
        return {"selected": True, "resolved": True,
                "resolve_method": "uia-resolve",
                "identity": identity,
                **identity, "verified": True, "mouse_used": False,
                "foreground_before": foreground_before,
                "foreground_after": foreground_before,
                "abort_reason": "", "typed_chars": 0,
                "keyboard_used": False, "focus_used": False,
                "input_mode": "semantic-uia",
                "scan_seq": tree.get("scan_seq") or tree.get("seq"),
                "expires_in_seconds": 120,
                "note": "selezione API senza clic/focus/mouse utente"}

    def semantic_context_menu(self, payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("x") is not None and payload.get("y") is not None:
            return self.context_menu(
                int(payload["x"]), int(payload["y"]),
                str(payload.get("monitor", self.config.monitor)),
                allow_physical=self._physical_allowed(payload))
        if any(payload.get(k) for k in ("name", "automation_id",
                                        "element_id", "native_handle")):
            result = self.semantic_expand(
                str(payload.get("name", "")), str(payload.get("role", "")),
                str(payload.get("automation_id", "")),
                element_id=str(payload.get("element_id", "") or ""),
                native_handle=int(payload.get("native_handle") or 0),
                source=str(payload.get("source", "") or ""),
                expected_bounds=(payload.get("bounds")
                                 if isinstance(payload.get("bounds"), dict)
                                 else None),
                allow_physical=self._physical_allowed(payload))
            result.setdefault("target", target_identity(
                native_handle=payload.get("native_handle")))
            result.setdefault("foreground_before", target_identity())
            result.setdefault("foreground_after", target_identity())
            result.setdefault("abort_reason", "")
            result.setdefault("typed_chars", 0)
            return {**result, "context_menu": bool(result.get("expanded")),
                    "mouse_used": bool(result.get("mouse_used")),
                    "input_mode": result.get("input_mode", "semantic-uia")}
        self._invalidate_ui_cache()
        error = AgentError(
            "Menu contestuale workspace: seleziona un controllo/campo "
            "oppure dichiara coordinate e arma Input fisico. Mouse "
            "utente non spostato.", 409)
        error.kind = "physical_not_armed"  # type: ignore[attr-defined]
        error.details = {"kind": "physical_not_armed", "mouse_used": False, "keyboard_used": False,
                         "target": target_identity(),
                         "foreground_before": target_identity(),
                         "foreground_after": target_identity(),
                         "abort_reason": "physical_not_armed",
                         "typed_chars": 0}
        raise error

    @staticmethod
    def _identity_from(value):
        if isinstance(value, dict):
            return target_identity(value)
        if isinstance(value, int) and value:
            return target_identity(native_handle=value)
        return target_identity()

    @classmethod
    def _normalize_set_value_result(cls, result, text="", target=None,
                                    foreground_before=None,
                                    foreground_after=None):
        result = dict(result or {})
        result.setdefault("acted", True)
        result.setdefault("mouse_used", False)
        # Default sicuro: SetValue UIA, mai fallback type/tastiera.
        result["keyboard_used"] = False
        result.setdefault("input_mode", "semantic-uia")
        # v45 contratto: target/foreground_before/after identity,
        # abort_reason, typed_chars; foreground_changed separato
        # da verified (valore riletto = verified anche se cambiato).
        result["target"] = target_identity(
            target if target is not None else result.get("target"))
        before = cls._identity_from(foreground_before)
        if not before["native_handle"]:
            before = cls._identity_from(result.get("foreground_before"))
        after = cls._identity_from(foreground_after)
        if not after["native_handle"]:
            after = cls._identity_from(result.get("foreground_after"))
        result["foreground_before"] = before
        result["foreground_after"] = after
        if "foreground_changed" not in result:
            result["foreground_changed"] = bool(
                before["native_handle"] and after["native_handle"]
                and before["native_handle"] != after["native_handle"])
        if result.get("value_verified"):
            result["verified"] = True
        result.setdefault("abort_reason", "")
        result["typed_chars"] = len(text) if result.get(
            "verified") else int(result.get("typed_chars") or 0)
        result.setdefault("chars", len(text))
        result.setdefault("text_length", len(text))
        return result

    def _semantic_foreground_identity(self):
        probe = getattr(self, "_foreground_identity", None)
        if callable(probe):
            try:
                return target_identity(probe())
            except Exception:
                pass
        handle = 0
        if platform.system() == "Windows":
            try:
                handle = int(
                    ctypes.windll.user32.GetForegroundWindow() or 0)
            except Exception:
                handle = 0
        return target_identity(native_handle=handle or None)

    def _semantic_pattern_action(self, name, role, automation_id,
                                 element_id, native_handle, mode, text="",
                                 source="", expected_bounds=None):
        """UIA senza mouse utente: Value.SetValue / SetFocus esatti.

        Worker UIA persistente (stesso resolver invoke: element_id,
        handle, source, bounds, ambiguita' rifiutata). Fallback
        PowerShell solo senza client e con gli stessi vincoli: mai
        primo omonimo da root desktop. Password/read-only rifiutati;
        niente fallback tastiera/clipboard silenzioso.
        """
        self._require_input()
        if platform.system() != "Windows":
            raise AgentError(
                "Azione semantica UIA disponibile solo su Windows", 501,
                details={"kind": "unavailable", "mouse_used": False})
        if len(text) > 20000:
            raise AgentError("Testo semantico oltre 20000 caratteri")
        foreground_before = self._semantic_foreground_identity()
        selected_identity = {}
        # v53 hwnd esplicito senza identita' campo completa:
        # scoperta targeted FromHandle nella sola finestra (mai
        # elenco scan globale stale/budget:shell). Campo unico
        # editabile o rifiuto ambiguo/not_found dichiarato.
        if int(native_handle or 0) and not element_id and \
                not automation_id and (
                    not str(name or "").strip()
                    or str(role or "") not in {
                        "Edit", "Document", "ComboBox", "Custom"}):
            selected = self.semantic_select_field({
                "name": name, "role": role,
                "native_handle": int(native_handle),
                "editable_only": True})
            identity = selected["identity"]
            selected_identity = identity
            name = str(identity.get("name") or name)
            role = str(identity.get("role") or role)
            automation_id = str(identity.get("automation_id") or "")
            element_id = str(identity.get("element_id") or "")
            source = str(identity.get("source") or "target-window")
            expected_bounds = identity.get("bounds") or expected_bounds
        if mode == "set_value" and str(role or "") not in {
                "Edit", "Document", "ComboBox", "Custom"}:
            raise AgentError(
                "SetValue richiede un campo Edit selezionato "
                f"(ruolo ricevuto: {role or 'vuoto'})", 409,
                details={"kind": "no_pattern", "mouse_used": False})
        if not (element_id or native_handle or automation_id):
            if not str(name or "").strip():
                # Mai auto-selezione generica (potrebbe essere la
                # chat foreground): identita' esatta obbligatoria.
                raise AgentError(
                    "SetValue senza identita' campo esplicita: "
                    "specifica name/automation_id/element_id/"
                    "native_handle. Nessun fallback type.", 409,
                    details={"kind": "target_identity_missing",
                             "mouse_used": False,
                             "keyboard_used": False,
                             "target": target_identity(),
                             "foreground_before": foreground_before,
                             "foreground_after": foreground_before,
                             "abort_reason": "target_identity_missing",
                             "typed_chars": 0})
            selected = self.semantic_select_field({
                "name": name, "role": role, "force": False})
            identity = selected["identity"]
            selected_identity = identity
            name = str(identity.get("name") or name)
            role = str(identity.get("role") or role)
            automation_id = str(identity.get("automation_id") or "")
            element_id = str(identity.get("element_id") or "")
            native_handle = int(identity.get("native_handle") or 0)
            source = str(identity.get("source") or source)
            expected_bounds = identity.get("bounds") or expected_bounds
        target = target_identity(
            selected_identity.get("target")
            if isinstance(selected_identity, dict) else None,
            native_handle=int(native_handle or 0) or None)
        # Attivazione finestra target verificata prima del pattern:
        # foreground lock non deve lasciare Brave davanti mentre
        # SetFocus/SetValue agiscono sul campo hwnd esplicito.
        activation = self._activate_semantic_window(native_handle) \
            if int(native_handle or 0) else None
        client = getattr(self, "uia_client", None)
        method = getattr(client, "set_value" if mode == "set_value"
                         else "focus", None)
        if callable(method):
            try:
                kwargs = {"element_id": element_id,
                          "native_handle": int(native_handle or 0),
                          "source": str(source or ""),
                          "expected_bounds": expected_bounds,
                          "targeted_window": bool(
                              int(native_handle or 0))}
                if mode == "set_value":
                    result = method(name, role, automation_id,
                                    text=text, **kwargs)
                else:
                    result = method(name, role, automation_id, **kwargs)
            except AgentError:
                raise
            except Exception as exc:
                kind = self._uia_error_kind(exc)
                details = getattr(exc, "details", {}) or {}
                if mode == "set_value" and (
                        details.get("value_verified")
                        or getattr(exc, "value_verified", False)):
                    # Verify non fallisce solo per foreground changed
                    # se il valore e' stato verificato.
                    self._invalidate_ui_cache()
                    return self._normalize_set_value_result({
                        "acted": True, "method": "set-value",
                        "verified": True, "value_verified": True,
                        "foreground_changed": bool(
                            details.get("foreground_changed", True)),
                        "name": name, "role": role}, text,
                        target=target,
                        foreground_before=details.get(
                            "foreground_before", foreground_before),
                        foreground_after=details.get(
                            "foreground_after",
                            self._semantic_foreground_identity()))
                if kind in ("not_found", "stale_reference") and element_id:
                    # v44 retry unico: runtime-id ruotato, re-select
                    # forzato e retry solo con aid/source coerenti.
                    try:
                        selected = self.semantic_select_field({
                            "name": name, "role": role, "force": True,
                            "native_handle": int(native_handle or 0)})
                        ident = selected["identity"]
                        if automation_id and ident.get("automation_id") and \
                                str(ident["automation_id"]).lower() != \
                                str(automation_id).lower():
                            raise exc
                        kwargs2 = dict(kwargs)
                        kwargs2["element_id"] = str(
                            ident.get("element_id") or "")
                        kwargs2["source"] = str(
                            ident.get("source") or source)
                        kwargs2["expected_bounds"] = (
                            ident.get("bounds") or expected_bounds)
                        if mode == "set_value":
                            result = method(name, role, automation_id,
                                            text=text, **kwargs2)
                        else:
                            result = method(name, role, automation_id,
                                            **kwargs2)
                        self._invalidate_ui_cache()
                        result = dict(result or {})
                        result.setdefault("acted", True)
                        result.setdefault("mouse_used", False)
                        result.setdefault("keyboard_used", False)
                        if mode == "set_value":
                            result = self._normalize_set_value_result(
                                result, text, target=target,
                                foreground_before=foreground_before,
                                foreground_after=result.get(
                                    "foreground_after")
                                    or self._semantic_foreground_identity())
                        result["retried_stale"] = True
                        result["activation"] = activation
                        result["targeted_window"] = bool(
                            int(native_handle or 0))
                        return result
                    except Exception:
                        pass
                status = {"not_found": 404, "stale_reference": 404,
                          "ambiguous": 409, "not_enabled": 409,
                          "no_pattern": 409, "password": 409,
                          "read_only": 409, "verify_failed": 409,
                          "timeout": 408, "unavailable": 503,
                          "transport": 503}.get(
                              kind, getattr(exc, "status", 409))
                raise AgentError(str(exc), status, details={
                    "kind": kind, "mouse_used": False,
                    "keyboard_used": False, "target": target,
                    "foreground_before": foreground_before,
                    "foreground_after":
                        self._semantic_foreground_identity(),
                    "abort_reason": kind, "typed_chars": 0,
                    "ambiguous_action": bool(getattr(
                        exc, "ambiguous_action", False)),
                    "candidates": list(getattr(
                        exc, "candidates", []) or [])[:20]}) from exc
            self._invalidate_ui_cache()
            result = dict(result or {})
            result.setdefault("acted", True)
            result.setdefault("mouse_used", False)
            result.setdefault("keyboard_used", False)
            result.setdefault("focus_used", mode == "focus")
            result.setdefault("input_mode", "semantic-uia")
            if mode == "set_value":
                result = self._normalize_set_value_result(
                    result, text, target=target,
                    foreground_before=foreground_before,
                    foreground_after=result.get("foreground_after")
                    or self._semantic_foreground_identity())
            result["activation"] = activation
            result["targeted_window"] = bool(int(native_handle or 0))
            if selected_identity:
                result["discovery"] = selected_identity.get(
                    "discovery") or "uia-from-handle"
            if mode != "set_value":
                result.setdefault("target", target)
                result.setdefault("foreground_before", foreground_before)
                result.setdefault(
                    "foreground_after",
                    self._semantic_foreground_identity())
                result.setdefault("abort_reason", "")
                result.setdefault("typed_chars", 0)
            return result
        env = child_env()
        bounds = expected_bounds if isinstance(expected_bounds, dict) else {}
        env.update({"MUSE_CONTROL_UI_NAME": name,
                    "MUSE_CONTROL_UI_ROLE": role,
                    "MUSE_CONTROL_UI_AUTOMATION_ID": automation_id,
                    "MUSE_CONTROL_UI_ELEMENT_ID": str(element_id or ""),
                    "MUSE_CONTROL_UI_HANDLE": str(int(native_handle or 0)),
                    "MUSE_CONTROL_UI_SOURCE": str(source or ""),
                    "MUSE_CONTROL_UI_MODE": mode,
                    "MUSE_CONTROL_UI_TEXT": text,
                    "MUSE_CONTROL_UI_X": str(bounds.get("x", "")),
                    "MUSE_CONTROL_UI_Y": str(bounds.get("y", "")),
                    "MUSE_CONTROL_UI_W": str(bounds.get("width", "")),
                    "MUSE_CONTROL_UI_H": str(bounds.get("height", ""))})
        script = r"""
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$name=$env:MUSE_CONTROL_UI_NAME; $role=$env:MUSE_CONTROL_UI_ROLE
$aid=$env:MUSE_CONTROL_UI_AUTOMATION_ID; $mode=$env:MUSE_CONTROL_UI_MODE
$text=$env:MUSE_CONTROL_UI_TEXT; $elementId=$env:MUSE_CONTROL_UI_ELEMENT_ID
$handle=[int64]$env:MUSE_CONTROL_UI_HANDLE
$root=[System.Windows.Automation.AutomationElement]::RootElement
$walker=[System.Windows.Automation.TreeWalker]::RawViewWalker
function Get-Rid($el) {
  try { return (($el.GetRuntimeId() | ForEach-Object { [string]$_ }) -join '.') }
  catch { return '' }
}
function Test-Ancestor($el) {
  if ($handle -le 0) { return $true }
  $cur=$el
  for ($i=0; $i -lt 40 -and $null -ne $cur; $i++) {
    try {
      if ([int64]$cur.Current.NativeWindowHandle -eq $handle) { return $true }
      $cur=$walker.GetParent($cur)
    } catch { return $false }
  }
  return $false
}
$conditions=@()
if ($aid) { $conditions += New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::AutomationIdProperty,$aid) }
if ($name -and -not $aid -and -not $elementId) { $conditions += New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty,$name) }
if ($handle -gt 0 -and $conditions.Count -eq 0 -and -not $elementId) {
  $editable=@()
  foreach ($editableRole in @([System.Windows.Automation.ControlType]::Edit,[System.Windows.Automation.ControlType]::Document,[System.Windows.Automation.ControlType]::ComboBox,[System.Windows.Automation.ControlType]::Custom)) {
    $editable += New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty,$editableRole)
  }
  $conditions += New-Object System.Windows.Automation.OrCondition([System.Windows.Automation.Condition[]]$editable)
}
if ($conditions.Count -eq 0 -and -not $elementId) { throw 'stale_reference|Identita campo mancante' }
$condition=if ($conditions.Count -eq 0) { [System.Windows.Automation.Condition]::TrueCondition } elseif ($conditions.Count -eq 1) { $conditions[0] } else { New-Object System.Windows.Automation.AndCondition([System.Windows.Automation.Condition[]]$conditions) }
# Scope top-level, mai FindAll root desktop; Brave controllo escluso
# salvo handle pinnato.
$matches=New-Object System.Collections.ArrayList
$seen=@{}
$tops = if ($handle -gt 0) {
  # v53 targeted fallback: solo finestra hwnd via FromHandle.
  @([System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$handle))
} else {
  $root.FindAll([System.Windows.Automation.TreeScope]::Children,[System.Windows.Automation.Condition]::TrueCondition)
}
foreach ($top in $tops) {
  try {
    $topHandle=[int64]$top.Current.NativeWindowHandle
    $topTitle=[string]$top.Current.Name
    if ($topTitle -like '*MUSE//CONTROL*' -and $handle -ne $topHandle) { continue }
    $pool=@($top) + @($top.FindAll([System.Windows.Automation.TreeScope]::Descendants,$condition))
    foreach ($item in $pool) {
      try {
        $cur=$item.Current
        $itemRole=$cur.ControlType.ProgrammaticName.Replace('ControlType.','')
        if ($role -and $itemRole -ne $role -and -not ($role -eq 'Edit' -and $itemRole -in @('Document','ComboBox','Custom'))) { continue }
        if ($name -and $cur.Name -ne $name -and $cur.HelpText -ne $name) { continue }
        if ($aid -and $cur.AutomationId -ne $aid) { continue }
        $rid=Get-Rid $item
        if ($elementId -and $rid -ne $elementId) { continue }
        if (-not (Test-Ancestor $item)) { continue }
        if ($env:MUSE_CONTROL_UI_W) {
          $b=$cur.BoundingRectangle
          $cx=[int]$b.X+[int]($b.Width/2); $cy=[int]$b.Y+[int]($b.Height/2)
          if ($cx -lt [int]$env:MUSE_CONTROL_UI_X-12 -or $cy -lt [int]$env:MUSE_CONTROL_UI_Y-12 -or $cx -gt [int]$env:MUSE_CONTROL_UI_X+[int]$env:MUSE_CONTROL_UI_W+12 -or $cy -gt [int]$env:MUSE_CONTROL_UI_Y+[int]$env:MUSE_CONTROL_UI_H+12) { continue }
        }
        $key=if ($rid) { $rid } else { "$($cur.Name)|$($cur.AutomationId)|$($cur.BoundingRectangle.X),$($cur.BoundingRectangle.Y)" }
        if ($seen.ContainsKey($key)) { continue }
        $seen[$key]=$true; [void]$matches.Add($item)
      } catch { continue }
    }
  } catch { continue }
}
if ($matches.Count -eq 0) { throw "stale_reference|Campo non trovato: $role $name" }
if ($matches.Count -gt 1) { throw "ambiguous|Piu campi corrispondono a $role ${name}: selezione non univoca" }
$target=$matches[0]
if ($target.Current.IsPassword) { throw 'password|Campo password: azione semantica rifiutata' }
if ($mode -eq 'focus') {
  $target.SetFocus(); Start-Sleep -Milliseconds 80
  if ($target.Current.HasKeyboardFocus) { 'focus-verified' } else { 'focus-unverified' }
  exit 0
}
$pattern=$null
if (-not $target.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern,[ref]$pattern)) {
  throw 'no_pattern|ValuePattern non disponibile: nessun fallback mouse/tastiera'
}
if ($pattern.Current.IsReadOnly) { throw 'read_only|Campo in sola lettura' }
$pattern.SetValue($text); Start-Sleep -Milliseconds 80
if ([string]$pattern.Current.Value -cne $text) { throw 'verify_failed|Valore dopo SetValue diverso dal richiesto' }
'set-value'
"""
        ps_foreground_before = None
        try:
            ps_foreground_before = int(
                ctypes.windll.user32.GetForegroundWindow() or 0)
        except Exception:
            ps_foreground_before = None
        completed = subprocess.run(
            _powershell_file_command(script, "semantic-pattern"),
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, env=env,
            check=False)
        if completed.returncode != 0:
            detail = _clean_powershell_error(
                completed.stderr.strip() or completed.stdout.strip())
            kind = detail.split("|", 1)[0].strip().lower() \
                if "|" in detail else "error"
            raise AgentError(
                "Azione semantica non riuscita: " + detail,
                404 if kind == "stale_reference" else 409,
                details={"kind": kind, "mouse_used": False,
                         "keyboard_used": False,
                         "ambiguous_action": False, "target": target,
                         "foreground_before": foreground_before,
                         "foreground_after":
                             self._semantic_foreground_identity(),
                         "abort_reason": kind, "typed_chars": 0})
        method = completed.stdout.strip().splitlines()[-1]
        ps_foreground_after = None
        try:
            ps_foreground_after = int(
                ctypes.windll.user32.GetForegroundWindow() or 0)
        except Exception:
            ps_foreground_after = None
        self._invalidate_ui_cache()
        result = {"acted": True, "method": method, "name": name,
                "role": role, "mouse_used": False,
                "keyboard_used": False, "focus_used": mode == "focus",
                "verified": method != "focus-unverified",
                "value_verified": bool(
                    mode == "set_value" and method == "set-value"),
                "target": target,
                "foreground_before": self._identity_from(
                    ps_foreground_before),
                "foreground_after": self._identity_from(
                    ps_foreground_after),
                "foreground_changed": (
                    None if ps_foreground_before is None
                    or ps_foreground_after is None
                    else ps_foreground_after != ps_foreground_before),
                "abort_reason": "",
                "typed_chars": len(text) if mode == "set_value"
                and method == "set-value" else 0,
                "input_mode": "semantic-uia",
                "chars": len(text) if mode == "set_value" else 0,
                "text_length": len(text) if mode == "set_value" else 0,
                "text_sha256": (hashlib.sha256(
                    text.encode("utf-8")).hexdigest()
                    if mode == "set_value" else ""),
                "type_source": getattr(
                    self, "_pending_text_source", ""),
                "activation": activation,
                "targeted_window": bool(int(native_handle or 0)),
                "discovery": ("uia-from-handle"
                              if int(native_handle or 0) else "")}
        return result

    def semantic_set_value(self, name, role, automation_id, text,
                           element_id="", native_handle=0, source="",
                           expected_bounds=None):
        return self._semantic_pattern_action(
            name, role, automation_id, element_id, native_handle,
            "set_value", str(text or ""), source=source,
            expected_bounds=expected_bounds)

    def semantic_focus(self, name, role, automation_id,
                       element_id="", native_handle=0, source="",
                       expected_bounds=None):
        return self._semantic_pattern_action(
            name, role, automation_id, element_id, native_handle, "focus",
            source=source, expected_bounds=expected_bounds)

    def _semantic_elements_snapshot(
            self, force: bool = False) -> list[dict[str, Any]]:
        if not force:
            with self.state_lock:
                cached = self._ui_tree_cache
            if isinstance(cached, dict) and cached.get("elements"):
                age = None
                for key in ("data_age_ms", "scan_age_ms", "cache_age_ms"):
                    try:
                        if cached.get(key) is not None:
                            age = float(cached[key]); break
                    except Exception:
                        pass
                if age is None and cached.get("scanned_at"):
                    try:
                        age = max(0.0, (time.time() -
                                        float(cached["scanned_at"])) * 1000)
                    except Exception:
                        age = None
                if age is not None and age > 2500:
                    pass  # snapshot vecchio: rescan sotto
                else:
                    return [e for e in cached["elements"]
                            if isinstance(e, dict)]
        tree = self.ui_tree(force=force)
        return [e for e in (tree.get("elements") or [])
                if isinstance(e, dict)]

    @staticmethod
    def _semantic_label(value: Any) -> str:
        text = re.sub(r"\s+", " ", str(value or "").replace(
            "&", "")).strip().lower()
        role_re = re.compile(
            r"^(button|edit|menuitem|listitem|custom|splitbutton|"
            r"combobox|document|text|hyperlink|tabitem|checkbox|"
            r"radiobutton|treeitem|dataitem|headeritem|menu|list|"
            r"tree|window|pane|group):\s+")
        while role_re.match(text):
            text = role_re.sub("", text, count=1)
        return re.sub(r"\s+\d+\s*/\s*\d+\s*$", "", text).strip()

    def _find_semantic_element(
            self, name: str, role: str, automation_id: str = "",
            element_id: str = "", native_handle: int = 0,
            force: bool = False, source: str = "",
            expected_bounds: dict[str, Any] | None = None
            ) -> dict[str, Any] | None:
        matches = []
        for item in self._semantic_elements_snapshot(force=force):
            if element_id and str(item.get("id") or "") != element_id:
                continue
            if automation_id and str(
                    item.get("automation_id") or "") != automation_id:
                continue
            if role and str(item.get("role") or "").lower() != \
                    role.lower():
                continue
            if name and self._semantic_label(
                    item.get("display_name") or item.get("name")) != \
                    self._semantic_label(name):
                if not (automation_id or element_id):
                    continue
            if native_handle and int(item.get("native_handle")
                                     or 0) != int(native_handle):
                continue
            if source and str(item.get("source") or "") != source:
                continue
            if expected_bounds:
                try:
                    if abs(int(item.get("x") or 0) -
                           int(expected_bounds.get("x") or 0)) > 80 or \
                            abs(int(item.get("y") or 0) -
                                int(expected_bounds.get("y") or 0)) > 80:
                        continue
                except Exception:
                    pass
            matches.append(item)
        if not matches:
            return None
        # Duplicati semantici con stessi bounds = uno; bounds diversi
        # con stessa identita' = ambiguo dichiarato, mai a caso.
        shapes = {(int(m.get("x") or 0), int(m.get("y") or 0),
                   int(m.get("width") or 0), int(m.get("height") or 0))
                  for m in matches}
        if len(shapes) > 1 and not element_id:
            raise AgentError(
                f"Piu controlli corrispondono a '{role} {name}': "
                "specifica element_id o native_handle", 409,
                details={"kind": "ambiguous", "candidates": [
                    {"name": m.get("name"), "role": m.get("role"),
                     "id": m.get("id"),
                     "automation_id": m.get("automation_id"),
                     "x": m.get("x"), "y": m.get("y"),
                     "width": m.get("width"), "height": m.get("height")}
                    for m in matches[:20]]})
        return matches[0]

    def _mouse_move_absolute(self, ax: int, ay: int) -> None:
        self._require_input()
        self._note_input()
        if platform.system() == "Windows":
            self._send_input_windows(
                [("mouse", 0x0001, 0, (int(ax), int(ay)))],
                action="semantic_hover", point=(int(ax), int(ay)))
        else:
            self._xdotool(["mousemove", str(int(ax)), str(int(ay))])

    def semantic_hover(self, name: str = "", role: str = "",
                       automation_id: str = "", element_id: str = "",
                       native_handle: int = 0, dwell_ms: int = 450,
                       x: int | None = None, y: int | None = None,
                       monitor: str | None = None,
                       expand_submenu: bool = False,
                       source: str = "",
                       expected_bounds: dict[str, Any] | None = None,
                       allow_physical: bool = False) -> dict[str, Any]:
        """Hover semantico: mouse al centro del controllo + attesa.

        Serve ai sottomenu (menu contestuale/Start): la voce si apre
        con l'hover, non con invoke (che puo' chiudere il menu). Dopo
        l'hover la cache UI e' invalidata: la pagina riscansiona e
        trova le voci del sottomenu. Coordinate esplicite x/y sono
        coordinate vista come semantic_click; altrimenti il controllo
        e' cercato nell'ultimo snapshot semantico per identita'.
        """
        self._require_input()
        dwell = max(0, min(2000, int(dwell_ms or 0)))
        # Windows + identita': hover UIA vero (Expand verificato o
        # mouse-move hit-testato FromPoint): mai centro snapshot che
        # puo' cadere sulla voce adiacente se il menu si e' spostato.
        shell_hover = source in {"shell", "taskbar"} or \
            self._is_start_candidate(name, automation_id, source)
        taskbar_raise: dict[str, Any] | None = None
        if shell_hover:  # raise_taskbar e' no-op fuori Windows
            try:
                taskbar_raise = self.raise_taskbar(monitor, allow_physical=allow_physical)
            except Exception as exc:
                # Dichiarato, non ingoiato: senza raise il primo
                # hover/clic può essere consumato dall'auto-hide.
                taskbar_raise = {"taskbar": "raise_failed",
                                 "verified": False,
                                 "error": f"{type(exc).__name__}: {exc}"}
        if platform.system() == "Windows" \
                and self.uia_client is not None \
                and (name or automation_id or element_id):
            if allow_physical:
                self._cursor_origin_acquire()
            try:
                result = self.uia_client.semantic_hover(
                    name, role, automation_id, element_id=element_id,
                    native_handle=int(native_handle or 0),
                    allow_physical_input=allow_physical,
                    source=source, expected_bounds=expected_bounds)
            except Exception as exc:
                if True:  # identità fornita: mai coordinate vecchie
                    kind = self._uia_error_kind(exc)
                    status = {"not_found": 404, "stale_reference": 404,
                              "ambiguous": 409, "timeout": 408,
                              "unavailable": 503}.get(kind, 500)
                    raise AgentError(
                        f"Hover semantico non riuscito: {exc}", status,
                        details={"kind": kind,
                                 "ambiguous_action": bool(getattr(
                                     exc, "ambiguous_action", False))}) from exc
                result = None
            if isinstance(result, dict):
                if dwell:
                    time.sleep(dwell / 1000.0)
                self._invalidate_ui_cache()
                result = self._normalize_semantic_result(result)
                result.setdefault("hovered", True)
                result.setdefault("acted", True)
                result.setdefault("name", name)
                result.setdefault("role", role)
                result["dwell_ms"] = dwell
                if taskbar_raise is not None:
                    result["taskbar_raise"] = taskbar_raise
                result["expand_submenu"] = bool(expand_submenu)
                result["next"] = "ui_tree"
                result.setdefault("note", "hover UIA eseguito: "
                                  "riscansiona ui_tree per il sottomenu")
                return result
        element = None
        # Identita' prima delle coordinate: se il controllo si e'
        # spostato dopo il render, il centro snapshot e' piu' fresco
        # del centro calcolato dalla pagina. Coordinate solo come
        # fallback dichiarato (o quando non c'e' identita').
        if name or automation_id or element_id:
            try:
                element = self._find_semantic_element(
                    name, role, automation_id, element_id,
                    int(native_handle or 0))
            except AgentError:
                raise  # identità non trovata: stale, no coord fallback
        if element is None and x is not None and y is not None:
            absolute = self._absolute_point(int(x), int(y), monitor)
            bounds = None
        elif element is not None:
            width = int(element.get("width") or 0)
            height = int(element.get("height") or 0)
            if width <= 0 or height <= 0:
                if x is None or y is None:
                    raise AgentError(
                        f"Controllo senza posizione, hover impossibile: "
                        f"{role} {name}", 409,
                        details={"kind": "no_bounds",
                                 "ambiguous_action": False})
                absolute = self._absolute_point(int(x), int(y), monitor)
                bounds = None
            else:
                bounds = {"x": int(element.get("x") or 0),
                          "y": int(element.get("y") or 0),
                          "width": width, "height": height}
                absolute = (bounds["x"] + width // 2,
                            bounds["y"] + height // 2)
        else:
            element = self._find_semantic_element(
                name, role, automation_id, element_id,
                int(native_handle or 0))
            if element is None:
                # Snapshot vecchio/vuoto: una scansione fresca prima
                # di dichiarare stale.
                element = self._find_semantic_element(
                    name, role, automation_id, element_id,
                    int(native_handle or 0), force=True)
            if element is None:
                raise AgentError(
                    f"Controllo non trovato per hover: {role} {name} "
                    "(stale_reference: riscansiona l'albero UI)", 404,
                    details={"kind": "stale_reference",
                             "ambiguous_action": False})
            width = int(element.get("width") or 0)
            height = int(element.get("height") or 0)
            if width <= 0 or height <= 0:
                raise AgentError(
                    f"Controllo senza posizione, hover impossibile: "
                    f"{role} {name}", 409,
                    details={"kind": "no_bounds",
                             "ambiguous_action": False})
            bounds = {"x": int(element.get("x") or 0),
                      "y": int(element.get("y") or 0),
                      "width": width, "height": height}
            absolute = (bounds["x"] + width // 2,
                        bounds["y"] + height // 2)
        if not allow_physical:
            # Ultima strada pattern-only: ExpandCollapse senza mouse.
            try:
                invoked = self.semantic_invoke(
                    name, role, automation_id, element_id=element_id,
                    native_handle=int(native_handle or 0),
                    expand_only=True, source=source,
                    expected_bounds=expected_bounds,
                    allow_physical=False)
                return {**invoked, "hovered": bool(invoked.get("acted")),
                        "verified": bool(invoked.get("verified")),
                        "mouse_used": False,
                        "input_mode": "semantic-uia",
                        "taskbar_raise": taskbar_raise,
                        "expand_submenu": bool(expand_submenu),
                        "next": "ui_tree"}
            except Exception as exc:
                error = AgentError(
                    "Hover fisico DISARMATO e nessun pattern UIA "
                    f"disponibile per {role} {name}: mouse utente non "
                    f"spostato ({exc}). Arma Input fisico per hover "
                    "coordinato.", 403)
                error.kind = "physical_not_armed"  # type: ignore[attr-defined]
                error.details = {"kind": "physical_not_armed", "mouse_used": False, "keyboard_used": False}
                raise error from exc
        before = self._cursor_origin_acquire()
        self._mouse_move_absolute(absolute[0], absolute[1])
        if dwell:
            time.sleep(dwell / 1000.0)
        self._invalidate_ui_cache()
        return {"hovered": True, "acted": True, "method": "hover-move",
                "verified": True, "mouse_restored": False,
                "user_cursor_before": list(before) if before else None,
                "cursor_restore_pending": before is not None,
                "mouse_used": True, "input_mode": "physical-sendinput",
                "name": (element or {}).get("name", name),
                "role": (element or {}).get("role", role),
                "automation_id": (element or {}).get(
                    "automation_id", automation_id),
                "element_id": (element or {}).get("id", element_id),
                "bounds": bounds,
                "absolute_x": absolute[0], "absolute_y": absolute[1],
                "dwell_ms": dwell,
                "taskbar_raise": taskbar_raise,
                "expand_submenu": bool(expand_submenu),
                "next": "ui_tree",
                "note": ("hover eseguito: riscansiona ui_tree per le "
                         "voci del sottomenu")}

    def semantic_expand(self, name: str = "", role: str = "",
                        automation_id: str = "", element_id: str = "",
                        native_handle: int = 0,
                        dwell_ms: int = 500, source: str = "",
                        expected_bounds: dict[str, Any] | None = None,
                        allow_physical: bool = False,
                        monitor: str | None = None) -> dict[str, Any]:
        """Espandi un controllo/sottomenu senza mai richiuderlo.

        Gia' espanso = nessuna azione. MenuItem/Menu: hover (invoke
        chiuderebbe il menu) + verifica su rescan (stato Expanded o
        nuove voci menu/popup). Altri ruoli con ExpandCollapse:
        hover prima, poi invoke expand-only se l'hover non basta.
        ``verified`` e' True solo con evidenza dal rescan.
        """
        self._require_input()
        element = self._find_semantic_element(
            name, role, automation_id, element_id,
            int(native_handle or 0), source=source,
            expected_bounds=expected_bounds)
        if element is None:
            element = self._find_semantic_element(
                name, role, automation_id, element_id,
                int(native_handle or 0), force=True, source=source,
                expected_bounds=expected_bounds)
        if element is None:
            raise AgentError(
                f"Controllo non trovato per expand: {role} {name} "
                "(stale_reference: riscansiona l'albero UI)", 404,
                details={"kind": "stale_reference",
                         "ambiguous_action": False})
        state = str(element.get("expand_collapse")
                    or element.get("expand_collapse_state")
                    or (element.get("state") or {}).get(
                        "expand_collapse") or "")
        if state.lower() == "expanded":
            return {"expanded": True, "acted": False,
                    "method": "already-expanded", "verified": True,
                    "mouse_used": False, "keyboard_used": False,
                    "input_mode": "semantic-uia",
                    "name": element.get("name", name),
                    "role": element.get("role", role),
                    "expand_collapse": state, "next": "ui_tree"}
        before_ids = {str(e.get("id") or "")
                      for e in self._semantic_elements_snapshot()}
        hover = self.semantic_hover(
            name, role, automation_id, element_id,
            int(native_handle or 0), dwell_ms=dwell_ms,
            source=source, expected_bounds=expected_bounds,
            allow_physical=allow_physical, monitor=monitor)
        after = self._semantic_elements_snapshot(force=True)
        current = None
        for item in after:
            if element_id and str(item.get("id") or "") == element_id:
                current = item
                break
            if self._semantic_label(
                    item.get("display_name") or item.get("name")) == \
                    self._semantic_label(name) and (
                    not role or str(item.get("role") or "").lower()
                    == role.lower()):
                current = item
                break
        new_menu_items = [e for e in after
                          if str(e.get("id") or "") not in before_ids
                          and str(e.get("role") or "") in {
                              "MenuItem", "Menu", "ListItem"}]
        state_after = str((current or {}).get("expand_collapse")
                          or (current or {}).get(
                              "expand_collapse_state")
                          or ((current or {}).get("state") or {}).get(
                              "expand_collapse") or "")
        if state_after.lower() == "expanded" or new_menu_items:
            return {"expanded": True, "acted": True,
                    "method": "hover-expand", "verified": True,
                    "mouse_used": bool(hover.get("mouse_used")),
                    "keyboard_used": False,
                    "input_mode": hover.get("input_mode", "semantic-uia"),
                    "name": element.get("name", name),
                    "role": element.get("role", role),
                    "expand_collapse": state_after or state,
                    "new_items": len(new_menu_items),
                    "hover": hover, "next": "ui_tree"}
        patterns = [str(p).lower()
                    for p in (element.get("patterns") or [])]
        role_text = str(element.get("role") or role)
        if role_text not in {"MenuItem", "Menu"} and (
                not patterns or any("expand" in p for p in patterns)):
            result = self.semantic_invoke(
                name, role, automation_id, element_id=element_id,
                native_handle=int(native_handle or 0), expand_only=True,
                source=source, expected_bounds=expected_bounds,
                allow_physical=allow_physical)
            method = str(result.get("method") or "")
            return {"expanded": method in {
                        "expand", "already-expanded", "invoke"},
                    "acted": bool(result.get("acted", True)),
                    "method": f"hover+{method or 'invoke'}",
                    "verified": method in {"expand", "already-expanded"},
                    "mouse_used": bool(result.get("mouse_used") or hover.get("mouse_used")),
                    "keyboard_used": False,
                    "input_mode": result.get("input_mode", "semantic-uia"),
                    "name": element.get("name", name),
                    "role": role_text, "invoke": result,
                    "hover": hover, "next": "ui_tree"}
        return {"expanded": False, "acted": True, "method": "hover",
                "verified": False,
                "mouse_used": bool(hover.get("mouse_used")),
                "keyboard_used": False,
                "input_mode": hover.get("input_mode", "semantic-uia"),
                "name": element.get("name", name),
                "role": role_text, "expand_collapse": state_after or state,
                "hover": hover, "next": "ui_tree",
                "note": ("hover eseguito ma espansione non verificata "
                         "dal rescan: controlla ui_tree")}

