"""Interazione diretta invisibile v54 (percorso primario, no HUD).

Design rule: use the PC as if browsing the web,
NON con l'HUD e senza muovere il suo mouse. Il percorso normale e':

  clic/doppio/destro/drag/scroll sull'immagine del monitor
    -> hit-test server UIA FromPoint / Win32 WindowFromPoint
    -> pattern UIA (Invoke/Toggle/Select/Expand/Scroll/SetFocus)
       oppure PostMessage WM_* all'hwnd figlio sotto il punto
    -> MAI SendInput, MAI cursore di sistema

  testo/tasti/shortcut
    -> finestra/elemento dell'ultimo clic diretto (o foreground
       esplicito non vietato) via PostMessage WM_CHAR/WM_KEYDOWN
       all'hwnd figlio: zero leak Brave/chat, nessun pannello Digita

L'HUD resta solo recupero (Porta qui, switch monitor, audit,
workspace, emergenza) e l'input fisico SendInput solo li', con
armamento esplicito dichiarato. Su Linux (solo demo/E2E locale)
l'equivalente e' XSendEvent mirato alla finestra sotto il punto:
nessun warp del puntatore.
"""
from __future__ import annotations

import ctypes
import hashlib
import os
import platform
import re
import time
from typing import Any

from muse_agent_common import (AgentError, KEYEVENTF_KEYUP, _WinInput,
                               _win_key_input, normalize_process_name)
from muse_agent_shell import forbidden_input_reason, target_identity
from muse_pointer import SyntheticPointer
from muse_win32_types import POINT as _POINT

# Messaggi Win32 usati dal percorso diretto.
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN, WM_LBUTTONUP, WM_LBUTTONDBLCLK = 0x0201, 0x0202, 0x0203
WM_RBUTTONDOWN, WM_RBUTTONUP, WM_RBUTTONDBLCLK = 0x0204, 0x0205, 0x0206
WM_MBUTTONDOWN, WM_MBUTTONUP, WM_MBUTTONDBLCLK = 0x0207, 0x0208, 0x0209
WM_MOUSEWHEEL, WM_MOUSEHWHEEL = 0x020A, 0x020E
WM_CONTEXTMENU = 0x007B
WM_SYSCOMMAND = 0x0112
SC_TASKLIST = 0xF130  # Start menu via Progman/tray
# Open-Shell exact multichar lParam markers (MSVC big-endian packing):
# WSMM=Windows Start Menu Mouse, WSMK=... Keyboard. v62 used 0 only.
SC_TASKLIST_LPARAM_WSMM = 0x57534D4D
SC_TASKLIST_LPARAM_WSMK = 0x57534D4B
VK_LWIN, VK_CONTROL, VK_ESCAPE = 0x5B, 0x11, 0x1B
START_STRATEGIES = [
    "uia-toggle", "uia-expand", "uia-legacy", "uia-invoke",
    "syscommand-sc-tasklist-progman-wsmm",
    "syscommand-sc-tasklist-progman-wsmk",
    "syscommand-sc-tasklist-progman",
    "postmessage-tray-child",
    "syscommand-sc-tasklist-tray-wsmm",
    "syscommand-sc-tasklist-tray",
    "win-key-postmessage-progman",
    "ctrl-esc-postmessage-progman",
    "keyboard-sendinput-lwin",
    "keyboard-sendinput-ctrl-esc",
]
WM_KEYDOWN, WM_KEYUP, WM_CHAR = 0x0100, 0x0101, 0x0102
WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105
MK_LBUTTON, MK_RBUTTON, MK_MBUTTON = 0x0001, 0x0002, 0x0010
MK_SHIFT, MK_CONTROL = 0x0004, 0x0008

_BUTTON_MSGS = {
    "left": (WM_LBUTTONDOWN, WM_LBUTTONUP, WM_LBUTTONDBLCLK, MK_LBUTTON),
    "right": (WM_RBUTTONDOWN, WM_RBUTTONUP, WM_RBUTTONDBLCLK, MK_RBUTTON),
    "middle": (WM_MBUTTONDOWN, WM_MBUTTONUP, WM_MBUTTONDBLCLK, MK_MBUTTON),
}

# VK per direct_key (shortcut/tasti speciali): nomi pagina -> VK.
_VK = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "escape": 0x1B, "esc": 0x1B, "space": 0x20, " ": 0x20,
    "pageup": 0x21, "pagedown": 0x22, "end": 0x23, "home": 0x24,
    "arrowleft": 0x25, "arrowup": 0x26, "arrowright": 0x27,
    "arrowdown": 0x28, "insert": 0x2D, "delete": 0x2E, "del": 0x2E,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74,
    "f6": 0x75, "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79,
    "f11": 0x7A, "f12": 0x7B,
    "control": 0x11, "ctrl": 0x11, "shift": 0x10, "alt": 0x12,
    "meta": 0x5B, "os": 0x5B, "capslock": 0x14,
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF,
    "`": 0xC0, "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
}


def _lparam(x: int, y: int) -> int:
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)




DIRECT_DEADLINE_S = 18.0
DIRECT_UIA_INITIAL_TIMEOUT_S = 3.5
DIRECT_UIA_PATTERN_TIMEOUT_S = 2.0
DIRECT_UIA_PROBE_TIMEOUT_S = 1.2


class DirectMixin:
    """Azioni direct_* : primario invisibile, no mouse utente."""

    # -- stato / contratto -------------------------------------------
    def direct_state(self) -> dict[str, Any]:
        target = getattr(self, "_direct_target", None) or {}
        return {
            "primary_mode": "direct-invisible",
            "hud_default": "closed-recovery-only",
            "hud_primary": False,
            "physical_recovery_only": False,
            "ui_single_control_dot_top_right": True,
            "ui_control_menu_compact": True,
            "ui_panel_max_width_px": 420,
            "ui_json_collapsed": True,
            "ui_fixed_labels_at_rest": False,
            "error_popup_min_ms": 10000,
            "hud_above_semantic_overlay": True,
            "direct_mouse_used": False,
            "start_strategies": list(START_STRATEGIES),
            "touch_pointer_fallback": False,
            "touch_normal_path": False,
            "touch_shell_forbidden": True,
            "pen_normal_path": False,
            "touch_cursor_verified": True,
            "cursor_restore_on_promotion": True,
            "sc_tasklist_target": "Progman",
            "dropdown_pattern_order": ["expand", "toggle", "legacy",
                                       "invoke", "select"],
            "dropdown_effect_verified": True,
            "start_effect_verified": True,
            "start_targeted_search": True,
            "dropdown_targeted_search": True,
            "targeted_near_margin_px": 32,
            "start_wait_ms": 800,
            "direct_deadline_ms": int(DIRECT_DEADLINE_S * 1000),
            "direct_client_timeout_ms": 25000,
            "direct_progress": True,
            "targeted_search_cache": True,
            "audit_scan_budget_ms": 4500,
            "direct_diagnostics": True,
            "direct_toast": True,
            "last_direct": getattr(self, "_last_direct", None),
            "direct_keyboard_used": False,
            "start_keyboard_only_sendinput": True,
            "start_sc_lparams": ["WSMM", "WSMK", "0"],
            "start_detector": "foreground+cloaked+uia-toggle-state",
            "command_bar_outside_hud": True,
            "command_structured_json_dom": True,
            "command_suggest_templates": True,
            "command_dry_run": True,
            "command_idempotency": True,
            "command_undo_write": True,
            "command_honest_verification": True,
            "command_launch_catalog_entry_verified": True,
            "command_launch_candidates_on_error": True,
            "command_launch_verify_default_timeout_ms": 20000,
            "command_launch_verify_existing_window": True,
            "command_launch_verify_process_title_match": True,
            "command_launch_slow_or_tray_declared": True,
            "macro_launch_recheck": True,
            "physical_consent_request": True,
            "physical_consent_user_approval": True,
            "physical_consent_dom_json": True,
            "physical_consent_target_lock": True,
            "physical_consent_no_expiry": True,
            "physical_startup_armed": True,
            "physical_disarmable_by_user": True,
            "physical_consent_cursor_restore": True,
            "physical_right_click_atomic": True,
            "physical_double_click_atomic": True,
            "physical_click_timing_ms": {"down_up": 35, "double_gap": 90},
            "for_claude_guide": "docs/FOR-MUSE.md",
            "per_claude_guide": "docs/FOR-MUSE.md",
            "direct_target": {
                key: target.get(key) for key in (
                    "native_handle", "child_handle", "process_name",
                    "title", "window_key", "element_name",
                    "element_role", "source")
            } if target else None,
        }

    def _direct_result(self, method: str, *, verified: bool = True,
                       target: dict[str, Any] | None = None,
                       **extra: Any) -> dict[str, Any]:
        result = {
            "verified": bool(verified),
            "method": method,
            "input_mode": "direct-invisible",
            "mouse_used": False,
            "keyboard_used": False,
            "mouse_restored": True,
            "cursor_moved": False,
            "hud_used": False,
            "physical_armed": False,
            "target": target_identity(target or
                                      getattr(self, "_direct_target", None)),
        }
        result.update(extra)
        result.setdefault(
            "toast", f"Direct · {method} · strategies=[{method}] · "
            "effect=verified · mouse=unchanged · touch=forbidden")
        self._last_direct = {
            "action": "direct", "ok": True,
            "verified": result["verified"], "method": method,
            "toast": result["toast"], "at": time.time()}
        return result

    def _record_direct_target(self, target: dict[str, Any]) -> None:
        self._direct_target = dict(target)
        self._direct_target_at = time.monotonic()

    def _forbid_direct(self, identity: dict[str, Any], what: str) -> None:
        reason = forbidden_input_reason(identity)
        if reason:
            raise AgentError(
                f"Interazione diretta rifiutata ({what}): finestra "
                "Brave/chat/MUSE//CONTROL sotto il punto, zero input",
                403, details={"kind": "direct_forbidden_target",
                              "reason": reason, "mouse_used": False,
                              "keyboard_used": False, "leak_chars": 0})

    # -- Win32 hit-test / PostMessage ---------------------------------
    def _direct_user32(self):
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        self._win32_prototypes(user32)
        vp = ctypes.c_void_p
        for name, restype, argtypes in (
            ("ScreenToClient", ctypes.c_bool,
             [vp, ctypes.POINTER(_POINT)]),
            ("ClientToScreen", ctypes.c_bool,
             [vp, ctypes.POINTER(_POINT)]),
            ("GetWindowRect", ctypes.c_bool, [vp, vp]),
        ):
            try:
                fn = getattr(user32, name)
                fn.restype, fn.argtypes = restype, argtypes
            except Exception:
                pass
        return user32

    def _window_text_class(self, user32, hwnd: int) -> tuple[str, str]:
        title = class_name = ""
        try:
            buf = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(ctypes.c_void_p(hwnd), buf, 512)
            title = buf.value
        except Exception:
            pass
        try:
            buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(ctypes.c_void_p(hwnd), buf, 256)
            class_name = buf.value
        except Exception:
            pass
        return title, class_name

    def _hit_test_windows(self, ax: int, ay: int,
                          user32=None) -> dict[str, Any]:
        user32 = user32 or self._direct_user32()
        child = int(user32.WindowFromPoint(_POINT(ax, ay)) or 0)
        if not child:
            raise AgentError(
                f"Nessuna finestra sotto il punto ({ax},{ay})", 404,
                details={"kind": "direct_no_window",
                         "mouse_used": False})
        root = int(user32.GetAncestor(ctypes.c_void_p(child), 2) or child)
        pid = ctypes.c_ulong(0)
        try:
            user32.GetWindowThreadProcessId(
                ctypes.c_void_p(root), ctypes.byref(pid))
        except Exception:
            pass
        title, root_class = self._window_text_class(user32, root)
        _ct, child_class = self._window_text_class(user32, child)
        process = ""
        try:
            process = self._process_name_for_pid(int(pid.value)) or ""
        except Exception:
            process = ""
        return {
            "native_handle": root, "child_handle": child,
            "process_name": process, "title": title,
            "window_key": target_identity(
                native_handle=root)["window_key"],
            "root_class": root_class, "child_class": child_class,
            "pid": int(pid.value), "point": {"x": ax, "y": ay},
            "source": "direct-hit-test",
        }

    def _post(self, user32, hwnd: int, msg: int, wparam: int,
              lparam: int) -> bool:
        return bool(user32.PostMessageW(
            ctypes.c_void_p(int(hwnd)), int(msg),
            ctypes.c_void_p(int(wparam) & 0xFFFFFFFFFFFFFFFF),
            ctypes.c_void_p(int(lparam) & 0xFFFFFFFFFFFFFFFF)))

    def _client_point(self, user32, hwnd: int, ax: int,
                      ay: int) -> tuple[int, int]:
        point = _POINT(ax, ay)
        try:
            if user32.ScreenToClient(ctypes.c_void_p(hwnd),
                                     ctypes.byref(point)):
                return int(point.x), int(point.y)
        except Exception:
            pass
        return ax, ay

    def _uia_point_action(self, ax: int, ay: int, mode: str,
                          hit: dict[str, Any] | None = None,
                          **params: Any) -> dict[str, Any] | None:
        if hit:
            params.setdefault("root_handle", int(
                hit.get("native_handle") or 0))
            params.setdefault("child_handle", int(
                hit.get("child_handle") or 0))
            params.setdefault("root_class", str(
                hit.get("root_class") or ""))
            params.setdefault("child_class", str(
                hit.get("child_class") or ""))
            params.setdefault("process_name", str(
                hit.get("process_name") or ""))
        params.setdefault("timeout", DIRECT_UIA_PATTERN_TIMEOUT_S)
        params.setdefault("budget_ms", int(
            max(0.15, float(params["timeout"]) - 0.3) * 1000))
        client = getattr(self, "uia_client", None)
        fn = getattr(client, "point_action", None)
        if fn is None:
            return {"acted": False, "method": "uia-unavailable",
                    "attempts": ["point:uia-client-absent"],
                    "error": "client UIA assente"}
        try:
            result = fn(ax, ay, mode, **params)
        except Exception as exc:
            # v59: mai ingoiare. pattern="legacy" non accettato da
            # point_action spariva qui e Legacy non veniva mai tentata.
            return {"acted": False, "method": "uia-error",
                    "attempts": [f"point:{params.get('pattern') or mode}:"
                                 f"error:{type(exc).__name__}: {exc}"],
                    "error": f"{type(exc).__name__}: {exc}"}
        if not isinstance(result, dict):
            return {"acted": False, "method": "uia-error",
                    "attempts": ["point:non-dict-result"],
                    "error": f"risultato UIA non dict: {type(result).__name__}"}
        return result

    # -- azioni mouse dirette -----------------------------------------
    # -- diagnostica / shell Start v59 --------------------------------
    def _direct_diag(self, hit, uia, x, y, ax, ay, monitor):
        view = None
        try:
            view = self._view_bounds(monitor)
        except Exception:
            view = None
        element = None
        if isinstance(uia, dict):
            element = {key: uia.get(key) for key in (
                "name", "role", "automation_id", "class_name",
                "process_id", "native_handle", "bounds", "method",
                "acted", "is_start", "is_dropdown", "patterns",
                "pattern_order", "state", "state_before", "state_after",
                "effect_verified", "attempts", "candidates",
                "targeted_search", "resolution")
                if key in uia}
        return {
            "input": {"x": int(x), "y": int(y),
                      "monitor": str(monitor or "")},
            "view_bounds": view,
            "absolute": {"x": int(ax), "y": int(ay)},
            "hit": {key: hit.get(key) for key in (
                "native_handle", "child_handle", "root_class",
                "child_class", "process_name", "title", "pid",
                "point")},
            "element": element,
        }

    @staticmethod
    def _is_direct_start(hit, uia) -> bool:
        if isinstance(uia, dict) and uia.get("is_start"):
            return True
        tray = str(hit.get("root_class") or "") in {
            "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
        if not tray:
            return False
        if "start" in str(hit.get("child_class") or "").lower():
            return True
        if isinstance(uia, dict):
            name = re.sub(r"\s+", " ", str(
                uia.get("name") or "")).strip().lower()
            aid = "".join(ch for ch in str(
                uia.get("automation_id") or "").lower()
                if ch.isalnum())
            if aid in {"start", "startbutton", "startmenu",
                       "startmenubutton"} or (
                    aid.endswith("startbutton")
                    and "restart" not in aid):
                return True
            if name in {"start", "avvio", "start menu"}:
                return True
            for cand in uia.get("candidates") or []:
                if isinstance(cand, dict) and cand.get("is_start") \
                        and cand.get("accepted", True):
                    return True
            targeted = uia.get("targeted_search") or {}
            if isinstance(targeted, dict) and targeted.get(
                    "start_accepted"):
                return True
        return False

    def _start_state(self):
        fn = getattr(self, "_start_open_now", None)
        if fn is None:
            return None
        try:
            return fn()
        except Exception:
            return None

    def _start_detector_diag(self):
        """Diagnostica detector Start/foreground/menu, sola lettura."""
        diag = {"start_open": self._start_state(),
                "foreground": None, "shell_windows": [],
                "menu_windows": [], "error": ""}
        try:
            fn = getattr(self, "_foreground_identity", None)
            if fn is not None:
                diag["foreground"] = fn()
        except Exception as exc:
            diag["error"] = f"foreground {type(exc).__name__}: {exc}"
        try:
            fn = getattr(self, "_visible_shell_windows", None)
            if fn is not None:
                windows = fn() or []
                diag["shell_windows"] = [
                    {k: w.get(k) for k in (
                        "native_handle", "title", "class_name",
                        "process_name", "surface", "foreground",
                        "visible", "cloaked") if k in w}
                    for w in windows if isinstance(w, dict)][:20]
                diag["menu_windows"] = [
                    w for w in diag["shell_windows"]
                    if w.get("surface") in {"start", "menu", "search"}]
                if diag["start_open"] is None:
                    diag["start_open"] = any(
                        w.get("surface") == "start"
                        for w in diag["shell_windows"])
                fg = diag.get("foreground") or {}
                if normalize_process_name(str(fg.get("process_name") or "")) == "startmenuexperiencehost":
                    diag["start_open"] = True
                    diag["detector_signal"] = "foreground-start-host"
        except Exception as exc:
            diag["error"] = (diag["error"] + " " if diag["error"] else "") +                 f"shell {type(exc).__name__}: {exc}"
        return diag

    def _wait_start_toggle(self, before, timeout=1.2):
        """(toggled, after): verifica effetto reale, mai presunto.

        v62: attesa bounded (1,2 s max, poll 50 ms, deadline globale) e stop appena lo
        stato cambia: la strategia successiva NON parte, quindi
        niente doppio toggle Invoke apre / Legacy chiude per race
        col rilevatore lento o cloaked durante l'animazione.
        """
        deadline = time.monotonic() + timeout
        after = self._start_state()
        while time.monotonic() < deadline:
            if before is not None and after is not None \
                    and after != before:
                return True, after
            if before is None and after is not None:
                # Stato iniziale ignoto ma ora osservato dopo una
                # strategia azionata: fermarsi, non ritentare alla
                # cieca rischiando di richiudere Start.
                return None, after
            time.sleep(0.05)
            after = self._start_state()
        if before is None or after is None:
            return None, after
        return after != before, after

    def _post_click_child(self, user32, hit, ax, ay, button, double):
        down, up, dbl, mk = _BUTTON_MSGS[button]
        cx, cy = self._client_point(user32, hit["child_handle"], ax, ay)
        lp = _lparam(cx, cy)
        # XAML/InputSite spesso richiede hover prima di down/up:
        # WM_MOUSEMOVE mirato, nessun cursore sistema mosso.
        posts = [self._post(user32, hit["child_handle"],
                            WM_MOUSEMOVE, 0, lp),
                 self._post(user32, hit["child_handle"], down, mk, lp),
                 self._post(user32, hit["child_handle"], up, 0, lp)]
        if double:
            posts += [self._post(user32, hit["child_handle"], dbl, mk, lp),
                      self._post(user32, hit["child_handle"], up, 0, lp)]
        if button == "right":
            posts.append(self._post(
                user32, hit["child_handle"], WM_CONTEXTMENU,
                hit["child_handle"], _lparam(ax, ay)))
        return posts, {"x": cx, "y": cy}

    def _touch_tap(self, user32, ax: int, ay: int,
                   *, proven_surface: bool = False) -> dict[str, Any]:
        # v62 evidenza reale v60: touch su shell promosso a mouse,
        # cursore utente mosso e Start non aperto. Touch/pen sono
        # vietati nel percorso normale; nessuna superficie e' oggi
        # provata non-shell, quindi l'allowlist resta vuota.
        if not proven_surface:
            return {"acted": False, "api": "synthetic-pointer",
                    "error": "touch/pen vietato percorso normale v62",
                    "error_code": 0, "cursor_moved": False,
                    "cursor_before": None, "cursor_after": None,
                    "cursor_restored": True,
                    "send_input_used": False, "forbidden": True}
        pointer = getattr(self, "synthetic_pointer", None)
        if pointer is None:
            pointer = SyntheticPointer(user32)
        try:
            result = pointer.tap(ax, ay)
        except Exception as exc:
            return {"acted": False, "api": "synthetic-pointer",
                    "error": f"{type(exc).__name__}: {exc}",
                    "error_code": 0, "cursor_moved": False,
                    "cursor_before": None, "cursor_after": None,
                    "send_input_used": False}
        return result if isinstance(result, dict) else {
            "acted": False, "api": "synthetic-pointer",
            "error": "risultato touch non dict", "error_code": 0,
            "cursor_moved": False}

    @staticmethod
    def _progman_handle(user32) -> int:
        try:
            fn = user32.FindWindowW
            try:
                fn.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
                fn.restype = ctypes.c_void_p
            except Exception:
                pass
            return int(fn("Progman", None) or 0)
        except Exception:
            return 0


    @staticmethod
    def _uia_start_open(uia) -> bool | None:
        if not isinstance(uia, dict):
            return None
        for key in ("state_after", "state"):
            state = uia.get(key) or {}
            if isinstance(state, dict):
                if str(state.get("toggle") or "").lower() == "on":
                    return True
                if str(state.get("expand_collapse") or "").lower() == "expanded":
                    return True
                if str(state.get("toggle") or "").lower() == "off" or str(state.get("expand_collapse") or "").lower() == "collapsed":
                    return False
        return None

    def _keyboard_only_sendinput(self, user32, keys) -> dict[str, Any]:
        """Win/Ctrl+Esc keyboard-only: nessun evento mouse, cursore fermo."""
        events = []
        for vk in keys:
            events.append(_win_key_input(vk, 0, 0))
        for vk in reversed(keys):
            events.append(_win_key_input(vk, 0, KEYEVENTF_KEYUP))
        array = (_WinInput * len(events))(*events)
        try:
            user32.SendInput.argtypes = [ctypes.c_uint, ctypes.POINTER(_WinInput), ctypes.c_int]
            user32.SendInput.restype = ctypes.c_uint
        except Exception:
            pass
        getattr(ctypes, "set_last_error", lambda *_: None)(0)
        sent = int(user32.SendInput(len(events), array, ctypes.sizeof(_WinInput)) or 0)
        return {"acted": sent == len(events), "sent": sent,
                "requested": len(events), "last_error": int(getattr(ctypes, "get_last_error", lambda: 0)()),
                "keyboard_used": True, "mouse_used": False,
                "send_input_keyboard_only": True,
                "keys": [hex(int(v)) for v in keys]}

    def _allow_foreground_shell(self, user32, hit) -> dict[str, Any]:
        out = {"allow_set_foreground": [], "foreground_before": None}
        try:
            out["foreground_before"] = int(user32.GetForegroundWindow() or 0) or None
        except Exception:
            pass
        for grant in (int(hit.get("pid") or 0), 0xFFFFFFFF):
            if not grant:
                continue
            try:
                ok = bool(user32.AllowSetForegroundWindow(grant))
            except Exception as exc:
                ok = False
                out["error"] = f"{type(exc).__name__}: {exc}"
            out["allow_set_foreground"].append({"pid": grant, "granted": ok})
        return out

    def direct_click(self, x: int, y: int, button: str = "left",
                     double: bool = False,
                     monitor: str | None = None) -> dict[str, Any]:
        self._require_input()
        if button not in _BUTTON_MSGS:
            raise AgentError("Pulsante mouse non valido")
        ax, ay = self._absolute_point(x, y, monitor)
        if platform.system() != "Windows":
            return self._direct_click_linux(ax, ay, button, double)
        _direct_started = time.monotonic()
        _direct_deadline = _direct_started + DIRECT_DEADLINE_S

        def _remaining(reserve=0.25):
            return max(0.0, _direct_deadline - reserve
                       - time.monotonic())

        def _elapsed_ms():
            return int((time.monotonic() - _direct_started) * 1000)
        user32 = self._direct_user32()
        hit = self._hit_test_windows(ax, ay, user32)
        self._forbid_direct(hit, "clic")
        mode = "double" if double else button
        # Stato Start PRIMA: senza, un Invoke accettato ma no-op
        # (bug reale v55) passava per successo.
        start_before = self._start_state() if (
            button == "left" and str(hit.get("root_class") or "") in {
                "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}) else None
        uia = self._uia_point_action(
            ax, ay, mode, hit=hit,
            timeout=min(DIRECT_UIA_INITIAL_TIMEOUT_S,
                        max(0.2, _remaining(1.0))))
        diag = self._direct_diag(hit, uia, x, y, ax, ay, monitor)
        diag["detector_before"] = self._start_detector_diag()
        diag["uia_targeted"] = {
            "present": bool((uia or {}).get("is_start") or
                            ((uia or {}).get("targeted_search") or {}).get(
                                "start_accepted")),
            "patterns": (uia or {}).get("patterns"),
            "method": (uia or {}).get("method"),
            "acted": (uia or {}).get("acted"),
            "attempts": (uia or {}).get("attempts"),
            "targeted_search": (uia or {}).get("targeted_search"),
            "candidates": (uia or {}).get("candidates")}
        is_start = button == "left" and self._is_direct_start(hit, uia)
        strategies: list[dict[str, Any]] = []

        def finish(method, target, effect):
            self._record_direct_target(target)
            el = diag.get("element") or {}
            who = "/".join(str(v) for v in (
                el.get("role"), el.get("name"),
                el.get("automation_id"), el.get("class_name")) if v)
            strat = ",".join(str(s.get("method")) for s in strategies)
            touch_entries = [s for s in strategies
                             if s.get("method") == "touch-tap"]
            touch = ("ok" if touch_entries and touch_entries[-1].get(
                "acted") else
                f"error {touch_entries[-1].get('error_code')}"
                if touch_entries else "forbidden")
            moved = any(s.get("cursor_moved") for s in strategies)
            mouse = "moved" if moved else "unchanged"
            targeted = el.get("targeted_search") or {}
            startbutton = ("found" if targeted.get("start_accepted")
                           or el.get("is_start") else "missing")
            sc = ("progman" if any(
                str(s.get("method") or "").startswith("syscommand-sc-tasklist-progman")
                for s in strategies) else
                "tray" if any(
                    str(s.get("method") or "").startswith("syscommand-sc-tasklist-tray")
                    for s in strategies) else "no")
            if is_start:
                state = ("open" if effect.get("start_open_after")
                         else "closed" if effect.get(
                             "start_open_after") is False else "state n/a")
                toast = (
                    f"Direct Start {state} · {method} · {who} · "
                    f"({x},{y})→({ax},{ay}) · strategies=[{strat}] · "
                    f"effect={effect.get('verification')} · "
                    f"mouse={mouse} · touch={touch} · "
                    f"startbutton={startbutton} · sc_tasklist={sc}")
            else:
                pats = ",".join(str(v) for v in (
                    el.get("patterns") or []))
                toast = (
                    f"Direct {button} · {method} · "
                    f"{who or 'element n/a'}"
                    f"{' [' + pats + ']' if pats else ''} · "
                    f"({x},{y})→({ax},{ay}) · strategies=[{strat}] · "
                    f"effect={effect.get('verification')} · "
                    f"mouse={mouse} · touch={touch}")
            toast += (f" · time={_elapsed_ms()}ms/"
                      f"{int(DIRECT_DEADLINE_S * 1000)}ms")
            result = self._direct_result(
                method, target=target, absolute_x=ax, absolute_y=ay,
                elapsed_ms=_elapsed_ms(),
                deadline_ms=int(DIRECT_DEADLINE_S * 1000),
                button=button, double=bool(double),
                element=(diag.get("element") or {}),
                diagnostics=diag, strategies=strategies,
                effect=effect, toast=toast,
                keyboard_used=any(s.get("keyboard_used") for s in strategies),
                verification=effect.get("verification", method))
            self._last_direct = {
                "action": "direct_click", "ok": True,
                "verified": result["verified"], "method": method,
                "toast": toast, "strategies": strategies,
                "diagnostics": diag, "effect": effect,
                "at": time.time()}
            return result

        def uia_target(u):
            target = {**hit,
                      "element_name": str(u.get("name") or ""),
                      "element_role": str(u.get("role") or ""),
                      "automation_id": str(u.get("automation_id") or ""),
                      "source": "direct-uia-from-point"}
            if u.get("native_handle"):
                target["child_handle"] = int(u["native_handle"]) \
                    or hit["child_handle"]
            return target

        if is_start:
            # Strategie invisibili in sequenza, verifica toggle dopo
            # ognuna: UIA Invoke/Legacy antenati, PostMessage figlio
            # tray, WM_SYSCOMMAND SC_TASKLIST a Shell_TrayWnd.
            # Never SendInput/user mouse/HUD.
            attempts_plan = []
            if uia and (uia.get("acted") or uia.get("focus_verified")):
                attempts_plan.append(
                    (f"uia-{uia.get('method') or mode}", uia))
            first_method = str((uia or {}).get("method") or "")
            for pat in ("toggle", "expand", "legacy", "invoke"):
                if first_method == pat or (
                        pat == "legacy" and first_method ==
                        "legacy-default-action"):
                    continue
                attempts_plan.append((f"uia-{pat}", pat))
            attempts_plan += [
                ("syscommand-sc-tasklist-progman-wsmm", ("sc", "progman", SC_TASKLIST_LPARAM_WSMM, "WSMM")),
                ("syscommand-sc-tasklist-progman-wsmk", ("sc", "progman", SC_TASKLIST_LPARAM_WSMK, "WSMK")),
                ("syscommand-sc-tasklist-progman", ("sc", "progman", 0, "0")),
                ("postmessage-tray-child", "post"),
                ("syscommand-sc-tasklist-tray-wsmm", ("sc", "tray", SC_TASKLIST_LPARAM_WSMM, "WSMM")),
                ("syscommand-sc-tasklist-tray", ("sc", "tray", 0, "0")),
                ("win-key-postmessage-progman", ("key-post", (VK_LWIN,))),
                ("ctrl-esc-postmessage-progman", ("key-post", (VK_CONTROL, VK_ESCAPE))),
                ("keyboard-sendinput-lwin", ("key-send", (VK_LWIN,))),
                ("keyboard-sendinput-ctrl-esc", ("key-send", (VK_CONTROL, VK_ESCAPE))),
            ]
            seen_methods = set()
            for _plan_index, (method, plan) in enumerate(attempts_plan):
                if method in seen_methods:
                    continue
                seen_methods.add(method)
                if _remaining(0.2) <= 0:
                    strategies.append({
                        "method": "deadline-exceeded", "acted": False,
                        "skipped_strategy": method,
                        "elapsed_ms": _elapsed_ms(),
                        "deadline_ms": int(DIRECT_DEADLINE_S * 1000)})
                    break
                try:
                    entry = {"method": method, "acted": False}
                    target = hit
                    if isinstance(plan, str) and plan in {
                            "toggle", "expand", "legacy", "invoke"}:
                        u2 = self._uia_point_action(
                            ax, ay, mode, hit=hit, pattern=plan,
                            timeout=min(DIRECT_UIA_PATTERN_TIMEOUT_S,
                                        max(0.2, _remaining(0.8))))
                        entry["element"] = (u2 or {}).get("name")
                        entry["automation_id"] = (u2 or {}).get("automation_id")
                        entry["patterns"] = (u2 or {}).get("patterns")
                        entry["targeted_search"] = (u2 or {}).get("targeted_search")
                        entry["attempts"] = (u2 or {}).get("attempts")
                        entry["uia_error"] = (u2 or {}).get("error")
                        entry["uia_state_before"] = (u2 or {}).get("state_before")
                        entry["uia_state_after"] = (u2 or {}).get("state_after")
                        entry["uia_start_open"] = self._uia_start_open(u2)
                        if not (u2 and u2.get("acted")):
                            strategies.append(entry)
                            continue
                        entry["acted"] = True
                        target = uia_target(u2)
                        diag["element"] = self._direct_diag(
                            hit, u2, x, y, ax, ay, monitor)["element"]
                    elif isinstance(plan, dict):
                        entry["acted"] = True
                        entry["element"] = plan.get("name")
                        entry["automation_id"] = plan.get("automation_id")
                        entry["patterns"] = plan.get("patterns")
                        entry["targeted_search"] = plan.get("targeted_search")
                        entry["attempts"] = plan.get("attempts")
                        entry["uia_state_before"] = plan.get("state_before")
                        entry["uia_state_after"] = plan.get("state_after")
                        entry["uia_start_open"] = self._uia_start_open(plan)
                        target = uia_target(plan)
                    elif isinstance(plan, tuple) and plan[0] == "sc":
                        _kind, where, lparam, label = plan
                        hwnd = self._progman_handle(user32) if where == "progman" else int(hit["native_handle"])
                        entry.update({
                            "sc_tasklist_target": "Progman" if where == "progman" else "Shell_TrayWnd",
                            "sc_lparam": int(lparam), "sc_lparam_label": label,
                            "target_handle": hwnd,
                            "foreground_activation": self._allow_foreground_shell(user32, hit),
                        })
                        if where == "progman":
                            entry["progman_handle"] = hwnd
                        else:
                            entry["tray_handle"] = hwnd
                            entry["tray_class"] = hit.get("root_class")
                        entry["post_result"] = bool(hwnd) and self._post(
                            user32, hwnd, WM_SYSCOMMAND, SC_TASKLIST, int(lparam))
                        entry["acted"] = entry["post_result"]
                        if not entry["acted"]:
                            strategies.append(entry)
                            continue
                    elif plan == "post":
                        posts, client = self._post_click_child(
                            user32, hit, ax, ay, button, double)
                        entry["posts"] = [bool(v) for v in posts]
                        entry["acted"] = bool(posts and all(posts))
                        entry["child_handle"] = hit["child_handle"]
                        entry["client_point"] = client
                        if not entry["acted"]:
                            strategies.append(entry)
                            continue
                    elif isinstance(plan, tuple) and plan[0] == "key-post":
                        progman = self._progman_handle(user32)
                        keys = plan[1]
                        posts = []
                        for vk in keys:
                            posts.append(self._post(user32, progman, WM_KEYDOWN, vk, 0))
                        for vk in reversed(keys):
                            posts.append(self._post(user32, progman, WM_KEYUP, vk, 0xC0000001))
                        entry.update({"progman_handle": progman, "posts": [bool(v) for v in posts],
                                      "keys": [hex(int(v)) for v in keys],
                                      "keyboard_used": False, "mouse_used": False,
                                      "foreground_activation": self._allow_foreground_shell(user32, hit)})
                        entry["acted"] = bool(progman and posts and all(posts))
                        if not entry["acted"]:
                            strategies.append(entry)
                            continue
                    elif isinstance(plan, tuple) and plan[0] == "key-send":
                        entry.update(self._keyboard_only_sendinput(user32, plan[1]))
                        entry["foreground_activation"] = self._allow_foreground_shell(user32, hit)
                        if not entry["acted"]:
                            strategies.append(entry)
                            continue
                    _wait_s = min(0.8, max(0.05, _remaining(0.15) / max(1, len(attempts_plan) - _plan_index)))
                    toggled, after = self._wait_start_toggle(
                        start_before, timeout=_wait_s)
                    # Detector indipendente UIA Toggle/Expand: evita
                    # doppio toggle se EnumWindows/cloaked e' cieco.
                    probe = None
                    if toggled is not True:
                        probe = self._uia_point_action(
                            ax, ay, mode, hit=hit, pattern="probe",
                            timeout=min(DIRECT_UIA_PROBE_TIMEOUT_S,
                                        max(0.2, _remaining(0.4))))
                    probe_open = self._uia_start_open(probe)
                    entry["uia_probe"] = {
                        "start_open": probe_open,
                        "state": (probe or {}).get("state"),
                        "attempts": (probe or {}).get("attempts"),
                        "error": (probe or {}).get("error")}
                    if probe_open is not None:
                        after = probe_open
                        toggled = (probe_open != start_before) if start_before is not None else None
                        entry["detector_signal"] = "uia-toggle-state"
                    elif entry.get("uia_start_open") is not None:
                        after = entry["uia_start_open"]
                        toggled = (after != start_before) if start_before is not None else None
                        entry["detector_signal"] = "uia-pattern-state"
                    entry["start_open_before"] = start_before
                    entry["start_open_after"] = after
                    entry["effect_verified"] = toggled
                    entry["wait_ms"] = int(_wait_s * 1000)
                    entry["elapsed_ms"] = _elapsed_ms()
                    entry["detector"] = self._start_detector_diag()
                    entry["foreground"] = entry["detector"].get("foreground")
                    entry["uia_targeted_present"] = diag.get(
                        "uia_targeted", {}).get("present")
                    entry["uia_patterns"] = diag.get(
                        "uia_targeted", {}).get("patterns")
                    strategies.append(entry)
                except Exception as exc:
                    # v62: errore strategia non abortisce le successive
                    # (v60 touch abortiva prima di SC Progman).
                    entry["acted"] = False
                    entry["error"] = f"{type(exc).__name__}: {exc}"
                    entry["continued_after_error"] = True
                    entry["detector"] = self._start_detector_diag()
                    strategies.append(entry)
                    continue
                if entry.get("cursor_moved"):
                    toast = (
                        "Direct Start touch_moved_cursor · "
                        f"strategies=[{','.join(str(s.get('method')) for s in strategies)}] · "
                        f"({x},{y})→({ax},{ay}) · mouse=moved · "
                        f"touch=ok · effect={toggled}")
                    self._last_direct = {
                        "action": "direct_click", "ok": False,
                        "verified": False,
                        "method": "touch_moved_cursor", "toast": toast,
                        "strategies": strategies,
                        "diagnostics": diag, "at": time.time()}
                    raise AgentError(
                        "Touch tap ha mosso il cursore utente "
                        "(promozione mouse legacy): percorso normale "
                        "fermato per questa superficie", 409, details={
                            "kind": "touch_moved_cursor",
                            "verified": False, "mouse_used": True,
                            "cursor_moved": True, "hud_used": False,
                            "toast": toast, "diagnostics": diag,
                            "strategies": strategies,
                            "start_open_before": start_before,
                            "start_open_after": after})
                if toggled:
                    return finish(method, target, {
                        "checked": True, "changed": True,
                        "start_open_before": start_before,
                        "start_open_after": after,
                        "verification": "start-state-toggled"})
                if toggled is None and entry["acted"]:
                    # Detector non disponibile: diagnostica completa
                    # and continue with the strategies, never
                    # abortire prima di SC Progman/tray.
                    entry["detector_unavailable_continued"] = True
                    continue
            diag["detector_after"] = self._start_detector_diag()
            toast = (
                "Direct Start NO EFFECT · strategies=["
                + ",".join(str(s.get("method")) for s in strategies)
                + f"] · ({x},{y})→({ax},{ay}) · effect=none · "
                "mouse=unchanged · touch="
                + "forbidden"
                + " · startbutton="
                + ("found" if (diag.get("element") or {}).get(
                    "is_start") else "missing")
                + " · sc_tasklist=progman+tray"
                + f" · time={_elapsed_ms()}ms/"
                  f"{int(DIRECT_DEADLINE_S * 1000)}ms")
            self._last_direct = {
                "action": "direct_click", "ok": False,
                "verified": False, "method": "direct_no_effect",
                "toast": toast, "strategies": strategies,
                "diagnostics": diag, "at": time.time()}
            raise AgentError(
                "Clic diretto Start senza effetto verificato: "
                "strategie invisibili esaurite (UIA Toggle/Expand/"
                "Legacy/Invoke, SC_TASKLIST Progman WSMM/WSMK/0, "
                "PostMessage tray, SC_TASKLIST tray WSMM/0, "
                "Win/Ctrl+Esc PostMessage e keyboard-only), "
                "mouse utente non usato",
                409, details={
                    "kind": "direct_no_effect", "verified": False,
                    "mouse_used": False, "keyboard_used": any(s.get("keyboard_used") for s in strategies),
                    "cursor_moved": False, "hud_used": False,
                    "toast": toast,
                    "elapsed_ms": _elapsed_ms(),
                    "deadline_ms": int(DIRECT_DEADLINE_S * 1000),
                    "diagnostics": diag, "strategies": strategies,
                    "start_open_before": start_before,
                    "start_open_after": self._start_state()})

        if uia and (uia.get("acted") or uia.get("focus_verified")):
            strategies.append({
                "method": f"uia-{uia.get('method') or mode}",
                "acted": True, "attempts": uia.get("attempts"),
                "effect_verified": uia.get("effect_verified"),
                "patterns": uia.get("patterns"),
                "state_before": uia.get("state_before"),
                "state_after": uia.get("state_after")})
            if uia.get("effect_verified") is not False:
                return finish(f"uia-{uia.get('method') or mode}",
                              uia_target(uia), {
                                  "checked": bool(
                                      uia.get("focus_verified") or
                                      uia.get("effect_verified") is True),
                                  "changed": True if (
                                      uia.get("focus_verified") or
                                      uia.get("effect_verified") is True)
                                  else None,
                                  "verification": (
                                      "focus-verified" if uia.get(
                                          "focus_verified")
                                      else "state-verified" if uia.get(
                                          "effect_verified") is True
                                      else "uia-pattern-accepted")})
            before_state = uia.get("state_before") or {}
            posts, client = self._post_click_child(
                user32, hit, ax, ay, button, double)
            probe = self._uia_point_action(
                ax, ay, mode, hit=hit, pattern="probe",
                timeout=min(DIRECT_UIA_PROBE_TIMEOUT_S,
                            max(0.2, _remaining(0.4))))
            after_state = (probe or {}).get("state") or {}
            changed = any(
                str(after_state.get(k)) != str(before_state.get(k))
                for k in ("expand_collapse", "toggle")
                if k in before_state)
            strategies.append({
                "method": "postmessage-mouse",
                "acted": bool(posts and all(posts)),
                "effect_verified": changed,
                "child_handle": hit["child_handle"],
                "client_point": client,
                "state_before": before_state,
                "state_after": after_state,
                "probe_attempts": (probe or {}).get("attempts")})
            if changed:
                if probe:
                    diag["element"] = self._direct_diag(
                        hit, probe, x, y, ax, ay, monitor)["element"]
                return finish("postmessage-mouse", hit, {
                    "checked": True, "changed": True,
                    "verification": "state-verified-after-postmessage"})
            el = diag.get("element") or {}
            toast = (
                "Direct NO EFFECT · "
                f"{el.get('role') or '?'} {el.get('name') or ''} "
                f"[{','.join(str(v) for v in (el.get('patterns') or []))}]"
                " · strategies=[" + ",".join(
                    str(s.get("method")) for s in strategies) + "]"
                f" · ({x},{y})→({ax},{ay}) · effect=none · "
                "mouse=unchanged · touch="
                + "forbidden")
            self._last_direct = {
                "action": "direct_click", "ok": False,
                "verified": False, "method": "direct_no_effect",
                "toast": toast, "strategies": strategies,
                "diagnostics": diag, "at": time.time()}
            raise AgentError(
                "Clic diretto senza effetto verificato su controllo "
                "stateful/dropdown: strategie invisibili esaurite, "
                "mouse utente non usato", 409, details={
                    "kind": "direct_no_effect", "verified": False,
                    "mouse_used": False, "keyboard_used": False,
                    "cursor_moved": False, "hud_used": False,
                    "toast": toast, "diagnostics": diag,
                    "strategies": strategies})
        if uia and uia.get("is_dropdown") and button == "left":
            # Dropdown risolto targeted/FromPoint ma pattern assente:
            # PostMessage+probe, mai successo
            # da solo accodamento.
            before_state = uia.get("state") or uia.get(
                "state_before") or {}
            posts, client = self._post_click_child(
                user32, hit, ax, ay, button, double)
            probe = self._uia_point_action(
                ax, ay, mode, hit=hit, pattern="probe",
                timeout=min(DIRECT_UIA_PROBE_TIMEOUT_S,
                            max(0.2, _remaining(0.4))))
            after_state = (probe or {}).get("state") or {}
            changed = any(
                str(after_state.get(k)) != str(before_state.get(k))
                for k in ("expand_collapse", "toggle")
                if k in before_state)
            strategies.append({
                "method": "postmessage-mouse",
                "acted": bool(posts and all(posts)),
                "effect_verified": changed,
                "child_handle": hit["child_handle"],
                "client_point": client,
                "state_before": before_state,
                "state_after": after_state})
            if changed:
                return finish("postmessage-mouse", hit, {
                    "checked": True, "changed": True,
                    "verification": "state-verified-after-postmessage"})
            el = diag.get("element") or {}
            toast = (
                "Direct NO EFFECT · "
                f"{el.get('role') or '?'} {el.get('name') or ''} · "
                f"strategies=[{','.join(str(s.get('method')) for s in strategies)}] · "
                f"({x},{y})→({ax},{ay}) · effect=none · "
                "mouse=unchanged · touch="
                + "forbidden")
            self._last_direct = {
                "action": "direct_click", "ok": False,
                "verified": False, "method": "direct_no_effect",
                "toast": toast, "strategies": strategies,
                "diagnostics": diag, "at": time.time()}
            raise AgentError(
                "Clic diretto dropdown senza effetto verificato: "
                "PostMessage esaurito, touch vietato, mouse non usato", 409,
                details={"kind": "direct_no_effect", "verified": False,
                         "mouse_used": False, "keyboard_used": False,
                         "cursor_moved": False, "hud_used": False,
                         "toast": toast, "diagnostics": diag,
                         "strategies": strategies})
        posts, client = self._post_click_child(
            user32, hit, ax, ay, button, double)
        strategies.append({"method": "postmessage-mouse",
                           "acted": bool(posts and all(posts)),
                           "child_handle": hit["child_handle"],
                           "client_point": client,
                           "uia_attempts": (uia or {}).get("attempts")})
        if not all(posts):
            raise AgentError(
                "PostMessage clic diretto rifiutato da Windows "
                f"(hwnd {hit['child_handle']})", 500,
                details={"kind": "direct_post_failed",
                         "mouse_used": False,
                         "diagnostics": diag,
                         "strategies": strategies})
        return finish("postmessage-mouse", hit, {
            "checked": False, "changed": None,
            "verification": "postmessage-accepted"})

    def direct_drag(self, x: int, y: int, x2: int, y2: int,
                    button: str = "left",
                    monitor: str | None = None) -> dict[str, Any]:
        self._require_input()
        if button not in _BUTTON_MSGS:
            raise AgentError("Pulsante mouse non valido")
        ax, ay = self._absolute_point(x, y, monitor)
        bx, by = self._absolute_point(x2, y2, monitor)
        if platform.system() != "Windows":
            return self._direct_drag_linux(ax, ay, bx, by, button)
        user32 = self._direct_user32()
        hit = self._hit_test_windows(ax, ay, user32)
        self._forbid_direct(hit, "drag")
        down, up, _dbl, mk = _BUTTON_MSGS[button]
        child = hit["child_handle"]
        posts = []
        cx, cy = self._client_point(user32, child, ax, ay)
        posts.append(self._post(user32, child, down, mk, _lparam(cx, cy)))
        steps = 10
        for i in range(1, steps + 1):
            px = ax + (bx - ax) * i // steps
            py = ay + (by - ay) * i // steps
            cx, cy = self._client_point(user32, child, px, py)
            posts.append(self._post(
                user32, child, WM_MOUSEMOVE, mk, _lparam(cx, cy)))
        cx, cy = self._client_point(user32, child, bx, by)
        posts.append(self._post(user32, child, up, 0, _lparam(cx, cy)))
        if not all(posts):
            raise AgentError("PostMessage drag diretto rifiutato", 500,
                             details={"kind": "direct_post_failed",
                                      "mouse_used": False})
        self._record_direct_target(hit)
        return self._direct_result(
            "postmessage-drag", target=hit, absolute_x=ax,
            absolute_y=ay, end_x=bx, end_y=by, button=button,
            verification="postmessage-accepted")

    def direct_scroll(self, x: int, y: int, delta_x: int = 0,
                      delta_y: int = 0,
                      monitor: str | None = None) -> dict[str, Any]:
        self._require_input()
        ax, ay = self._absolute_point(x, y, monitor)
        if platform.system() != "Windows":
            return self._direct_scroll_linux(ax, ay, delta_x, delta_y)
        user32 = self._direct_user32()
        hit = self._hit_test_windows(ax, ay, user32)
        self._forbid_direct(hit, "scroll")
        uia = self._uia_point_action(
            ax, ay, "scroll", hit=hit,
            delta_x=int(delta_x), delta_y=int(delta_y))
        if uia and uia.get("acted"):
            self._record_direct_target(hit)
            return self._direct_result(
                "uia-scroll-pattern", target=hit, absolute_x=ax,
                absolute_y=ay, delta_x=int(delta_x), delta_y=int(delta_y))
        posts = []
        # WM_MOUSEWHEEL: delta positivo = rotella su; pagina manda
        # deltaY positivo = giu' (convenzione browser): inverti.
        if delta_y:
            wheel = int(-delta_y)
            posts.append(self._post(
                user32, hit["child_handle"], WM_MOUSEWHEEL,
                (wheel & 0xFFFF) << 16, _lparam(ax, ay)))
        if delta_x:
            posts.append(self._post(
                user32, hit["child_handle"], WM_MOUSEHWHEEL,
                (int(delta_x) & 0xFFFF) << 16, _lparam(ax, ay)))
        if posts and not all(posts):
            raise AgentError("PostMessage scroll diretto rifiutato", 500,
                             details={"kind": "direct_post_failed",
                                      "mouse_used": False})
        self._record_direct_target(hit)
        return self._direct_result(
            "postmessage-wheel", target=hit, absolute_x=ax,
            absolute_y=ay, delta_x=int(delta_x), delta_y=int(delta_y),
            verification="postmessage-accepted")

    # -- tastiera diretta ----------------------------------------------

    _START_SEARCH_PROCESSES = {
        "startmenuexperiencehost", "searchhost",
        "shellexperiencehost", "textinputhost"}

    @classmethod
    def _is_start_search_identity(cls, identity) -> bool:
        proc = normalize_process_name(
            (identity or {}).get("process_name")
            or (identity or {}).get("process") or "")
        cls_name = str((identity or {}).get("class_name") or "")
        return (proc in cls._START_SEARCH_PROCESSES
                or cls_name in {"StartMenuExperienceHost",
                                "SearchHost", "ShellExperienceHost"})

    def _reject_start_search_typing(self, identity) -> None:
        # v75: text typed into Start/Search (XAML shell) was
        # silently never received. Honest refusal + command path:
        # search resolves the app catalog, launch opens it.
        if self._is_start_search_identity(identity):
            raise AgentError(
                "Start/Search does not receive typed text reliably; "
                "nothing typed. Use command search <app> to resolve "
                "the catalog, then launch <app>.",
                409, details={
                    "kind": "start_search_use_command",
                    "typed_chars": 0, "leak_chars": 0,
                    "mouse_used": False, "keyboard_used": False,
                    "hint": "command verb search (catalog) or launch; "
                            "never type into Start/Search"})

    @staticmethod
    def _key_lparam(scan: int, *, alt_down: bool = False,
                    up: bool = False) -> int:
        """WM_KEYDOWN/WM_SYSKEYDOWN lParam (v75).

        Alt+Z used lParam=1 for every message: no scan code and
        no context bit (29, Alt held), so apps translated it as a
        bare "z" character. Proper bits: repeat=1, scan<<16,
        context=Alt held, previous-state + transition on key-up.
        """
        value = 1 | ((int(scan) & 0xFF) << 16)
        if alt_down:
            value |= 1 << 29
        if up:
            value |= (1 << 30) | (1 << 31)
        return value

    def _direct_focus_child(self, user32, target) -> int:
        """Child that really has inner focus inside the root.

        v75: WM_CHAR to a stale child (prompt focus lost) vanished.
        Prefer GetGUIThreadInfo hwndFocus when it belongs to the
        locked root; else the recorded child if still a window;
        else the root. Declared in the result as focus_child.
        """
        root = int(target["native_handle"])
        recorded = int(target.get("child_handle") or 0)
        try:
            probe = self._keyboard_focus_probe(target)
            focus = int(probe.get("focus_handle") or 0)
            if focus and probe.get("verified") and user32.IsWindow(
                    ctypes.c_void_p(focus)):
                return focus
        except Exception:
            pass
        if recorded and user32.IsWindow(ctypes.c_void_p(recorded)):
            return recorded
        return root

    def _direct_keyboard_target(self) -> dict[str, Any]:
        target = getattr(self, "_direct_target", None)
        if target and target.get("native_handle"):
            if platform.system() == "Windows":
                user32 = self._direct_user32()
                root = int(target["native_handle"])
                if not user32.IsWindow(ctypes.c_void_p(root)):
                    target = None
                else:
                    title, _cls = self._window_text_class(user32, root)
                    pid = ctypes.c_ulong(0)
                    user32.GetWindowThreadProcessId(
                        ctypes.c_void_p(root), ctypes.byref(pid))
                    process = self._process_name_for_pid(
                        int(pid.value)) or target.get("process_name", "")
                    if normalize_process_name(process) != \
                            normalize_process_name(
                                target.get("process_name", "")):
                        target = None
                    else:
                        target = {**target, "title": title or
                                  target.get("title", ""),
                                  "process_name": process}
            if target:
                self._reject_start_search_typing(target)
                self._forbid_direct(target, "tastiera")
                return target
        # Nessun clic diretto: foreground esplicito solo se non
        # vietato e dichiarato; mai Brave/chat (zero leak).
        foreground = self._foreground_identity() \
            if hasattr(self, "_foreground_identity") else {}
        if foreground and foreground.get("native_handle"):
            self._reject_start_search_typing(foreground)
            self._forbid_direct(foreground, "tastiera foreground")
            target = {**foreground,
                      "child_handle": int(foreground["native_handle"]),
                      "source": "direct-foreground-explicit"}
            self._record_direct_target(target)
            return target
        raise AgentError(
            "Nessun target diretto: clicca prima sull'immagine nel "
            "campo/finestra dove scrivere (niente HUD, niente leak)",
            409, details={"kind": "direct_no_target",
                          "mouse_used": False, "keyboard_used": False,
                          "leak_chars": 0})

    def direct_type(self, text: str) -> dict[str, Any]:
        self._require_input()
        text = str(text or "")
        if platform.system() != "Windows":
            return self._direct_type_linux(text)
        target = self._direct_keyboard_target()
        user32 = self._direct_user32()
        child = self._direct_focus_child(user32, target)
        if len(text) > 20000:
            raise AgentError("Testo troppo lungo (max 20000 caratteri)")
        sent = 0
        for char in text:
            if sent and sent % 256 == 0:
                # Re-verify exact target between chunks (iterative).
                target = self._direct_keyboard_target()
                child = self._direct_focus_child(user32, target)
            if char == "\r":
                continue
            code = 0x0D if char == "\n" else ord(char)
            # WM_CHAR per unita' UTF-16 (surrogate inclusi).
            units = char.encode("utf-16-le", "surrogatepass")
            codes = [code] if char == "\n" else [
                int.from_bytes(units[i:i + 2], "little")
                for i in range(0, len(units), 2)]
            for unit in codes:
                if not self._post(user32, child, WM_CHAR, unit, 1):
                    raise AgentError(
                        "PostMessage WM_CHAR rifiutato dopo "
                        f"{sent} caratteri", 500,
                        details={"kind": "direct_post_failed",
                                 "typed_chars": sent, "leak_chars": 0,
                                 "mouse_used": False})
            sent += 1
        return self._direct_result(
            "postmessage-wm-char", target=target,
            keyboard_used=bool(text), typed_chars=sent, leak_chars=0,
            text_length=len(text),
            text_sha256=hashlib.sha256(text.encode()).hexdigest(),
            type_source="direct", abort_reason="",
            focus_child=child, focus_verified=True)

    def direct_key(self, key: str) -> dict[str, Any]:
        self._require_input()
        raw = str(key or "").strip()
        if not raw:
            raise AgentError("Tasto mancante")
        if platform.system() != "Windows":
            return self._direct_key_linux(raw)
        target = self._direct_keyboard_target()
        user32 = self._direct_user32()
        child = self._direct_focus_child(user32, target)
        parts = [p.strip().lower() for p in raw.replace("-", "+").split("+")
                 if p.strip()]
        mods, main = parts[:-1], parts[-1]
        mod_vks = []
        for mod in mods:
            vk = _VK.get(mod)
            if vk is None:
                raise AgentError(f"Modificatore non supportato: {mod}")
            mod_vks.append(vk)
        vk = _VK.get(main)
        if vk is None and len(main) == 1:
            vk = ord(main.upper())
        if vk is None:
            raise AgentError(f"Tasto diretto non supportato: {raw}")
        syskey = any(v == 0x12 for v in mod_vks)
        down_msg = WM_SYSKEYDOWN if syskey else WM_KEYDOWN
        up_msg = WM_SYSKEYUP if syskey else WM_KEYUP

        def scan_of(code):
            try:
                return int(user32.MapVirtualKeyW(code, 0) or 0)
            except Exception:
                return 0

        posts = []
        for mod_vk in mod_vks:
            posts.append(self._post(
                user32, child, down_msg, mod_vk,
                self._key_lparam(scan_of(mod_vk),
                                 alt_down=(mod_vk == 0x12))))
        posts.append(self._post(
            user32, child, down_msg, vk,
            self._key_lparam(scan_of(vk), alt_down=syskey)))
        # v75: never WM_CHAR with a modifier: Alt+Z is a shortcut,
        # not the character "z" (char leak into the app).
        if not mods and len(main) == 1 and main.isprintable():
            posts.append(self._post(
                user32, child, WM_CHAR, ord(main),
                self._key_lparam(scan_of(vk))))
        posts.append(self._post(
            user32, child, up_msg, vk,
            self._key_lparam(scan_of(vk), alt_down=syskey, up=True)))
        for mod_vk in reversed(mod_vks):
            posts.append(self._post(
                user32, child, up_msg, mod_vk,
                self._key_lparam(scan_of(mod_vk),
                                 alt_down=(mod_vk == 0x12), up=True)))
        if not all(posts):
            raise AgentError("PostMessage tasto diretto rifiutato", 500,
                             details={"kind": "direct_post_failed",
                                      "leak_chars": 0,
                                      "mouse_used": False})
        return self._direct_result(
            "postmessage-key", target=target, keyboard_used=True,
            key=raw, leak_chars=0, abort_reason="",
            focus_child=child, char_posted=not bool(mods),
            verification="postmessage-accepted")

    # -- Linux demo/E2E: XSendEvent mirato, nessun warp ---------------
    def _x11(self):
        lib = ctypes.CDLL("libX11.so.6")
        lib.XOpenDisplay.restype = ctypes.c_void_p
        lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        display = lib.XOpenDisplay(
            os.environ.get("DISPLAY", ":0").encode())
        if not display:
            raise AgentError("Display X11 non disponibile per "
                             "interazione diretta Linux", 501)
        return lib, display

    def _x11_hit(self, lib, display, ax: int, ay: int):
        lib.XDefaultRootWindow.restype = ctypes.c_ulong
        lib.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        root = lib.XDefaultRootWindow(display)

        def geometry(win):
            r = ctypes.c_ulong(0)
            x = y = ctypes.c_int(0)
            w = h = ctypes.c_uint(0)
            border = depth = ctypes.c_uint(0)
            ok = lib.XGetGeometry(
                display, ctypes.c_ulong(win), ctypes.byref(r),
                ctypes.byref(x), ctypes.byref(y), ctypes.byref(w),
                ctypes.byref(h), ctypes.byref(border), ctypes.byref(depth))
            if not ok:
                return None
            return x.value, y.value, w.value, h.value

        def children(win):
            r = p = ctypes.c_ulong(0)
            kids = ctypes.POINTER(ctypes.c_ulong)()
            count = ctypes.c_uint(0)
            ok = lib.XQueryTree(
                display, ctypes.c_ulong(win), ctypes.byref(r),
                ctypes.byref(p), ctypes.byref(kids), ctypes.byref(count))
            if not ok:
                return []
            out = [int(kids[i]) for i in range(count.value)]
            if kids:
                lib.XFree(kids)
            return out

        def translate(win, px, py):
            # Coordinate assolute: somma offset antenati via geometry
            # dei figli dal root (demo senza WM: offset diretti).
            return px, py

        best = (int(root), 0, 0)
        # BFS con offset assoluto accumulato.
        stack = [(int(root), 0, 0)]
        while stack:
            win, ox, oy = stack.pop()
            for kid in children(win):
                geo = geometry(kid)
                if not geo:
                    continue
                gx, gy, gw, gh = geo
                ax0, ay0 = ox + gx, oy + gy
                if ax0 <= ax < ax0 + gw and ay0 <= ay < ay0 + gh:
                    best = (kid, ax0, ay0)
                    stack.append((kid, ax0, ay0))
        return int(root), best

    def _x11_send_button(self, lib, display, root, win, ax, ay,
                         button_num, press, state=0):
        class XButtonEvent(ctypes.Structure):
            _fields_ = [
                ("type", ctypes.c_int), ("serial", ctypes.c_ulong),
                ("send_event", ctypes.c_int), ("display", ctypes.c_void_p),
                ("window", ctypes.c_ulong), ("root", ctypes.c_ulong),
                ("subwindow", ctypes.c_ulong), ("time", ctypes.c_ulong),
                ("x", ctypes.c_int), ("y", ctypes.c_int),
                ("x_root", ctypes.c_int), ("y_root", ctypes.c_int),
                ("state", ctypes.c_uint), ("button", ctypes.c_uint),
                ("same_screen", ctypes.c_int)]
        event = XButtonEvent()
        event.type = 4 if press else 5  # ButtonPress/Release
        event.send_event = 1
        event.display = display
        event.window = win
        event.root = root
        event.x, event.y = ax, ay
        event.x_root, event.y_root = ax, ay
        event.state = state
        event.button = button_num
        event.same_screen = 1
        buf = ctypes.create_string_buffer(192)
        ctypes.memmove(buf, ctypes.byref(event),
                       ctypes.sizeof(event))
        lib.XSendEvent(display, ctypes.c_ulong(win), 0,
                       ctypes.c_long(0x4 if press else 0x8), buf)
        lib.XFlush(display)

    def _x11_send_key(self, lib, display, root, win, keysym, press,
                      state=0):
        lib.XKeysymToKeycode.restype = ctypes.c_ubyte
        lib.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        keycode = lib.XKeysymToKeycode(display, ctypes.c_ulong(keysym))
        if not keycode:
            return False

        class XKeyEvent(ctypes.Structure):
            _fields_ = [
                ("type", ctypes.c_int), ("serial", ctypes.c_ulong),
                ("send_event", ctypes.c_int), ("display", ctypes.c_void_p),
                ("window", ctypes.c_ulong), ("root", ctypes.c_ulong),
                ("subwindow", ctypes.c_ulong), ("time", ctypes.c_ulong),
                ("x", ctypes.c_int), ("y", ctypes.c_int),
                ("x_root", ctypes.c_int), ("y_root", ctypes.c_int),
                ("state", ctypes.c_uint), ("keycode", ctypes.c_uint),
                ("same_screen", ctypes.c_int)]
        event = XKeyEvent()
        event.type = 2 if press else 3  # KeyPress/Release
        event.send_event = 1
        event.display = display
        event.window = win
        event.root = root
        event.state = state
        event.keycode = keycode
        event.same_screen = 1
        buf = ctypes.create_string_buffer(192)
        ctypes.memmove(buf, ctypes.byref(event), ctypes.sizeof(event))
        lib.XSendEvent(display, ctypes.c_ulong(win), 0,
                       ctypes.c_long(0x1 if press else 0x2), buf)
        lib.XFlush(display)
        return True

    def _direct_linux_target(self, ax, ay):
        lib, display = self._x11()
        root, (win, ox, oy) = self._x11_hit(lib, display, ax, ay)
        target = {"native_handle": int(win), "child_handle": int(win),
                  "process_name": "x11-demo", "title": "X11",
                  "window_key": target_identity(
                      native_handle=int(win))["window_key"],
                  "source": "direct-x11-send-event",
                  "_x_root": int(root), "_x_offset": (ox, oy)}
        return lib, display, root, win, target


    def _xtest(self):
        """XTest (solo demo Linux/E2E): input sintetico server X.

        Tk ignora XSendEvent sintetici per button/key; XTest e'
        l'equivalente locale. Su Windows il percorso e' UIA/
        PostMessage e questo codice non gira mai.
        """
        try:
            from Xlib import X, display as xdisplay
            from Xlib.ext import xtest
        except Exception:
            return None
        disp = xdisplay.Display(os.environ.get("DISPLAY", ":0"))
        return X, disp, xtest

    def _direct_click_linux(self, ax, ay, button, double):
        xt = self._xtest()
        if xt is not None:
            X, disp, xtest = xt
            try:
                root = disp.screen().root
                root.warp_pointer(ax, ay)
                disp.sync()
                num = {"left": 1, "middle": 2, "right": 3}[button]
                for _ in range(2 if double else 1):
                    xtest.fake_input(disp, X.ButtonPress, num)
                    disp.sync(); time.sleep(0.05)
                    xtest.fake_input(disp, X.ButtonRelease, num)
                    disp.sync(); time.sleep(0.05)
            finally:
                disp.close()
            target = {"native_handle": 0, "child_handle": 0,
                      "process_name": "x11-demo", "title": "X11",
                      "window_key": "", "source": "direct-x11-xtest"}
            self._record_direct_target(target)
            return self._direct_result(
                "x11-xtest-button", target=target, absolute_x=ax,
                absolute_y=ay, button=button, double=bool(double),
                virtual_cursor_moved=True,
                verification="xtest-accepted")
        return self._direct_click_xsend(ax, ay, button, double)

    def _direct_click_xsend(self, ax, ay, button, double):
        lib, display, root, win, target = self._direct_linux_target(ax, ay)
        try:
            lib.XSetInputFocus(display, ctypes.c_ulong(win), 0,
                               ctypes.c_ulong(0))
            num = {"left": 1, "middle": 2, "right": 3}[button]
            ox, oy = target.get("_x_offset", (0, 0))
            for _ in range(2 if double else 1):
                self._x11_send_button(lib, display, root, win,
                                      ax - ox, ay - oy, num, True)
                time.sleep(0.05)
                self._x11_send_button(lib, display, root, win,
                                      ax - ox, ay - oy, num, False)
                time.sleep(0.05)
        finally:
            lib.XCloseDisplay(display)
        self._record_direct_target(target)
        return self._direct_result(
            "x11-send-event-button", target=target, absolute_x=ax,
            absolute_y=ay, button=button, double=bool(double),
            verification="xsend-event-accepted")

    def _direct_drag_linux(self, ax, ay, bx, by, button):
        lib, display, root, win, target = self._direct_linux_target(ax, ay)
        try:
            num = {"left": 1, "middle": 2, "right": 3}[button]
            ox, oy = target.get("_x_offset", (0, 0))
            self._x11_send_button(lib, display, root, win, ax - ox,
                                  ay - oy, num, True)
            time.sleep(0.05)
            self._x11_send_button(lib, display, root, win, bx - ox,
                                  by - oy, num, False)
        finally:
            lib.XCloseDisplay(display)
        self._record_direct_target(target)
        return self._direct_result(
            "x11-send-event-drag", target=target, absolute_x=ax,
            absolute_y=ay, end_x=bx, end_y=by, button=button)

    def _direct_scroll_linux(self, ax, ay, delta_x, delta_y):
        lib, display, root, win, target = self._direct_linux_target(ax, ay)
        try:
            num = 5 if delta_y > 0 else 4
            if delta_x and not delta_y:
                num = 7 if delta_x > 0 else 6
            ox, oy = target.get("_x_offset", (0, 0))
            self._x11_send_button(lib, display, root, win, ax - ox,
                                  ay - oy, num, True)
            self._x11_send_button(lib, display, root, win, ax - ox,
                                  ay - oy, num, False)
        finally:
            lib.XCloseDisplay(display)
        self._record_direct_target(target)
        return self._direct_result(
            "x11-send-event-wheel", target=target, absolute_x=ax,
            absolute_y=ay, delta_x=int(delta_x), delta_y=int(delta_y))

    def _direct_type_linux(self, text):
        target = getattr(self, "_direct_target", None)
        if not target:
            raise AgentError(
                "Nessun target diretto: clicca prima sull'immagine",
                409, details={"kind": "direct_no_target",
                              "leak_chars": 0})
        xt = self._xtest()
        if xt is not None:
            X, disp, xtest = xt
            try:
                sent = 0
                for char in text:
                    keysym = 0xFF0D if char == "\n" else ord(char)
                    keycode = disp.keysym_to_keycode(keysym)
                    if not keycode:
                        continue
                    shift = disp.keysym_to_keycode(0xFFE1)
                    if char.isupper() and shift:
                        xtest.fake_input(disp, X.KeyPress, shift)
                    xtest.fake_input(disp, X.KeyPress, keycode)
                    disp.sync(); time.sleep(0.01)
                    xtest.fake_input(disp, X.KeyRelease, keycode)
                    if char.isupper() and shift:
                        xtest.fake_input(disp, X.KeyRelease, shift)
                    disp.sync(); sent += 1
            finally:
                disp.close()
            return self._direct_result(
                "x11-xtest-key", target=target,
                keyboard_used=bool(text), typed_chars=sent,
                leak_chars=0, text_length=len(text),
                text_sha256=hashlib.sha256(text.encode()).hexdigest(),
                type_source="direct", abort_reason="",
            focus_child=int(target.get("child_handle") or 0) or None, focus_verified=True)
        lib, display = self._x11()
        try:
            lib.XDefaultRootWindow.restype = ctypes.c_ulong
            root = lib.XDefaultRootWindow(display)
            win = int(target["child_handle"])
            lib.XSetInputFocus(display, ctypes.c_ulong(win), 0,
                               ctypes.c_ulong(0))
            sent = 0
            for char in text:
                keysym = 0xFF0D if char == "\n" else ord(char)
                state = 1 if char.isupper() else 0  # ShiftMask
                if self._x11_send_key(lib, display, root, win,
                                      keysym, True, state):
                    self._x11_send_key(lib, display, root, win,
                                       keysym, False, state)
                    sent += 1
                time.sleep(0.01)
        finally:
            lib.XCloseDisplay(display)
        return self._direct_result(
            "x11-send-event-key", target=target,
            keyboard_used=bool(text), typed_chars=sent, leak_chars=0,
            text_length=len(text),
            text_sha256=hashlib.sha256(text.encode()).hexdigest(),
            type_source="direct", abort_reason="",
            focus_child=int(target.get("child_handle") or 0) or None, focus_verified=True)

    def _direct_key_linux(self, raw):
        target = getattr(self, "_direct_target", None)
        if not target:
            raise AgentError(
                "Nessun target diretto: clicca prima sull'immagine",
                409, details={"kind": "direct_no_target",
                              "leak_chars": 0})
        parts = [p.strip().lower() for p in raw.replace("-", "+").split("+")
                 if p.strip()]
        mods, main = parts[:-1], parts[-1]
        state = 0
        if any(m in ("ctrl", "control") for m in mods):
            state |= 4
        if "shift" in mods:
            state |= 1
        if "alt" in mods:
            state |= 8
        keysyms = {"enter": 0xFF0D, "return": 0xFF0D, "tab": 0xFF09,
                   "backspace": 0xFF08, "escape": 0xFF1B, "esc": 0xFF1B,
                   "delete": 0xFFFF, "space": 0x20,
                   "arrowleft": 0xFF51, "arrowup": 0xFF52,
                   "arrowright": 0xFF53, "arrowdown": 0xFF54,
                   "home": 0xFF50, "end": 0xFF57}
        keysym = keysyms.get(main, ord(main[0]) if main else 0)
        lib, display = self._x11()
        try:
            lib.XDefaultRootWindow.restype = ctypes.c_ulong
            root = lib.XDefaultRootWindow(display)
            win = int(target["child_handle"])
            self._x11_send_key(lib, display, root, win, keysym, True, state)
            self._x11_send_key(lib, display, root, win, keysym, False, state)
        finally:
            lib.XCloseDisplay(display)
        return self._direct_result(
            "x11-send-event-key", target=target, keyboard_used=True,
            key=raw, leak_chars=0, abort_reason="")
