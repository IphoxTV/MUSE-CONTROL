"""Shell, desktop, windows and taskbar behaviour for LocalAgent.

Methods are moved verbatim from LocalAgent; the mixin is not usable
standalone and relies on LocalAgent state initialised in agent.py.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
import ctypes
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time

from muse_win32_types import GUID, POINT as _POINT, RECT
from muse_agent_common import (
    AgentError, REGISTRY_FILE_SUFFIXES, REGISTRY_TOOL_BASENAMES,
    SCRIPT_LIKE_SUFFIXES, SHELL_INTERPRETER_BASENAMES, _clean_powershell_error,
    _powershell_file_command, canonical_window_key, child_env,
    clamp_window_rect_to_monitor, launch_working_directory,
    normalize_process_name,
    parse_window_key, path_policy,
    registry_touch_detected, x11_window_class,
)



# -- Contratto target unico v45 --------------------------------------
# target_identity: {native_handle, process_name, title, window_key}
# risultato: target / foreground_before / foreground_after /
# abort_reason / typed_chars. Stessi nomi in input/agent/contratto
# (coordinatore) e qui (semantic/AltTab/menu/helper riusabile).
_FORBIDDEN_INPUT_PROCESSES = {
    "brave", "chrome", "msedge", "firefox", "opera", "vivaldi",
    "telegram", "telegramdesktop", "whatsapp", "discord", "slack",
    "teams", "ms-teams", "microsoftteams", "signal", "messenger",
    "skype",
}
_FORBIDDEN_INPUT_TITLE_MARKERS = (
    "muse//control", "whatsapp", "telegram", "discord", "slack",
    "microsoft teams", "messenger", "chatgpt", "claude.ai",
)


def target_identity(window: Any = None, *, native_handle: Any = None,
                    process_name: Any = None, title: Any = None,
                    window_key: Any = None) -> dict[str, Any]:
    """Identita' finestra contratto: esattamente le 4 chiavi v45."""
    data = window if isinstance(window, dict) else {}
    handle = native_handle
    if handle is None:
        handle = data.get("native_handle", data.get("handle"))
    key = window_key if window_key is not None else data.get("window_key")
    if not handle and key:
        handle = parse_window_key(key)
    try:
        handle = int(handle or 0)
    except (TypeError, ValueError):
        handle = 0
    proc = process_name if process_name is not None else data.get(
        "process_name", data.get("process", ""))
    text = title if title is not None else data.get(
        "title", data.get("name", ""))
    return {
        "native_handle": handle or None,
        "process_name": str(proc or ""),
        "title": str(text or ""),
        "window_key": canonical_window_key(handle) or str(key or ""),
    }


def forbidden_input_reason(identity: Any) -> str:
    """Abort se foreground/target e' Brave/chat/MUSE//CONTROL."""
    ident = target_identity(identity)
    if "muse//control" in ident["title"].lower():
        return "foreground_is_control"
    if normalize_process_name(ident["process_name"]) in \
            _FORBIDDEN_INPUT_PROCESSES:
        return "foreground_is_browser_or_chat"
    if any(marker in ident["title"].lower()
           for marker in _FORBIDDEN_INPUT_TITLE_MARKERS):
        return "foreground_is_browser_or_chat"
    return ""


def validate_locked_input_target(
        locked_target: Any, foreground: Any) -> dict[str, Any]:
    """Target esplicito bloccato vs foreground, verificato ora.

    Mai foreground generico: servono hwnd+processo+titolo+window_key
    espliciti e foreground identico (handle, processo normalizzato,
    titolo) e non Brave/chat/controllo. Fisico armato non basta.
    """
    target = target_identity(locked_target)
    fg = target_identity(foreground)
    reason = ""
    if not target["native_handle"]:
        reason = "target_identity_missing_handle"
    elif not target["process_name"] or not target["title"] \
            or not target["window_key"]:
        reason = "target_identity_incomplete"
    elif parse_window_key(target["window_key"]) != \
            target["native_handle"]:
        reason = "target_window_key_mismatch"
    elif forbidden_input_reason(target):
        reason = forbidden_input_reason(target).replace(
            "foreground_", "target_", 1)
    elif not fg["native_handle"]:
        reason = "foreground_unknown"
    elif forbidden_input_reason(fg):
        reason = forbidden_input_reason(fg)
    elif fg["native_handle"] != target["native_handle"]:
        reason = "foreground_changed"
    elif normalize_process_name(fg["process_name"]) != \
            normalize_process_name(target["process_name"]):
        reason = "foreground_process_mismatch"
    # Titolo dinamico non abortisce a hwnd+processo uguali.
    return {"ok": not reason, "target": target,
            "foreground_before": fg, "foreground_after": fg,
            "abort_reason": reason, "typed_chars": 0}


def type_chunks_with_locked_target(
        text: str, locked_target: Any, foreground_probe,
        chunk_writer, chunk_size: int = 8) -> dict[str, Any]:
    """Digita a chunk solo con target bloccato verificato.

    Probe immediatamente prima di ogni chunk e subito dopo: se il
    foreground cambia (o diventa Brave/chat/controllo) abortisce il
    resto, mai leak nelle altre chat. ``chunk_writer(chunk)`` ritorna
    i caratteri inseriti (o None = tutti). Helper riusabile per
    muse_agent_input: il writer e' il suo SendInput per-chunk.
    """
    target = target_identity(locked_target)
    size = max(1, min(16, int(chunk_size or 8)))
    typed = 0
    foreground_before = target_identity(foreground_probe())
    foreground_after = foreground_before
    abort_reason = ""
    chunks = [text[i:i + size] for i in range(0, len(text), size)]
    for chunk in chunks:
        check = validate_locked_input_target(
            target, foreground_probe())
        foreground_after = check["foreground_after"]
        if not check["ok"]:
            abort_reason = check["abort_reason"]
            break
        sent = chunk_writer(chunk)
        typed += len(chunk) if sent is None else int(sent)
        check = validate_locked_input_target(
            target, foreground_probe())
        foreground_after = check["foreground_after"]
        if not check["ok"]:
            # Chunk partito con foreground verificato; il resto no.
            abort_reason = check["abort_reason"]
            break
    else:
        if not chunks:
            check = validate_locked_input_target(
                target, foreground_probe())
            foreground_after = check["foreground_after"]
            abort_reason = check["abort_reason"]
    return {"target": target,
            "foreground_before": foreground_before,
            "foreground_after": foreground_after,
            "abort_reason": abort_reason,
            "typed_chars": typed,
            "text_length": len(text),
            "verified": not abort_reason and typed == len(text),
            "keyboard_used": typed > 0,
            "input_mode": "physical-sendinput-locked-target"}


def key_with_locked_target(key: str, locked_target: Any,
                           foreground_probe,
                           key_writer) -> dict[str, Any]:
    """Tasto singolo con stessa guard del type (mai generico)."""
    target = target_identity(locked_target)
    foreground_before = target_identity(foreground_probe())
    check = validate_locked_input_target(target, foreground_before)
    if not check["ok"]:
        return {"target": target, "key": key,
                "foreground_before": foreground_before,
                "foreground_after": foreground_before,
                "abort_reason": check["abort_reason"],
                "typed_chars": 0, "verified": False,
                "keyboard_used": False}
    key_writer(key)
    foreground_after = target_identity(foreground_probe())
    check = validate_locked_input_target(target, foreground_after)
    return {"target": target, "key": key,
            "foreground_before": foreground_before,
            "foreground_after": foreground_after,
            "abort_reason": check["abort_reason"],
            "typed_chars": 0, "verified": check["ok"],
            "keyboard_used": True}





class ShellMixin:
    _POINT = _POINT  # tipo unico muse_win32_types (InputMixin)
    # Helper contratto target (stessi nomi del coordinatore input).
    _target_identity = staticmethod(target_identity)
    _forbidden_input_reason = staticmethod(forbidden_input_reason)
    _validate_locked_input_target = staticmethod(
        validate_locked_input_target)
    _type_chunks_with_locked_target = staticmethod(
        type_chunks_with_locked_target)
    _key_with_locked_target = staticmethod(key_with_locked_target)

    def _foreground_identity(self) -> dict[str, Any]:
        """Foreground ora come target_identity (indicatore chiaro)."""
        try:
            windows = self.list_windows()
        except Exception:
            windows = []
        foreground = next(
            (w for w in windows
             if isinstance(w, dict) and w.get("foreground")), None)
        if foreground is not None:
            return target_identity(foreground)
        handle = 0
        if platform.system() == "Windows":
            try:
                handle = int(
                    ctypes.windll.user32.GetForegroundWindow() or 0)
            except Exception:
                handle = 0
        return target_identity(native_handle=handle or None)

    @staticmethod
    def _contract_fields(target: Any = None, foreground_before: Any = None,
                         foreground_after: Any = None,
                         abort_reason: str = "",
                         typed_chars: int = 0) -> dict[str, Any]:
        """Campi risultato contratto v45, nomi unici ovunque."""
        return {"target": target_identity(target),
                "foreground_before": target_identity(foreground_before),
                "foreground_after": target_identity(foreground_after),
                "abort_reason": str(abort_reason or ""),
                "typed_chars": int(typed_chars or 0)}

    @staticmethod
    def _classify_shell_window(class_name: str, process_name: str,
                               visible: bool, width: int, height: int,
                               cloaked: bool = False,
                               foreground: bool = False,
                               title: str = "") -> str | None:
        """Superficie shell da classe+processo (Win11 XAML: classe
        generica CoreWindow, processo affidabile). None = non shell
        aperta: finestre cloaked/piccole sono host in attesa, non menu."""
        cls0 = str(class_name or "")
        # Menu/popup noti anche piccoli (sottomenu Nuovo): soglia bassa.
        if cls0 == "#32768" or "popupwindowsitebridge" in cls0.lower():
            if not visible or cloaked or width < 40 or height < 24:
                return None
            return "menu"
        cls = cls0
        proc = normalize_process_name(process_name)
        # v62 detector: Start host foreground puo' essere cloaked
        # durante animazione; foreground+processo e' segnale forte.
        if proc == "startmenuexperiencehost" or cls == "StartMenuExperienceHost":
            if foreground and width >= 80 and height >= 60:
                return "start"
            if visible and not cloaked and width >= 120 and height >= 80:
                return "start"
            return None
        if not visible or cloaked or width < 120 or height < 80:
            return None
        if cls == "#32768" or "popupwindowsitebridge" in cls.lower():
            return "menu"
        if proc == "startmenuexperiencehost" or cls == "StartMenuExperienceHost":
            return "start"
        if proc == "searchhost":
            return "shell" if width >= 200 and height >= 120 else None
        if proc in {"shellexperiencehost", "widgets",
                    "textinputhost"} or cls in {
                        "ShellExperienceHost", "XamlExplorerHostIslandWindow"}:
            if width >= 300 and height >= 200:
                return "shell"
            return None
        return None

    @staticmethod
    def _is_shell_or_control_window(class_name: str, process_name: str,
                                    title: str = "") -> bool:
        """Taskbar/Start/menu/Brave-controllo: mai target Porta qui.

        Classe generica CoreWindow inclusa via processo: senza il
        processo, l'host Start Win11 risultava una finestra normale
        spostabile quando lo scan UIA non lo annotava.
        """
        cls = str(class_name or "")
        proc = normalize_process_name(process_name)
        if cls in {"Progman", "WorkerW", "Shell_TrayWnd",
                   "Shell_SecondaryTrayWnd",
                   "NotifyIconOverflowWindow", "ShellExperienceHost",
                   "StartMenuExperienceHost", "SearchHost", "Widgets",
                   "WidgetBoard", "SearchMenuExperienceHost",
                   "#32768", "ComboLBox", "tooltips_class32",
                   "Microsoft.UI.Content.PopupWindowSiteBridge",
                   "XamlExplorerHostIslandWindow"}:
            return True
        if proc in {"searchhost", "widgets", "widgetservice",
                    "startmenuexperiencehost", "shellexperiencehost",
                    "textinputhost"}:
            return True
        return "muse//control" in str(title or "").lower()

    @staticmethod
    def _win32_prototypes(user32: Any) -> None:
        """Prototipi handle-sized: senza, ctypes tronca HWND x64 a
        c_int e le chiamate su handle grandi falliscono/overflow."""
        vp = ctypes.c_void_p
        specs = {
            "GetForegroundWindow": (vp, []),
            "IsWindow": (ctypes.c_bool, [vp]),
            "IsWindowVisible": (ctypes.c_bool, [vp]),
            "IsZoomed": (ctypes.c_bool, [vp]),
            "IsIconic": (ctypes.c_bool, [vp]),
            "GetAncestor": (vp, [vp, ctypes.c_uint]),
            "SetForegroundWindow": (ctypes.c_bool, [vp]),
            "BringWindowToTop": (ctypes.c_bool, [vp]),
            "AllowSetForegroundWindow": (ctypes.c_bool,
                                         [ctypes.c_ulong]),
            "SetActiveWindow": (vp, [vp]),
            "SetFocus": (vp, [vp]),
            "ShowWindow": (ctypes.c_bool, [vp, ctypes.c_int]),
            "SetWindowPos": (ctypes.c_bool,
                             [vp, vp, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int, ctypes.c_int, ctypes.c_uint]),
            "FindWindowW": (vp, [ctypes.c_wchar_p, ctypes.c_wchar_p]),
            "FindWindowExW": (vp, [vp, vp, ctypes.c_wchar_p,
                                   ctypes.c_wchar_p]),
            "GetWindowTextLengthW": (ctypes.c_int, [vp]),
            "GetSystemMetrics": (ctypes.c_int, [ctypes.c_int]),
            "MapVirtualKeyW": (ctypes.c_uint,
                               [ctypes.c_uint, ctypes.c_uint]),
            "GetWindowRect": (ctypes.c_bool, [vp, vp]),
            "GetClassNameW": (ctypes.c_int,
                              [vp, ctypes.c_wchar_p, ctypes.c_int]),
            "GetWindowTextW": (ctypes.c_int,
                               [vp, ctypes.c_wchar_p, ctypes.c_int]),
            "GetWindowThreadProcessId": (ctypes.c_ulong,
                                         [vp, ctypes.POINTER(ctypes.c_ulong)]),
            # WindowFromPoint(POINT): UNA struct, non due long.
            # Il prototipo a 2 argomenti era il vero
            # "takes 2 arguments" v38 (ordine-dipendente).
            "WindowFromPoint": (vp, [_POINT]),
            "PostMessageW": (ctypes.c_bool,
                             [vp, ctypes.c_uint, vp, vp]),
            "EnumWindows": (ctypes.c_bool, [vp, vp]),
            "AttachThreadInput": (ctypes.c_bool,
                                  [ctypes.c_ulong, ctypes.c_ulong,
                                   ctypes.c_bool]),
            "GetCursorPos": (ctypes.c_bool, [vp]),
            "SetCursorPos": (ctypes.c_bool,
                             [ctypes.c_int, ctypes.c_int]),
        }
        for name, (restype, argtypes) in specs.items():
            try:
                fn = getattr(user32, name)
                fn.restype = restype
                fn.argtypes = argtypes
            except Exception:
                pass


    def _activate_window_hwnd(
            self, native_handle: int, *, timeout: float = 1.5,
            restore: bool = True, user32: Any = None,
            kernel32: Any = None) -> dict[str, Any]:
        """Attiva una finestra hwnd contro il foreground lock (v53).

        Causa prova reale v52: SetForegroundWindow nudo da un
        processo background viene rifiutato e Brave resta
        foreground; Digita abortiva correttamente a zero leak ma
        il target non diventava mai attivo. Sequenza lecita:
        AllowSetForegroundWindow(pid target + ASFW_ANY),
        AttachThreadInput del thread corrente ai thread foreground
        e target (detach solo degli attach riusciti, sempre),
        restore se minimizzata, BringWindowToTop,
        SetForegroundWindow, SetActiveWindow, verifica polling
        GetForegroundWindow == root target. Mai mouse/tastiera.
        """
        result: dict[str, Any] = {
            "verified": False, "method": "win32-activate-hwnd",
            "native_handle": int(native_handle or 0),
            "root_handle": None, "foreground_before": None,
            "foreground_after": None, "already_foreground": False,
            "allow_set_foreground": [], "attach_thread_input": [],
            "bring_window_to_top": None, "set_foreground_ok": None,
            "set_active_window": None, "attempts": 0,
            "mouse_used": False, "keyboard_used": False,
            "input_mode": "win32-api", "abort_reason": "",
        }
        if platform.system() != "Windows" and user32 is None:
            result["abort_reason"] = "activation_unavailable"
            return result
        try:
            user32 = user32 or ctypes.windll.user32
            kernel32 = kernel32 or ctypes.windll.kernel32
            self._win32_prototypes(user32)
            hwnd = int(native_handle or 0)
            if not hwnd or not user32.IsWindow(hwnd):
                result["abort_reason"] = "window_not_found"
                return result
            root = int(user32.GetAncestor(hwnd, 2) or hwnd)  # GA_ROOT
            if not root or not user32.IsWindow(root):
                root = hwnd
            result["root_handle"] = root
            foreground_before = int(user32.GetForegroundWindow() or 0)
            result["foreground_before"] = foreground_before or None
            result["foreground_after"] = foreground_before or None
            if foreground_before in (hwnd, root):
                result.update({"verified": True,
                               "already_foreground": True})
                return result
            pid = ctypes.c_ulong(0)
            target_thread = int(user32.GetWindowThreadProcessId(
                root, ctypes.byref(pid)) or 0)
            foreground_thread = 0
            if foreground_before:
                fg_pid = ctypes.c_ulong(0)
                foreground_thread = int(
                    user32.GetWindowThreadProcessId(
                        foreground_before, ctypes.byref(fg_pid)) or 0)
            current_thread = int(kernel32.GetCurrentThreadId())
            result["target_pid"] = int(pid.value) or None
            result["target_thread"] = target_thread or None
            result["foreground_thread"] = foreground_thread or None
            attached: list[int] = []
            deadline = time.monotonic() + max(0.1, float(timeout))
            try:
                for thread in (foreground_thread, target_thread):
                    if thread and thread != current_thread \
                            and thread not in attached:
                        ok = bool(user32.AttachThreadInput(
                            current_thread, thread, True))
                        result["attach_thread_input"].append(
                            {"thread": thread, "attached": ok})
                        if ok:
                            attached.append(thread)
                if restore and user32.IsIconic(root):
                    user32.ShowWindow(root, 9)  # SW_RESTORE
                else:
                    user32.ShowWindow(root, 5)  # SW_SHOW
                while True:
                    result["attempts"] += 1
                    for grant in (int(pid.value), 0xFFFFFFFF):
                        if not grant:
                            continue
                        try:
                            granted = bool(
                                user32.AllowSetForegroundWindow(grant))
                        except Exception:
                            granted = False
                        result["allow_set_foreground"].append(
                            {"pid": grant, "granted": granted})
                    result["bring_window_to_top"] = bool(
                        user32.BringWindowToTop(root))
                    result["set_foreground_ok"] = bool(
                        user32.SetForegroundWindow(root))
                    try:
                        active = user32.SetActiveWindow(root)
                        result["set_active_window"] = (
                            int(active) if active else None)
                    except Exception:
                        result["set_active_window"] = None
                    # Verifica reale, non il ritorno API: il lock
                    # puo' rifiutare in silenzio (foreground Brave).
                    while time.monotonic() < deadline:
                        foreground_after = int(
                            user32.GetForegroundWindow() or 0)
                        result["foreground_after"] = (
                            foreground_after or None)
                        if foreground_after in (hwnd, root):
                            result["verified"] = True
                            return result
                        if result["attempts"] >= 2:
                            time.sleep(0.05)
                        else:
                            # Primo tentativo: breve attesa poi
                            # secondo giro completo Allow+attach
                            # gia' attivo+Bring/SetForeground.
                            time.sleep(0.05)
                            if time.monotonic() >= min(
                                    deadline,
                                    time.monotonic() + 0.0):
                                pass
                            break
                    if result["attempts"] >= 2 or \
                            time.monotonic() >= deadline:
                        break
                    time.sleep(0.1)
            finally:
                for thread in reversed(attached):
                    try:
                        user32.AttachThreadInput(
                            current_thread, thread, False)
                    except Exception:
                        pass
            foreground_after = int(user32.GetForegroundWindow() or 0)
            result["foreground_after"] = foreground_after or None
            result["verified"] = foreground_after in (hwnd, root)
            if not result["verified"]:
                result["abort_reason"] = "foreground_lock"
            return result
        except Exception as exc:
            result["abort_reason"] = "activation_error"
            result["error"] = f"{type(exc).__name__}: {exc}"
            return result

    @staticmethod
    def _process_name_for_pid(pid: int) -> str:
        if platform.system() != "Windows" or not pid:
            return ""
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return ""
        try:
            size = ctypes.c_ulong(1024)
            buffer = ctypes.create_unicode_buffer(1024)
            if kernel32.QueryFullProcessImageNameW(
                    handle, 0, buffer, ctypes.byref(size)):
                return Path(buffer.value).name
            return ""
        finally:
            kernel32.CloseHandle(handle)

    @classmethod
    def _visible_shell_windows(cls) -> list[dict[str, Any]]:
        """Tutte le superfici shell aperte (EnumWindows, processo+classe,
        cloaked DWM escluso). Mai FindWindow per nome-processo: su Win11
        la classe reale è generica e il rilevamento era cieco."""
        if platform.system() != "Windows":
            return []
        user32 = ctypes.windll.user32
        cls._win32_prototypes(user32)
        try:
            dwmapi = ctypes.windll.dwmapi
        except Exception:
            dwmapi = None
        foreground = int(user32.GetForegroundWindow() or 0)
        found: list[dict[str, Any]] = []


        enum_proc_type = ctypes.WINFUNCTYPE(
            ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def callback(hwnd, _lparam):
            visible = bool(user32.IsWindowVisible(hwnd))
            if not visible and int(hwnd) != foreground:
                return True
            rect = RECT()
            if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return True
            width = rect.right - rect.left
            height = rect.bottom - rect.top
            if width < 40 or height < 24:
                return True  # classify decide soglie per superficie
            class_buffer = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, class_buffer, 256)
            cloaked = False
            if dwmapi is not None:
                value = ctypes.c_int(0)
                # DWMWA_CLOAKED = 14
                if dwmapi.DwmGetWindowAttribute(
                        hwnd, 14, ctypes.byref(value),
                        ctypes.sizeof(value)) == 0:
                    cloaked = bool(value.value)
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            process_name = cls._process_name_for_pid(int(pid.value))
            title_buffer = ctypes.create_unicode_buffer(256)
            try:
                user32.GetWindowTextW(hwnd, title_buffer, 256)
            except Exception:
                pass
            surface = cls._classify_shell_window(
                class_buffer.value, process_name, visible,
                int(width), int(height), cloaked,
                foreground=int(hwnd) == foreground,
                title=title_buffer.value)
            if surface:
                found.append({
                    "surface": surface,
                    "class_name": class_buffer.value,
                    "process_name": process_name,
                    "native_handle": int(hwnd),
                    "pid": int(pid.value),
                    "x": int(rect.left), "y": int(rect.top),
                    "width": int(width), "height": int(height),
                    "foreground": int(hwnd) == foreground,
                    "visible": visible, "cloaked": cloaked,
                    "title": title_buffer.value,
                    "detector_signal": "foreground-start-host" if int(hwnd) == foreground and surface == "start" else "visible-shell-window",
                })
            return True

        # v59: classmethod: cls, non self. Il vecchio self sollevava
        # NameError DOPO EnumWindows, _start_open_now tornava sempre
        # None e direct_click si fermava alla prima strategia senza
        # verificare ne' provare Legacy/PostMessage/SC_TASKLIST.
        cls._windows_enumeration_ok = bool(
            user32.EnumWindows(enum_proc_type(callback), 0))
        found.sort(key=lambda w: not w.get("foreground"))
        return found

    def dismiss_shell(self, allow_physical: bool = False) -> dict[str, Any]:
        """Chiudi Start/menu con verifica reale, mai True inventato.

        Esc viene SEMPRE inviato (anche se il rilevatore non vede
        shell: potrebbe essere cieco) e dichiarato non verificato in
        quel caso. Tasto Win SOLO se Start risulta specificamente
        aperto: con un menu residuo aprirebbe Start."""
        self._require_input()
        if platform.system() != "Windows":
            if not allow_physical:
                # Menu stale invalidato anche su dismiss rifiutato.
                self._invalidate_ui_cache()
                error = AgentError(
                    "Esc fisico DISARMATO: shell non chiusa e tastiera "
                    "utente non usata. Arma Input fisico per Esc.", 403)
                error.kind = "physical_not_armed"  # type: ignore[attr-defined]
                error.details = {"kind": "physical_not_armed", "mouse_used": False, "keyboard_used": False,
                             **self._contract_fields(abort_reason="physical_not_armed")}
                raise error
            # Esc shell interno, non digitazione: esente guard.
            self.press_key("escape", _internal=True)
            self._invalidate_ui_cache()
            return {"dismissed": False, "method": "escape",
                    "mouse_used": False, "keyboard_used": True,
                    "input_mode": "physical-sendinput",
                    "shell_was_open": None, "shell_still_open": None,
                    "verified": False,
                    "verification": "non disponibile fuori Windows",
                    **self._contract_fields(
                        foreground_before=self._foreground_identity(),
                        foreground_after=self._foreground_identity()),
                    "note": "Esc inviato, chiusura non verificabile"}
        user32 = ctypes.windll.user32
        before = self._visible_shell_windows()
        if not allow_physical:
            # Dismiss (anche api-check/disarmato) invalida menu stale.
            self._invalidate_ui_cache()
            if not before:
                return {"dismissed": False, "method": "api-check",
                        "shell_was_open": False, "shell_still_open": False,
                        "verified": True, "escape_attempts": 0,
                        "mouse_used": False, "keyboard_used": False,
                        "input_mode": "win32-api",
                        "verification": "nessuna shell rilevata via API",
                        **self._contract_fields(
                            foreground_before=self._foreground_identity(),
                            foreground_after=self._foreground_identity()),
                        "shell_windows_before": [],
                        "shell_windows_after": []}
            error = AgentError(
                "Shell/menu aperto ma Esc fisico DISARMATO: nessuna "
                "tastiera utente usata. Arma Input fisico oppure usa "
                "semantic_expand/invoke.", 403)
            error.kind = "physical_not_armed"  # type: ignore[attr-defined]
            error.details = {"kind": "physical_not_armed", "mouse_used": False, "keyboard_used": False,
                             **self._contract_fields(abort_reason="physical_not_armed")}
            raise error
        target = before[0]["native_handle"] if before else 0
        foreground_ok = None
        if target:
            # Popup XAML spesso non attivabile: forzare foreground
            # rubava focus a Brave e Esc andava alla finestra
            # sbagliata. Menu aperto ha gia' capture tastiera:
            # Esc diretto, foreground solo se verificato.
            activation = self._activate_window_hwnd(
                target, timeout=0.8)
            foreground_ok = bool(activation.get("verified"))
        self.release_all_input()  # Alt tenuto: Esc annulla switcher
        attempts = 0
        after = before
        for _ in range(3):
            # Interno shell (Esc dismiss), non digitazione.
            self._press_key_windows("escape")
            attempts += 1
            time.sleep(0.28)
            after = self._visible_shell_windows()
            # Ricerca: primo Esc puo' solo cancellare la query.
            if not after and (before or attempts >= 2):
                break
            if after and after[0]["native_handle"] != target:
                target = after[0]["native_handle"]
                self._activate_window_hwnd(target, timeout=0.8)
        method = "escape-shell"
        if after and any(w["surface"] == "start" for w in after):
            # Toggle Win solo con Start specificamente aperto.
            self._send_input_windows(
                [("key", 0x5B, 0, 0), ("key", 0x5B, 0, 0x0002)],
                action="key-win-toggle")
            time.sleep(0.35)
            method = "escape+win-start"
            after = self._visible_shell_windows()
        self._invalidate_ui_cache()
        if not before:
            return {"dismissed": False, "method": "escape-unverified",
                    "mouse_used": False, "keyboard_used": True,
                    "input_mode": "physical-sendinput",
                    "shell_was_open": None, "shell_still_open": bool(after),
                    "verified": False, "escape_attempts": attempts,
                    "verification": "nessuna shell rilevata: Esc inviato "
                                    "ma chiusura non verificabile",
                    **self._contract_fields(
                        foreground_before=self._foreground_identity(),
                        foreground_after=self._foreground_identity()),
                    "shell_hwnd": None, "shell_windows_before": [],
                    "shell_windows_after": after}
        still_open = bool(after)
        return {"dismissed": not still_open,
                "method": method, "mouse_used": False,
                "keyboard_used": True,
                "input_mode": "physical-sendinput",
                "shell_was_open": True,
                "shell_still_open": still_open,
                "verified": True, "escape_attempts": attempts,
                "foreground_set": foreground_ok,
                "verification": "superfici shell (processo+classe) dopo Esc",
                **self._contract_fields(
                    target=before[0] if before else None,
                    foreground_before=self._foreground_identity(),
                    foreground_after=self._foreground_identity(),
                    abort_reason="" if not still_open else "shell_still_open"),
                "shell_hwnd": target or None,
                "shell_windows_before": before,
                "shell_windows_after": after}

    def background_window(self, native_handle: int,
                          action_name: str = "minimize",
                          expected_title: str = "",
                          expected_process: str = "",
                          expected_window_key: str = "") -> dict[str, Any]:
        """Parcheggia finestra in background senza rubare focus.

        Non e' un monitor virtuale: minimizza/ripristina la finestra
        nella stessa sessione. Restore senza SetForegroundWindow.
        """
        self._require_input()
        if platform.system() != "Windows":
            raise AgentError("Background finestra solo su Windows", 501)
        if action_name not in {"minimize", "restore"}:
            raise AgentError(f"Azione background non consentita: {action_name}")
        user32 = ctypes.windll.user32
        self._win32_prototypes(user32)
        hwnd = int(native_handle or 0) or parse_window_key(expected_window_key)
        original_hwnd = hwnd
        if not hwnd:
            candidates = []
            for win in self.list_windows():
                if self._is_shell_or_control_window(
                        str(win.get("class_name") or ""),
                        str(win.get("process_name") or ""),
                        str(win.get("title") or "")):
                    continue
                if expected_title and str(win.get("title") or "").strip() != expected_title.strip():
                    continue
                if expected_process and normalize_process_name(win.get("process_name")) != normalize_process_name(expected_process):
                    continue
                candidates.append(win)
            if len(candidates) != 1:
                raise AgentError(
                    f"Finestra background {'ambigua' if candidates else 'non trovata'}: "
                    f"{len(candidates)} candidati per titolo/processo espliciti; "
                    "seleziona una finestra dalla lista.", 409,
                    details={"kind": "ambiguous" if candidates else "not_found",
                             "candidates": candidates[:20],
                             "mouse_used": False})
            hwnd = original_hwnd = int(candidates[0]["native_handle"])
        if hwnd and user32.IsWindow(hwnd):
            root = int(user32.GetAncestor(hwnd, 2) or 0)
            if root:
                hwnd = root
        if not hwnd or not user32.IsWindow(hwnd):
            raise AgentError("Finestra non più esistente", 409)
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
            raise AgentError("Finestra shell/di controllo non parcheggiabile", 409)
        process_name = self._process_name_for_pid(int(pid.value))
        if expected_window_key and parse_window_key(expected_window_key) not in {original_hwnd, hwnd}:
            raise AgentError(
                "Window key diversa dall'elenco: elenco stale, nessuna azione", 409)
        if expected_title and title_buffer.value.strip()[:500] != expected_title.strip()[:500]:
            raise AgentError(
                "Finestra cambiata (handle riusato): atteso "
                f"{expected_title!r}, trovato {title_buffer.value!r}; "
                "nessuna azione", 409)
        if expected_process and normalize_process_name(process_name) != \
                normalize_process_name(expected_process):
            raise AgentError(
                "Processo finestra cambiato (handle riusato): atteso "
                f"{expected_process} (normalizzato "
                f"{normalize_process_name(expected_process)}), trovato "
                f"{process_name} (normalizzato "
                f"{normalize_process_name(process_name)}); nessuna azione", 409)
        foreground_before = int(user32.GetForegroundWindow() or 0)
        minimized_before = bool(user32.IsIconic(hwnd))
        user32.ShowWindow(hwnd, 6 if action_name == "minimize" else 9)
        verified = False
        for _ in range(10):  # conferma ~1 s, non successo inventato
            time.sleep(0.1)
            if action_name == "minimize":
                verified = bool(user32.IsIconic(hwnd))
            else:
                verified = bool(not user32.IsIconic(hwnd)
                                and user32.IsWindowVisible(hwnd))
            if verified:
                break
        foreground_after = int(user32.GetForegroundWindow() or 0)
        minimized_after = bool(user32.IsIconic(hwnd))
        visible_after = bool(user32.IsWindowVisible(hwnd))
        if not verified:
            self._invalidate_ui_cache()
            raise AgentError(
                f"Background {action_name} non verificato per "
                f"{title_buffer.value or hwnd} (minimized="
                f"{minimized_after}, visible={visible_after})", 409,
                details={"kind": "verify_failed", "verified": False,
                         "native_handle": hwnd,
                         "title": title_buffer.value})
        self._invalidate_ui_cache()
        return {"background_window": action_name,
                "native_handle": hwnd, "title": title_buffer.value,
                "process_name": process_name,
                "process_normalized": normalize_process_name(process_name),
                "window_key": canonical_window_key(hwnd),
                "verified": verified,
                "minimized_before": minimized_before,
                "minimized": minimized_after,
                "visible": visible_after,
                "foreground_before": foreground_before or None,
                "foreground_after": foreground_after or None,
                "mouse_used": False, "keyboard_used": False,
                "input_mode": "win32-api",
                "focus_stolen": bool(
                    foreground_after != foreground_before
                    and foreground_after == hwnd),
                "foreground_changed": bool(
                    foreground_after != foreground_before),
                "virtual_monitor": False,
                "note": "stessa sessione/desktop, nessun monitor virtuale"}

    def _alt_tab_mru(self) -> list[int]:
        mru = getattr(self, "_alt_tab_mru_handles", None)
        if mru is None:
            mru = self._alt_tab_mru_handles = []
        return mru

    def _alt_tab_record(self, handle: int) -> list[int]:
        handle = int(handle or 0)
        mru = self._alt_tab_mru()
        if handle:
            if handle in mru:
                mru.remove(handle)
            mru.insert(0, handle)
            del mru[20:]
        return list(mru)

    def _alt_tab_candidates(
            self, windows: list[dict[str, Any]],
            fg_handle: int) -> list[dict[str, Any]]:
        candidates = []
        for win in windows:
            handle = int(win.get("native_handle") or 0)
            if not handle or handle == fg_handle:
                continue
            if win.get("movable") is False:
                continue
            if self._is_shell_or_control_window(
                    str(win.get("class_name") or ""),
                    str(win.get("process_name") or ""),
                    str(win.get("title") or "")):
                continue
            if not win.get("external", True):
                continue
            candidates.append(win)
        return candidates

    def _alt_tab_pick(
            self, windows: list[dict[str, Any]], fg_handle: int,
            reverse: bool = False) -> dict[str, Any] | None:
        """MRU toggle (v45): ritorno alla finestra precedente.

        Osserva il foreground corrente nella MRU, poi sceglie la
        candidata piu' recente diversa dal foreground (reverse: la
        meno recente). Senza storia MRU, prima candidata z-order.
        """
        candidates = self._alt_tab_candidates(windows, fg_handle)
        if not candidates:
            return None
        by_handle = {int(w["native_handle"]): w for w in candidates}
        mru = self._alt_tab_mru()
        ordered = [by_handle[h] for h in mru if h in by_handle]
        if not ordered:
            return candidates[-1] if reverse else candidates[0]
        return ordered[-1] if reverse else ordered[0]

    def alt_tab(self, reverse: bool = False, allow_physical: bool = False) -> dict[str, Any]:
        """Alt+Tab deterministico: prossima finestra esterna z-order.

        Lo switcher SendInput con Brave foreground agiva dietro la
        pagina e la verifica falliva (v38). Qui: candidata = prima
        finestra esterna/movibile/non-shell diversa dal foreground
        (EnumWindows = z-order, approssima MRU), restore se
        minimizzata, SetForegroundWindow, verifica foreground.
        Fallback SendInput dichiarato solo senza candidate.
        """
        self._require_input()
        if platform.system() != "Windows":
            if not allow_physical:
                self._invalidate_ui_cache()
                error = AgentError(
                    "Alt+Tab fisico DISARMATO fuori Windows: tastiera "
                    "utente non usata.", 403)
                error.kind = "physical_not_armed"  # type: ignore[attr-defined]
                error.details = {"kind": "physical_not_armed", "mouse_used": False, "keyboard_used": False,
                             **self._contract_fields(abort_reason="physical_not_armed")}
                raise error
            self.press_key("alt+tab", _internal=True)
            self._invalidate_ui_cache()
            return {"alt_tab": True, "method": "sendinput-linux",
                    "verified": False, "mouse_used": False,
                    "keyboard_used": True,
                    **self._contract_fields(
                        foreground_before=self._foreground_identity(),
                        foreground_after=self._foreground_identity()),
                    "input_mode": "physical-sendinput"}
        user32 = ctypes.windll.user32
        self._win32_prototypes(user32)
        windows = self.list_windows()
        foreground = next((w for w in windows if w.get("foreground")),
                          None)
        fg_handle = int(foreground["native_handle"]) if foreground else 0
        if allow_physical:
            # Armato: switcher fisico vero (MRU, bypassa foreground
            # lock). SetForegroundWindow da background viene rifiutato.
            self.press_key("shift+alt+tab" if reverse else "alt+tab",
                               _internal=True)
            after = None
            for _ in range(10):
                time.sleep(0.1)
                after = next((w for w in self.list_windows()
                              if w.get("foreground")), None)
                if after and int(after.get("native_handle") or 0) \
                        != fg_handle:
                    break
            verified = bool(after and int(
                after.get("native_handle") or 0) != fg_handle)
            previous_handle = next(
                (h for h in self._alt_tab_mru() if h != fg_handle), None)
            if verified:
                self._alt_tab_record(fg_handle)
                self._alt_tab_record(
                    int(after.get("native_handle") or 0))
            self._invalidate_ui_cache()
            return {"alt_tab": verified,
                    "method": "sendinput-switcher",
                    "previous_handle": previous_handle,
                    "returned_to_previous": bool(
                        verified and after and previous_handle
                        and int(after.get("native_handle") or 0)
                        == previous_handle),
                    "mru": self._alt_tab_mru(),
                    "verified": verified,
                    **self._contract_fields(
                        target=after, foreground_before=foreground,
                        foreground_after=after,
                        abort_reason="" if verified else "foreground_unchanged"),
                    "mouse_used": False, "keyboard_used": True,
                    "input_mode": "physical-sendinput",
                    "note": ("foreground cambiato via switcher"
                             if verified else
                             "switcher inviato, foreground invariato")}
        # Osserva foreground eleggibile nella MRU prima della scelta.
        if fg_handle and self._alt_tab_candidates(
                [foreground] if foreground else [], 0):
            self._alt_tab_record(fg_handle)
        candidates = self._alt_tab_candidates(windows, fg_handle)
        previous_handle = next(
            (h for h in self._alt_tab_mru() if h != fg_handle), None)
        if not candidates:
            if not allow_physical:
                self._invalidate_ui_cache()
                return {"alt_tab": False, "method": "win32-api",
                        "verified": False, "mouse_used": False,
                        "keyboard_used": False, "input_mode": "win32-api",
                        **self._contract_fields(
                            foreground_before=foreground,
                            foreground_after=foreground,
                            abort_reason="no_candidate"),
                        "candidates": 0,
                        "note": ("nessuna candidata esterna; fallback "
                                 "SendInput DISARMATO, tastiera non usata")}
            self.press_key("shift+alt+tab" if reverse else "alt+tab",
                               _internal=True)
            time.sleep(0.35)
            after = next((w for w in self.list_windows()
                          if w.get("foreground")), None)
            self._invalidate_ui_cache()
            return {"alt_tab": True, "method": "sendinput-fallback",
                    "verified": bool(after and int(
                        after.get("native_handle") or 0) != fg_handle),
                    **self._contract_fields(
                        target=after, foreground_before=foreground,
                        foreground_after=after),
                    "mouse_used": False, "keyboard_used": True,
                    "input_mode": "physical-sendinput",
                    "note": "nessuna candidata esterna: switcher fisico armato"}
        target = self._alt_tab_pick(windows, fg_handle, reverse)
        hwnd = int(target["native_handle"])
        # v53 attivazione hwnd unica verificata: AllowSetForeground
        # + AttachThreadInput foreground/target + Bring/SetActive.
        activation = self._activate_window_hwnd(hwnd, timeout=1.5)
        attached = any(item.get("attached") for item in
                       activation.get("attach_thread_input") or [])
        set_ok = bool(activation.get("set_foreground_ok"))
        after_handle = int(activation.get("foreground_after") or 0)
        for _ in range(10):
            time.sleep(0.1)
            after_handle = int(user32.GetForegroundWindow() or 0)
            if after_handle == hwnd:
                break
        after = next((w for w in self.list_windows()
                      if w.get("foreground")), None)
        verified = after_handle == hwnd
        if verified:
            # MRU aggiornata solo a switch verificato: il prossimo
            # AltTab ritorna alla precedente (toggle), non alla
            # prima z-order a caso.
            self._alt_tab_record(fg_handle)
            self._alt_tab_record(hwnd)
        self._invalidate_ui_cache()
        return {"alt_tab": verified, "set_foreground_ok": set_ok,
                "previous_handle": previous_handle,
                "returned_to_previous": bool(
                    verified and previous_handle == hwnd),
                "mru": self._alt_tab_mru(),
                "attach_thread_input": attached,
                "activation": activation,
                "method": "win32-foreground",
                "verified": verified,
                **self._contract_fields(
                    target=target, foreground_before=foreground,
                    foreground_after=after,
                    abort_reason="" if verified else "foreground_lock"),
                "candidates": len(candidates),
                "mouse_used": False, "keyboard_used": False,
                "input_mode": "win32-api",
                "note": ("foreground verificato" if verified else
                         "SetForegroundWindow rifiutato da Windows "
                         "(foreground lock): arma Input fisico")}

    def virtual_workspace(self) -> dict[str, Any]:
        """Stato onesto workspace/monitor virtuale.

        Windows non espone API pubblica per creare desktop virtuali
        Task View o monitor: IVirtualDesktopManager legge desktop
        finestra; monitor vero = driver IDD UMDF firmato; input
        separato vero = HID virtuale firmato o sessione VM/RDP/Sandbox.
        """
        info: dict[str, Any] = {
            "virtual_monitor": False,
            "virtual_hid": False,
            "separate_cursor": False,
            "separate_keyboard": False,
            "semantic_mouse_free": True,
            **self.physical_input_state(),
            "background_parking": platform.system() == "Windows",
            "requires": [
                "monitor virtuale: driver Indirect Display (IddCx/UMDF) firmato",
                "mouse/tastiera separati: driver HID virtuale firmato oppure VM/RDP/Windows Sandbox",
                "desktop Task View: nessuna API pubblica di creazione/switch"],
            "platform": platform.system(),
        }
        if platform.system() == "Windows":
            try:
                user32 = ctypes.windll.user32
                self._win32_prototypes(user32)
                hwnd = int(user32.GetForegroundWindow() or 0)
                info["foreground_handle"] = hwnd or None
                # IVirtualDesktopManager via COM: CLSID/IID documentati
                # shobjidl_core.h; solo lettura desktop corrente/id.
                ole32 = ctypes.windll.ole32
                clsid = GUID.parse("{AA509086-5CA9-4C25-8F95-589D3C07B48A}")
                iid = GUID.parse("{A5CD92FF-29BE-454C-8D04-D82879FB3F1B}")
                ole32.CoInitializeEx(None, 2)
                manager = ctypes.c_void_p()
                hr = ole32.CoCreateInstance(
                    ctypes.byref(clsid), None, 1, ctypes.byref(iid),
                    ctypes.byref(manager))
                if hr == 0 and manager.value and hwnd:
                    vtable = ctypes.cast(
                        manager, ctypes.POINTER(ctypes.c_void_p))[0]
                    funcs = ctypes.cast(
                        vtable, ctypes.POINTER(ctypes.c_void_p))
                    # IUnknown 0-2, IsWindowOnCurrentVirtualDesktop 3,
                    # GetWindowDesktopId 4, MoveWindowToDesktop 5.
                    is_current = ctypes.WINFUNCTYPE(
                        ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p,
                        ctypes.POINTER(ctypes.c_int))(funcs[3])
                    on_current = ctypes.c_int(0)
                    hr2 = is_current(manager, hwnd, ctypes.byref(on_current))
                    info["foreground_on_current_virtual_desktop"] = (
                        bool(on_current.value) if hr2 == 0 else None)
                    release = ctypes.WINFUNCTYPE(
                        ctypes.c_ulong, ctypes.c_void_p)(funcs[2])
                    release(manager)
                else:
                    info["virtual_desktop_manager"] = f"HRESULT {hr:#x}"
            except Exception as exc:
                info["virtual_desktop_manager_error"] = (
                    f"{type(exc).__name__}: {exc}")
        return info

    def context_menu(self, x: int, y: int, monitor: str | None = None,
                     allow_physical: bool = False) -> dict[str, Any]:
        """Clic destro atomico con verifica menu dichiarata.

        Coordinate validate PRIMA di chiudere la shell; l'esito del
        dismiss non è ingoiato; ``context_menu`` è True solo se un menu
        menu risulta visibile dopo il clic (menu custom di app:
        ``verified=False`` dichiarato, non un falso positivo).
        """
        self._require_input()
        absolute = self._absolute_point(x, y, monitor)
        if not allow_physical:
            self._invalidate_ui_cache()
            error = AgentError(
                "Menu contestuale coordinato DISARMATO: clic destro "
                "non eseguito e mouse utente non spostato. Seleziona "
                "un controllo per semantic_context_menu oppure arma "
                "Input fisico.", 403)
            error.kind = "physical_not_armed"  # type: ignore[attr-defined]
            error.details = {"kind": "physical_not_armed", "mouse_used": False, "keyboard_used": False,
                             **self._contract_fields(abort_reason="physical_not_armed")}
            raise error
        # v67: niente dismiss Esc preventivo e niente attivazione
        # Progman prima del destro fisico: Esc/foreground cambiato
        # chiudeva dialoghi, revocava target lock e il menu non
        # compariva. Destro classico atomico sul punto, verifica dopo.
        dismiss_result = None
        dismiss_error = None
        foreground_before = self._foreground_identity()
        click_info = self.click(x, y, "right", monitor=monitor)
        menu_hwnd = None
        menu_window = None
        if platform.system() == "Windows":
            # Menu Win11 = popup XAML (PopupWindowSiteBridge), non solo
            # #32768: verifica col rilevatore processo+classe.
            for _ in range(12):
                time.sleep(0.08)
                menus = [w for w in self._visible_shell_windows()
                         if w["surface"] == "menu"]
                if menus:
                    menu_window = menus[0]
                    menu_hwnd = int(menu_window["native_handle"])
                    break
        else:
            time.sleep(0.2)
        self._invalidate_ui_cache()
        verified = menu_hwnd is not None
        return {"context_menu": verified, "verified": verified,
                "verification": ("menu visibile (processo+classe)"
                                 if verified else
                                 "menu non verificato (custom o assente)"),
                **self._contract_fields(
                    target=menu_window,
                    foreground_before=foreground_before,
                    foreground_after=self._foreground_identity(),
                    abort_reason="" if verified else "menu_unverified"),
                "menu_hwnd": menu_hwnd, "menu_window": menu_window,
                "x": x, "y": y,
                "absolute_x": absolute[0], "absolute_y": absolute[1],
                "dismiss": dismiss_result,
                "dismiss_error": dismiss_error,
                "mouse_used": True,
                "mouse_restored": bool(click_info.get("mouse_restored")),
                "user_cursor_before": click_info.get("user_cursor_before"),
                "user_cursor_after": click_info.get("user_cursor_after"),
                "keyboard_used": bool((dismiss_result or {}).get("keyboard_used")),
                "input_mode": "physical-sendinput",
                "monitor": self.normalize_monitor(monitor)}

    def desktop_folders(self) -> list[Path]:
        folders: list[Path] = []
        if platform.system() == "Windows":
            try:
                import winreg
                for key_path in (
                    r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders",
                    r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
                ):
                    try:
                        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                            value, _ = winreg.QueryValueEx(key, "Desktop")
                        folders.append(Path(os.path.expandvars(str(value))))
                    except OSError:
                        pass
            except ImportError:
                pass
            for env_name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
                base = os.environ.get(env_name)
                if base:
                    folders.append(Path(base) / "Desktop")
        home = Path.home()
        folders.append(home / "Desktop")
        folders.append(home / "OneDrive" / "Desktop")
        public = Path(os.environ.get("PUBLIC", r"C:\Users\Public"))
        folders.append(public / "Desktop")
        unique: list[Path] = []
        seen: set[str] = set()
        for folder in folders:
            key = str(folder).lower()
            if key not in seen:
                seen.add(key)
                unique.append(folder)
        return unique

    def desktop_files(self) -> list[dict[str, Any]]:
        folders = self.desktop_folders()
        files: list[dict[str, Any]] = []
        seen: set[str] = set()
        for folder in folders:
            try:
                with os.scandir(folder) as scanner:
                    entries = sorted(scanner,
                                     key=lambda item: item.name.lower())
            except OSError:
                continue
            for entry in entries:
                # Dedup sul percorso canonico, non sul nome: omonimi in
                # Desktop diversi sono varianti reali e restano; lo
                # stesso file visto da due cartelle alias è uno solo.
                key = os.path.normcase(os.path.abspath(str(entry)))
                if key in seen:
                    continue
                seen.add(key)
                try:
                    is_dir = entry.is_dir()
                    size = entry.stat().st_size if entry.is_file() else None
                except OSError:
                    is_dir, size = False, None
                files.append({
                    "monitor": "primary",
                    "name": entry.name,
                    "path": entry.path,
                    "path_absolute": entry.path,
                    "folder": str(folder),
                    "folder_absolute": str(folder),
                    "is_dir": is_dir,
                    "size": size,
                })
        # Omonimi: label disambiguata con la cartella, path sempre presente.
        counts: dict[str, int] = {}
        for item in files:
            counts[item["name"].lower()] = \
                counts.get(item["name"].lower(), 0) + 1
        for item in files:
            duplicate = counts[item["name"].lower()] > 1
            item["duplicate_name"] = duplicate
            item["name_count"] = counts[item["name"].lower()]
            item["label"] = (f"{item['name']} ({item['folder']})"
                             if duplicate else item["name"])
            item["display_name"] = item["label"]
        return files

    def _desktop_match(self, name: str,
                       path: str = "") -> dict[str, Any]:
        """Match Desktop per path esatto; nome omonimo senza path = 409."""
        items = self.desktop_files()
        if path:
            for item in items:
                if os.path.normcase(str(item.get("path") or "")) == \
                        os.path.normcase(path):
                    if name and str(item.get("name") or "").lower() \
                            != name.lower():
                        raise AgentError(
                            "Nome e path Desktop non coincidono", 409)
                    return item
            raise AgentError(f"File Desktop non trovato: {path}", 404)
        matches = [item for item in items
                   if str(item.get("name") or "").lower()
                   == str(name or "").lower()]
        if not matches:
            raise AgentError(f"File Desktop non trovato: {name}", 404)
        if len(matches) > 1:
            paths = [str(item.get("path")) for item in matches]
            raise AgentError(
                f"Nome Desktop ambiguo ({len(matches)} omonimi): "
                "specifica path tra " + ", ".join(paths), 409,
                details={"ambiguous": True, "name": name,
                         "paths": paths})
        return matches[0]

    @staticmethod
    def _validate_plain_filename(name: str) -> str:
        """Nome file singolo: niente separatori (entrambi), ADS,
        trailing dot/space, device riservati o caratteri di controllo.
        Path(name).name su POSIX non vede il backslash Windows."""
        text = str(name or "")
        if not text or text in {".", ".."} or "/" in text or "\\" in text \
                or ":" in text or text != text.rstrip(". ") \
                or any(ord(char) < 32 for char in text) \
                or any(char in text for char in '<>"|?*'):
            raise AgentError("Nome file non valido")
        stem = text.split(".", 1)[0].strip().upper()
        if stem in {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} \
                or re.fullmatch(r"(COM|LPT)[1-9]", stem):
            raise AgentError("Nome file riservato Windows non valido")
        return text

    def _check_launch_path(self, path: Path) -> dict[str, Any]:
        """Controlli comuni prima di aprire un file/app lanciabile.

        Unica sede per Desktop e catalogo: prima il Desktop apriva
        .reg (merge registro), .ps1/.vbs e .lnk verso regedit/script
        con solo gate input, mentre il catalogo li controllava.
        """
        suffix = path.suffix.lower()
        if suffix in REGISTRY_FILE_SUFFIXES:
            raise AgentError(
                "Opening blocked: .reg files modify the registry "
                "(MUSE//CONTROL restriction)", 403)
        if path.name.lower() in REGISTRY_TOOL_BASENAMES:
            raise AgentError(
                "Opening blocked: registry editing tool "
                "(MUSE//CONTROL restriction)", 403)
        if path.name.lower() in SHELL_INTERPRETER_BASENAMES:
            self._require_scripts()
        self._require_scripts_for_path(path)
        info: dict[str, Any] = {"target_path": None,
                                "target_arguments": None,
                                "working_directory": None}
        if suffix == ".lnk":
            probe = [{"path": str(path)}]
            self._resolve_lnk_targets(probe)
            target_path = probe[0].get("target_path")
            target_arguments = probe[0].get("target_arguments")
            info = {"target_path": target_path,
                    "target_arguments": target_arguments,
                    "working_directory":
                        probe[0].get("target_working_directory") or None}
            if target_path:
                target = Path(str(target_path))
                if target.suffix.lower() in REGISTRY_FILE_SUFFIXES:
                    raise AgentError(
                        "Opening blocked: shortcut to a .reg file "
                        "(registry modification)", 403)
                if target.name.lower() in REGISTRY_TOOL_BASENAMES:
                    raise AgentError(
                        "Opening blocked: shortcut to a registry "
                        "editing tool", 403)
                if target.name.lower() in SHELL_INTERPRETER_BASENAMES:
                    self._require_scripts()
                if target.suffix.lower() in SCRIPT_LIKE_SUFFIXES:
                    self._require_scripts()
                    if target.exists():
                        self._scan_registry_in_file(target)
                if target_arguments and registry_touch_detected(
                        str(target_arguments)):
                    raise AgentError(
                        "Opening blocked: shortcut arguments modify "
                        "the registry", 403)
        return info

    def open_desktop_file(self, name: str,
                          path: str = "") -> dict[str, Any]:
        self._require_input()
        item = self._desktop_match(name, path)
        target = Path(str(item["path"]))
        launch = self._check_launch_path(target)
        cwd = launch_working_directory(
            target, launch.get("target_path"),
            launch.get("working_directory"))
        if platform.system() == "Windows":
            os.startfile(str(target), "open", "", cwd)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(
                ["xdg-open", str(target)],
                cwd=cwd if cwd and Path(cwd).is_dir() else None)
        return {"opened": item["name"], "path": str(target),
                "path_absolute": str(target),
                "target_path": launch.get("target_path"),
                "working_directory": cwd,
                "folder": item.get("folder"),
                "duplicate_name": bool(item.get("duplicate_name")),
                "resolved_from": "desktop_path" if path else "desktop_name"}

    def rename_desktop_file(self, name: str, new_name: str,
                            path: str = "") -> dict[str, Any]:
        self._require_write()
        self._desktop_cache = None
        new_name = self._validate_plain_filename(new_name)
        item = self._desktop_match(name, path)
        source = Path(str(item["path"]))
        target = source.with_name(new_name)
        if path_policy is not None:
            for candidate in (source, target):
                policy = path_policy(candidate.resolve(), "rename")
                if not policy["allowed"]:
                    raise AgentError(policy["reason"], 403)
        if target.exists() or target.is_symlink():
            raise AgentError(f"Esiste già {new_name} in {source.parent}")
        if source.is_file() and not source.is_symlink():
            # Rename esclusivo per file: link+unlink non sovrascrive
            # un omonimo comparso in race (rename POSIX lo farebbe).
            os.link(source, target)
            source.unlink()
        else:
            source.rename(target)
        self._invalidate_ui_cache()
        return {"renamed": item["name"], "to": new_name,
                "path": str(target), "path_absolute": str(target),
                "source_path": str(source),
                "folder": str(source.parent),
                "duplicate_name": bool(item.get("duplicate_name"))}

    def create_desktop_text_file(self, name: str = "nuovo-file.txt",
                                 folder: str = "") -> dict[str, Any]:
        self._require_write()
        self._desktop_cache = None
        name = self._validate_plain_filename(name)
        if not name.lower().endswith(".txt"):
            raise AgentError("Nome file Desktop non valido")
        existing = [item for item in self.desktop_files()
                    if str(item.get("name") or "").lower() == name.lower()]
        if existing:
            raise AgentError(
                f"Esiste già {name}: "
                + ", ".join(str(i.get("path")) for i in existing), 409)
        folders = self.desktop_folders()
        if folder:
            folders = [item for item in folders
                       if os.path.normcase(str(item))
                       == os.path.normcase(folder)]
            if not folders:
                raise AgentError(
                    "Cartella Desktop non riconosciuta: " + folder, 400)
        for candidate in folders:
            if candidate.is_dir():
                target = candidate / name
                if path_policy is not None:
                    policy = path_policy(target.resolve(), "create")
                    if not policy["allowed"]:
                        raise AgentError(policy["reason"], 403)
                with target.open("x", encoding="utf-8"):
                    pass
                self._invalidate_ui_cache()
                return {"created": name, "path": str(target),
                        "path_absolute": str(target),
                        "folder": str(candidate)}
        raise AgentError("Cartella Desktop non trovata")


    def list_windows(self) -> list[dict[str, Any]]:
        if platform.system() != "Windows":
            # Linux/Xvfb (E2E): identita' finestre reale via xdotool,
            # cosi' il target tastiera bloccato e' selezionabile anche
            # fuori Windows. Senza xdotool: vuoto dichiarato.
            xdotool = shutil.which("xdotool")
            if not xdotool:
                self._windows_enumeration_ok = False
                return []
            def _run(*args: str) -> str:
                try:
                    done = subprocess.run(
                        [xdotool, *args], capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=3,
                        check=False)
                    return done.stdout.strip() if done.returncode == 0 else ""
                except Exception:
                    return ""
            foreground = self._foreground_probe_identity()
            fg_handle = int(foreground.get("native_handle") or 0)
            windows: list[dict[str, Any]] = []
            for wid in _run("search", "--onlyvisible", "--name",
                            ".*").splitlines():
                if not wid.strip().isdigit():
                    continue
                handle = int(wid.strip())
                title = _run("getwindowname", wid.strip())
                if not title:
                    continue
                pid_text = _run("getwindowpid", wid.strip())
                process_name = ""
                if pid_text.isdigit():
                    try:
                        process_name = Path(
                            f"/proc/{pid_text}/comm").read_text(
                                encoding="utf-8",
                                errors="replace").strip()
                    except OSError:
                        process_name = ""
                if not process_name:
                    process_name = x11_window_class(handle)
                geometry = _run("getwindowgeometry", "--shell",
                                wid.strip())
                geo = {}
                for line in geometry.splitlines():
                    if "=" in line:
                        k, v = line.split("=", 1)
                        geo[k.strip()] = v.strip()
                windows.append({
                    "title": title,
                    "native_handle": handle,
                    "window_key": canonical_window_key(handle),
                    "process_name": process_name,
                    "pid": int(pid_text) if pid_text.isdigit() else 0,
                    "x": int(geo.get("X") or 0),
                    "y": int(geo.get("Y") or 0),
                    "width": int(geo.get("WIDTH") or 0),
                    "height": int(geo.get("HEIGHT") or 0),
                    "foreground": handle == fg_handle,
                    "external": "muse//control" not in title.casefold(),
                    "minimized": False,
                })
            self._windows_enumeration_ok = True
            self._windows_total_seen = len(windows)
            return windows
        user32 = ctypes.windll.user32
        self._win32_prototypes(user32)
        windows: list[dict[str, Any]] = []
        foreground = user32.GetForegroundWindow()


        enum_proc_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def callback(hwnd, _lparam):
            visible = bool(user32.IsWindowVisible(hwnd))
            if not visible and int(hwnd) != foreground:
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            title_buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, title_buffer, length + 1)
            title = title_buffer.value.strip()
            if not title:
                return True
            class_buffer = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, class_buffer, 256)
            rect = RECT()
            if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return True
            width = rect.right - rect.left
            height = rect.bottom - rect.top
            minimized = bool(user32.IsIconic(hwnd)) if hasattr(
                user32, "IsIconic") else (rect.left <= -32000 or
                                          rect.top <= -32000)
            cloaked = False
            try:
                _val = ctypes.c_int(0)
                # DWMWA_CLOAKED=14; funzione in dwmapi.dll, non user32.
                if ctypes.windll.dwmapi.DwmGetWindowAttribute(
                        hwnd, 14, ctypes.byref(_val),
                        ctypes.sizeof(_val)) == 0:
                    cloaked = bool(_val.value)
            except Exception:
                cloaked = False
            if cloaked:
                return True  # host XAML chiuso: non è una finestra viva
            if (width < 80 or height < 40) and not minimized:
                return True
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            # Processo sempre: annotate_windows lo usa per marcare
            # shell/Brave non spostabili anche con classe generica
            # CoreWindow (host Start/Search Win11).
            process_name = self._process_name_for_pid(int(pid.value))
            lowered = title.lower()
            external = "muse//control" not in lowered
            windows.append({
                "title": title,
                "class_name": class_buffer.value,
                "process_name": process_name,
                "process_normalized": normalize_process_name(process_name),
                "native_handle": int(hwnd),
                "pid": int(pid.value),
                "x": int(rect.left), "y": int(rect.top),
                "width": int(width), "height": int(height),
                "foreground": int(hwnd) == int(foreground),
                "external": external,
                "maximized": bool(user32.IsZoomed(hwnd)),
                "minimized": minimized, "cloaked": False,
                "window_key": canonical_window_key(hwnd),
            })
            return True

        user32.EnumWindows(enum_proc_type(callback), 0)
        deduped: list[dict[str, Any]] = []
        seen_handles: set[int] = set()
        for win in windows:
            handle = int(win["native_handle"])
            if handle in seen_handles:
                continue
            seen_handles.add(handle)
            deduped.append(win)
        self._windows_total_seen = len(deduped)
        self._windows_cap = 80
        return deduped[:80]

    def move_window_to_monitor(
        self, native_handle: int, monitor: str | None = None,
        expected_title: str = "", expected_process: str = "",
        expected_window_key: str = ""
    ) -> dict[str, Any]:
        self._require_input()
        if platform.system() != "Windows":
            raise AgentError("Spostamento finestra disponibile solo su Windows")
        requested = self.normalize_monitor(monitor)
        # v77-A: vista mosaico -> finestra sul primario concreto.
        selected = (self.concrete_monitor(requested)
                    if hasattr(self, "concrete_monitor")
                    else requested)
        # Monitor intero, mai la regione crop attiva.
        bounds = self.monitor_bounds(selected)
        left, top = bounds["left"], bounds["top"]
        width, height = bounds["width"], bounds["height"]
        user32 = ctypes.windll.user32
        self._win32_prototypes(user32)
        hwnd = int(native_handle)
        original_hwnd = hwnd
        if hwnd and user32.IsWindow(hwnd):
            # CoreWindow figlio UWP: sposta l'antenato top-level.
            root = int(user32.GetAncestor(hwnd, 2) or 0)  # GA_ROOT
            if root:
                hwnd = root
        if not hwnd or not user32.IsWindow(hwnd):
            self._invalidate_ui_cache()
            raise AgentError(
                "Finestra non più esistente (elenco aggiornato: riprova "
                "da Porta qui)", 409)
        # Porta qui sposta solo finestre app: taskbar/Start/menu e
        # la finestra Brave di controllo sono marcate non spostabili
        # in lista, e l'API diretta non deve aggirare quel contratto
        # (handle stale riusato da una superficie shell inclusa).
        class_buffer = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, class_buffer, 256)
        title_buffer0 = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, title_buffer0, 512)
        pid0 = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid0))
        process_name0 = self._process_name_for_pid(int(pid0.value))
        if self._is_shell_or_control_window(
                class_buffer.value, process_name0, title_buffer0.value):
            raise AgentError(
                "Finestra shell/di controllo non spostabile da "
                f"Porta qui: {title_buffer0.value or class_buffer.value}",
                409)
        if expected_title and title_buffer0.value.strip()[:500] != expected_title.strip()[:500]:
            raise AgentError(
                "Finestra cambiata (handle riusato): atteso "
                f"{expected_title!r}, trovato {title_buffer0.value!r}; "
                "nessuno spostamento", 409)
        if expected_process and normalize_process_name(process_name0) != \
                normalize_process_name(expected_process):
            raise AgentError(
                "Processo finestra cambiato (handle riusato): atteso "
                f"{expected_process} (normalizzato "
                f"{normalize_process_name(expected_process)}), trovato "
                f"{process_name0} (normalizzato "
                f"{normalize_process_name(process_name0)}); "
                "nessuno spostamento", 409)
        if expected_window_key and parse_window_key(expected_window_key) not in {original_hwnd, hwnd}:
            raise AgentError(
                "Window key diversa dall'elenco: elenco stale, "
                "nessuno spostamento", 409)


        if user32.IsZoomed(hwnd) or user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE (anche minimizzata)
            time.sleep(0.2)
        rect = RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            raise AgentError("Impossibile leggere la finestra")
        clamped = clamp_window_rect_to_monitor(
            {"x": rect.left, "y": rect.top,
             "width": rect.right - rect.left,
             "height": rect.bottom - rect.top}, bounds)
        # Explicit move-to-monitor centers a mostly-outside window;
        # clamp helper already centers <50% visible and clamps rest.
        win_width = clamped["width"]; win_height = clamped["height"]
        x = clamped["x"]; y = clamped["y"]
        ok = user32.SetWindowPos(hwnd, None, x, y, win_width, win_height, 0x0004 | 0x0040)
        if not ok:
            raise AgentError(f"SetWindowPos non riuscito: errore {ctypes.get_last_error()}")
        time.sleep(0.25)
        # App UWP/Impostazioni a volte ignorano il primo SetWindowPos
        # o si ri-massimizzano sul monitor vecchio: secondo tentativo
        # con restore esplicito se il centro non e' nel target.
        probe = RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(probe)):
            cx = (probe.left + probe.right) // 2
            cy = (probe.top + probe.bottom) // 2
            if not (left <= cx < left + width and
                    top <= cy < top + height):
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                time.sleep(0.2)
                user32.SetWindowPos(hwnd, None, x, y, win_width,
                                    win_height, 0x0004 | 0x0040)
                time.sleep(0.25)
        activation = self._activate_window_hwnd(hwnd, timeout=1.2)
        title_buffer = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, title_buffer, 512)
        # Verifica fresca: posizione reale dopo lo spostamento.
        after = RECT()
        verified = bool(user32.GetWindowRect(hwnd, ctypes.byref(after))
                        and not user32.IsIconic(hwnd))
        actual = ({"x": int(after.left), "y": int(after.top),
                   "width": int(after.right - after.left),
                   "height": int(after.bottom - after.top)}
                  if verified else
                  {"x": x, "y": y, "width": win_width,
                   "height": win_height})
        inside = bool(verified
                      and left <= actual["x"] + actual["width"] // 2
                      < left + width
                      and top <= actual["y"] + actual["height"] // 2
                      < top + height)
        self._invalidate_ui_cache()
        if verified and not inside:
            raise AgentError(
                f"Finestra {title_buffer.value or hwnd} non spostata "
                f"su monitor {selected}: resta a "
                f"{actual['x']},{actual['y']} (centro fuori target)",
                409)
        return {
            "moved": True, "title": title_buffer.value,
            "process_name": process_name0,
            "process_normalized": normalize_process_name(process_name0),
            "window_key": canonical_window_key(hwnd),
            "mouse_used": False, "keyboard_used": False,
            "input_mode": "win32-api",
            "native_handle": hwnd, "monitor": selected,
            **actual, "requested_x": x, "requested_y": y,
            "monitor_bounds": bounds, "verified": verified,
            "inside_monitor": inside, "scanned_at": time.time(),
            "activation": activation,
            "foreground_verified": bool(activation.get("verified")),
        }

    def launch_app(self, app: str, monitor: str | None = None,
                   verify_timeout_ms: int | None = None) -> dict[str, Any]:
        """Lancia entry catalogo verificata (nome IT/EN, alias, AUMID).

        v63: allowlist inglese notepad/explorer/calculator rifiutava
        "Blocco note" pur launchable=true nel catalogo. Ora stessa
        risoluzione di command launch: catalogo -> open_app_path.
        """
        self._require_input()
        try:
            before_windows = [dict(item) for item in self.list_windows()
                              if isinstance(item, dict)]
        except Exception:
            before_windows = []
        before = {int(item.get("native_handle") or 0)
                  for item in before_windows}
        try:
            catalog = self.app_catalog(query="")
            resolved = self.resolve_app_entry(
                list(catalog.get("apps") or []), query=app)
        except AgentError:
            if platform.system() == "Windows":
                raise
            legacy = {"notepad": "notepad", "blocco note": "notepad",
                      "explorer": "explorer",
                      "esplora file": "explorer",
                      "calculator": "calculator",
                      "calcolatrice": "calculator"}
            key = legacy.get(str(app or "").strip().lower())
            if not key:
                raise
            subprocess.Popen(["xdg-open", "."])
            return {"launched": key, "moved": None,
                    "resolved_from": "legacy-nonwindows",
                    "verified": False}
        entry = resolved["entry"]
        target = resolved["target"]
        opened = self.open_app_path(target.get("path") or "",
                                    target.get("uri") or "")
        # v73: same verifier as command launch — long wait for slow
        # apps, process/title scoring, already-open window counts.
        # The old loop waited 5 s for ANY new external window and
        # failed an already-open app.
        verify_args: dict[str, Any] = {
            "app": app, "_app_entry": entry,
            "_launch_result": dict(opened),
            "_before_windows": before_windows}
        if verify_timeout_ms is not None:
            verify_args["verify_timeout_ms"] = verify_timeout_ms
        verification = self._verify_launch(verify_args, target, before)
        matched = verification.get("matched_window")
        moved = None
        move_warning = ""
        if matched and monitor:
            try:
                moved = self.move_window_to_monitor(
                    int(matched["native_handle"]), monitor,
                    expected_title=str(matched.get("title") or ""),
                    expected_process=str(
                        matched.get("process_name") or ""))
            except Exception as exc:
                moved = None
                move_warning = str(exc)
        return {"launched": entry.get("name"), "moved": moved,
                "move_warning": move_warning,
                "matched_window": matched,
                "matched_existing": bool(
                    verification.get("matched_existing")),
                "launch_state": verification.get("launch_state"),
                "verification": verification,
                "warning": verification.get("warning", ""),
                "app_resolved": self.app_entry_summary(entry),
                "app_candidates": resolved["candidates"],
                "app_match_kind": resolved["match_kind"],
                "app_launch_target": target,
                "resolved_from": "app_catalog",
                "opened_app": opened.get("opened_app"),
                "path": opened.get("path"), "uri": opened.get("uri"),
                "target_path": opened.get("target_path"),
                "working_directory": opened.get("working_directory"),
                "verified": matched is not None}

    def _run_powershell_json(self, script: str, label: str,
                             env_extra: dict[str, str] | None = None,
                             timeout: float = 20.0) -> dict[str, Any]:
        env = child_env()
        env.update(env_extra or {})
        completed = subprocess.run(
            _powershell_file_command(script, label.lower()),
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env,
            check=False)
        lines = [line.strip() for line in completed.stdout.splitlines()
                 if line.strip().startswith("{")]
        if completed.returncode != 0 or not lines:
            raise AgentError(
                f"{label} non riuscito: " + _clean_powershell_error(
                    completed.stderr.strip() or completed.stdout.strip()),
                500)
        try:
            result = json.loads(lines[-1])
        except ValueError as exc:
            raise AgentError(f"{label}: risposta non JSON", 500) from exc
        if not isinstance(result, dict) or not result:
            raise AgentError(f"{label}: risposta vuota", 500)
        return result

    def screen_info(self, monitor: str | None = None,
                    force_fresh: bool = False) -> dict[str, Any]:
        selected = self.normalize_monitor(monitor)
        if force_fresh:
            # v73: explicit screenshot/screen-info must never serve a
            # stale cached frame after an action/handoff.
            self.last_screens.pop(selected, None)
            return self.capture_frame(selected, force_fresh=True)[1]
        cached = self.last_screens.get(selected)
        # Cache pre-crop/post-crop incoerente con la regione corrente:
        # ricattura, altrimenti la pagina conferma geometria vecchia
        # sopra immagine ritagliata (overlay stirato, batteria v31).
        if cached and (cached.get("crop_region") or None) != (
                self._capture_region_payload() or None):
            cached = None
            self.last_screens.pop(selected, None)
        if cached and cached.get("width"):
            info = dict(cached)
            info["metrics"] = self.stream_metrics()
            info["fps"] = info["metrics"].get("fps")
            return info
        return self.capture_frame(selected)[1]

    def monitor_bounds(self, monitor: str | None = None) -> dict[str, Any]:
        """Bounds del monitor INTERO (mai la regione crop): Porta qui e
        taskbar devono centrare sul monitor, non sul ritaglio."""
        selected = self.normalize_monitor(monitor)
        detected = self.available_monitors()
        if detected:
            if selected == "all":
                left = min(i["left"] for i in detected); top = min(i["top"] for i in detected)
                right = max(i["left"] + i["width"] for i in detected)
                bottom = max(i["top"] + i["height"] for i in detected)
                return {"left": left, "top": top, "width": right-left, "height": bottom-top}
            chosen = next((i for i in detected if str(i.get("number")) == selected or (selected == "primary" and i.get("primary"))), None)
            if chosen and chosen.get("width"):
                return {k: int(chosen[k]) for k in ("left","top","width","height")}
        full = self._full_screens.get(selected)
        if full and full.get("width"):
            return dict(full)
        info = self.screen_info(selected)
        bounds = info.get("monitor_bounds") or {}
        if bounds.get("width"):
            return {key: int(bounds.get(key) or 0)
                    for key in ("left", "top", "width", "height")}
        return {"left": int(info.get("left") or 0),
                "top": int(info.get("top") or 0),
                "width": int(info.get("width") or 1920),
                "height": int(info.get("height") or 1080)}

    def raise_taskbar(self, monitor: str | None = None,
                      allow_physical: bool = False) -> dict[str, Any]:
        """Alza taskbar auto-hide via ctypes Win32 diretto.

        Prima PowerShell+Add-Type ricompilava C# a ogni chiamata:
        caricamento >10 s in batteria v34. Qui FindWindowEx/
        SHAppBarMessage/SetWindowPos in-process, hover reale con
        dwell, verifica rect finale. Nessun processo esterno.
        """
        if sys.platform != "win32":
            return {"taskbar": "not_windows", "verified": False,
                    "mouse_used": False, "mouse_restored": False,
                    "input_mode": "win32-api",
                    "physical_hover_skipped": not allow_physical}
        self._require_input()
        selected = self.normalize_monitor(monitor) if monitor \
            else self.config.monitor
        bounds = self.monitor_bounds(selected)
        x = bounds["left"] + bounds["width"] // 2
        y = bounds["top"] + bounds["height"] - 1
        user32 = ctypes.windll.user32
        self._win32_prototypes(user32)
        user32.FindWindowExW.restype = ctypes.c_void_p
        user32.FindWindowExW.argtypes = [ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p]


        # Niente SHAppBarMessage ABM_SETSTATE: lParam=2
        # (ABS_ALWAYSONTOP senza ABS_AUTOHIDE) spegneva l'auto-hide
        # dell'utente in modo permanente per alzare la taskbar una
        # volta. ShowWindow+SetWindowPos+hover bastano e sono
        # reversibili dalla shell stessa.
        raised = []
        for class_name in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
            hwnd = None
            while True:
                hwnd = user32.FindWindowExW(None, hwnd, class_name, None)
                if not hwnd:
                    break
                rect = RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
                bar_height = max(40, min(120, rect.bottom - rect.top))
                if bar_height > 80:
                    bar_height = 48
                center_x = (rect.left + rect.right) // 2
                on_monitor = (bounds["left"] <= center_x
                              < bounds["left"] + bounds["width"])
                if on_monitor:
                    user32.ShowWindow(hwnd, 5)
                    user32.SetWindowPos(
                        hwnd, ctypes.c_void_p(-1), bounds["left"],
                        bounds["top"] + bounds["height"] - bar_height,
                        bounds["width"], bar_height, 0x0050)
                after = RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(after))
                raised.append({
                    "hwnd": int(hwnd), "class": class_name,
                    "visible": bool(user32.IsWindowVisible(hwnd)),
                    "on_monitor": bool(on_monitor),
                    "left": after.left, "top": after.top,
                    "right": after.right, "bottom": after.bottom,
                    "height": after.bottom - after.top})
        hover_info = {"mouse_used": False, "mouse_restored": False,
                      "user_cursor_before": None,
                      "user_cursor_after": None}
        if allow_physical:
            with self._preserve_user_cursor("taskbar-hover") as info:
                self._mouse_move_absolute(x, y)
                time.sleep(0.35)
            hover_info = info
        else:
            time.sleep(0.1)
        # Rect freschi DOPO hover+restore: auto-hide puo' richiudersi
        # appena il cursore torna lontano (verifica stale v40).
        for _poll in range(3):
            for entry in raised:
                rect = RECT()
                if user32.GetWindowRect(entry["hwnd"],
                                        ctypes.byref(rect)):
                    entry.update({
                        "visible": bool(user32.IsWindowVisible(
                            entry["hwnd"])),
                        "left": rect.left, "top": rect.top,
                        "right": rect.right, "bottom": rect.bottom,
                        "height": rect.bottom - rect.top})
            if any(w["visible"] and w["on_monitor"]
                   and w["top"] <= bounds["top"] + bounds["height"]
                   - w["height"] + 8 for w in raised):
                break
            time.sleep(0.1)
        self._invalidate_ui_cache()
        # Verificato solo se la taskbar DI QUESTO monitor è alzata
        # sul suo bordo inferiore: una taskbar secondaria visibile
        # su un altro monitor non prova nulla per questo.
        verified = any(
            w["visible"] and w["on_monitor"] and w["height"] >= 20
            and bounds["left"] - 8 <= w["left"]
            and w["right"] <= bounds["left"] + bounds["width"] + 8
            and bounds["top"] + bounds["height"] - 8 <= w["bottom"]
            <= bounds["top"] + bounds["height"] + 8
            and w["top"] <= bounds["top"] + bounds["height"]
            - w["height"] + 8
            for w in raised)
        return {"taskbar": "raised" if verified else "unverified",
                "verified": verified, "monitor": selected,
                "windows": raised,
                "hover_x": x if allow_physical else None,
                "hover_y": y if allow_physical else None,
                "physical_hover_skipped": not allow_physical,
                "mouse_used": bool(hover_info.get("mouse_used")),
                "mouse_restored": bool(hover_info.get("mouse_restored")),
                "user_cursor_before": hover_info.get("user_cursor_before"),
                "user_cursor_after": hover_info.get("user_cursor_after"),
                "keyboard_used": False,
                "input_mode": ("physical-sendinput" if allow_physical
                               else "win32-api"),
                "monitor_bounds": bounds, "method": "ctypes-win32"}

    def move_foreground_to_monitor(self, monitor: str | None = None) -> dict[str, Any]:
        """Porta la finestra attiva (o ultima esterna fresca) qui.

        Delega a move_window_to_monitor: shell-check, identità,
        restore minimizzata e 409 se fuori target sono gli stessi
        di Porta qui (niente moved=True senza conferma).
        """
        self._require_input()
        if platform.system() != "Windows":
            raise AgentError("Spostamento finestra disponibile solo su Windows")
        selected = self.normalize_monitor(monitor)
        user32 = ctypes.windll.user32
        self._win32_prototypes(user32)
        hwnd = int(user32.GetForegroundWindow() or 0)
        title = ""
        process_name = ""
        class_name = ""
        if hwnd:
            title_buffer = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, title_buffer, 512)
            title = title_buffer.value
            class_buffer = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, class_buffer, 256)
            class_name = class_buffer.value
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            process_name = self._process_name_for_pid(int(pid.value))
        if not hwnd or self._is_shell_or_control_window(
                class_name, process_name, title):
            remembered = self._last_external_window or {}
            remembered_handle = int(remembered.get("native_handle") or 0)
            remembered_at = float(remembered.get("remembered_at") or 0)
            fresh = remembered_at and time.time() - remembered_at < 10
            title_ok = True
            if remembered_handle and user32.IsWindow(remembered_handle):
                buf = ctypes.create_unicode_buffer(512)
                user32.GetWindowTextW(remembered_handle, buf, 512)
                title_ok = (not remembered.get("title")
                            or buf.value == remembered.get("title"))
            if remembered_handle and fresh and title_ok and \
                    user32.IsWindow(remembered_handle):
                hwnd = remembered_handle
                title = str(remembered.get("title") or "")
                process_name = str(remembered.get("process_name") or "")
            else:
                with self.state_lock:
                    self._last_external_window = None
                self._invalidate_ui_cache()
                raise AgentError(
                    "La finestra attiva è Brave/shell di controllo; "
                    "nessuna app esterna fresca (<10 s, identità "
                    "verificata) da spostare", 409)
        return self.move_window_to_monitor(
            hwnd, selected, expected_title=title,
            expected_process=process_name,
            expected_window_key=canonical_window_key(hwnd))
