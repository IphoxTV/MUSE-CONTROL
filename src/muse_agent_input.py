"""Mouse, keyboard and input-gate behaviour for LocalAgent.

Methods are moved verbatim from LocalAgent; the mixin is not usable
standalone and relies on LocalAgent state initialised in agent.py.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
import ctypes
import platform
import re
import shutil
import subprocess
import time
from contextlib import contextmanager

from muse_agent_common import (
    AgentError, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE,
    SCRIPT_LIKE_SUFFIXES, STALE_INPUT_SECONDS, _WinInput,
    _win_key_input, _win_mouse_input, registry_reason_in_file,
    registry_touch_detected, normalize_process_name,
    parse_window_key, canonical_window_key, x11_window_class, x11_top_window,
)


class InputMixin:
    # ------------------------------------------------------------------
    # Input
    # ------------------------------------------------------------------
    def _require_input(self) -> None:
        if not self.config.enable_input:
            raise AgentError(
                "Input disabled. Restart the agent with --enable-input "
                "only when you want to allow clicks and keyboard.",
                403,
            )

    # ------------------------------------------------------------------
    # Physical input: START.bat arms it from the start with no
    # expiry; without the flag it stays disarmed until approval.
    # ------------------------------------------------------------------
    def _startup_physical_state(self):
        """START.bat arms physical input at startup, no expiry."""
        if self.config.enable_input and getattr(
                self.config, "enable_physical_input_start", False):
            return True, {
                "status": "approved", "request_id": None,
                "reason": "physical input enabled at startup by START.bat",
                "target": None, "source": "startup-user-launch",
                "requested_by": "user", "decided_by": "user-launch",
                "expired_reason": None, "ttl_seconds": None,
                "expires": False, "no_expiry": True,
                "startup_enabled": True}
        return False, {"status": "none"}

    def _consent_locked(self) -> dict[str, Any]:
        consent = getattr(self, "_physical_consent", None)
        if not isinstance(consent, dict):
            consent = {"status": "none"}
            self._physical_consent = consent
        return consent

    def physical_input_state(self) -> dict[str, Any]:
        with self.state_lock:
            consent = self._consent_locked()
            armed = bool(getattr(self, "_physical_armed", False)
                         and self.config.enable_input
                         and consent.get("status") == "approved")
            if getattr(self, "_physical_armed", False) and not armed:
                self._physical_armed = False
                self._physical_client_id = ""
            public = {k: consent.get(k) for k in (
                "status", "request_id", "reason", "target", "source",
                "requested_by", "decided_by", "expired_reason")}
            # v67: nessuna scadenza, per task lunghe. Resta ARMATO
            # finche' utente disarma in pagina o chiude agente.
            public.update({
                "ttl_seconds": None, "expires": False,
                "no_expiry": True,
                "request_expires_in_seconds": None,
                "approved_expires_in_seconds": None,
                "startup_enabled": bool(getattr(
                    self.config, "enable_physical_input_start", False)),
                "disarmable_by_user": True,
                "dom_visible": True, "guide": "docs/FOR-MUSE.md",
                "bot_must_never_approve": True})
            return {
                "physical_armed": armed,
                "input_armed": armed,
                "input_enabled": bool(self.config.enable_input),
                "physical_expires_in_seconds": None,
                "physical_no_expiry": True,
                "physical_startup_enabled": public["startup_enabled"],
                "physical_disarmable_by_user": True,
                "physical_shared_session": True,
                "physical_multi_tab": True,
                "physical_client_id": (
                    getattr(self, "_physical_client_id", "") if armed else ""),
                "physical_default": (
                    "physical-armed-at-startup" if public["startup_enabled"]
                    else "semantic-api"),
                "physical_consent": public,
                "physical_consent_status": public["status"],
                "mouse_restore": True,
                "indicator": (
                    "Physical input ARMED with no expiry: "
                    "shared mouse/keyboard, disarmable on the page"
                    if armed else
                    "Physical input DISARMED: user mouse protected"),
            }

    def request_physical_input(self, reason: str,
                               target_identity: Any = None,
                               ttl_seconds: int = 120,
                               request_ttl_seconds: int = 120,
                               client_id: str = "") -> dict[str, Any]:
        """Muse chiede; NON arma. Solo l'utente approva in pagina."""
        self._require_input()
        reason = str(reason or "").strip()[:300]
        if not reason:
            raise AgentError("Richiesta input fisico senza motivo", 400)
        # ttl_* accettati per compatibilita' payload, ignorati:
        # v67 consenso senza scadenza.
        _ = (ttl_seconds, request_ttl_seconds)
        target = self._normalize_keyboard_target(target_identity) \
            if isinstance(target_identity, dict) else {}
        if target and not target.get("native_handle"):
            target = {}
        import uuid
        with self.state_lock:
            current = self._consent_locked()
            if getattr(self, "_physical_armed", False) and \
                    current.get("status") == "approved":
                # Gia' ARMATO dall'avvio/utente: richiesta non
                # disarma; aggiorna solo motivo/target lock.
                current["reason"] = reason
                if target:
                    current["target"] = target
                mode = "physical-consented"
            else:
                self._physical_armed = False
                self._physical_expires_at = None
                self._physical_client_id = ""
                self._physical_consent = {
                    "status": "pending",
                    "request_id": uuid.uuid4().hex[:16],
                    "reason": reason, "target": target or None,
                    "source": "bot-request", "requested_by": "muse",
                    "decided_by": None, "ttl_seconds": None,
                    "expires": False, "no_expiry": True,
                    "client_id": str(client_id or "")[:100]}
                mode = "consent-pending"
        state = self.physical_input_state()
        return {**state, "verified": True, "mouse_used": False,
                "keyboard_used": False, "input_mode": mode,
                "ttl_seconds": None}

    def decide_physical_input(self, approved: bool,
                              request_id: str = "",
                              client_id: str = "") -> dict[str, Any]:
        """Decisione utente in pagina: approva/nega la richiesta pendente."""
        state = self.physical_input_state()
        consent = state["physical_consent"]
        if consent["status"] != "pending":
            raise AgentError(
                f"Nessuna richiesta input fisico pendente "
                f"(stato={consent['status']})", 409)
        if request_id and request_id != consent.get("request_id"):
            raise AgentError("request_id consenso non corrispondente", 409)
        if not approved:
            with self.state_lock:
                self._consent_locked()["status"] = "denied"
                self._consent_locked()["decided_by"] = "user-page"
                self._physical_armed = False
                self._physical_expires_at = None
            restore = self._restore_pending_cursor()
            return {**self.physical_input_state(), **restore,
                    "verified": True,
                    "mouse_used": bool(restore.get("mouse_used")),
                    "keyboard_used": False, "input_mode": "semantic-api",
                    "ttl_seconds": None}
        self._require_input()
        with self.state_lock:
            raw = self._consent_locked()
            raw["status"] = "approved"
            raw["decided_by"] = "user-page"
            raw["source"] = "user-approval"
            raw["ttl_seconds"] = None
            raw["expires"] = False
            raw["no_expiry"] = True
            self._physical_armed = True
            self._physical_expires_at = None
            self._physical_client_id = str(
                client_id or raw.get("client_id") or "")[:100]
        return {**self.physical_input_state(), "verified": True,
                "mouse_used": False, "keyboard_used": False,
                "input_mode": "physical-consented", "ttl_seconds": None}

    def set_physical_input(self, armed: bool, ttl_seconds: int = 120,
                           client_id: str = "",
                           target_identity: Any = None,
                           reason: str = "") -> dict[str, Any]:
        """Toggle utente HUD: armare qui E' l'approvazione esplicita.

        Muse non deve mai chiamarla da solo: usa
        request_physical_input e aspetta decide dell'utente.
        """
        if armed:
            self._require_input()
        _ = ttl_seconds  # compatibilita': nessuna scadenza v67
        target = self._normalize_keyboard_target(target_identity) \
            if isinstance(target_identity, dict) else {}
        if target and not target.get("native_handle"):
            target = {}
        with self.state_lock:
            self._physical_armed = bool(armed)
            self._physical_expires_at = None
            self._physical_client_id = str(client_id or "")[:100] if armed else ""
            self._physical_consent = {
                "status": "approved" if armed else "revoked",
                "request_id": None,
                "reason": str(reason or "toggle utente HUD")[:300],
                "target": target or None, "source": "user-toggle",
                "requested_by": "user",
                "decided_by": "user-page" if armed else "user-page",
                "ttl_seconds": None, "expires": False, "no_expiry": True}
        restore = {}
        if not armed:
            restore = self._restore_pending_cursor()
        state = self.physical_input_state()
        return {**state, **restore, "verified": True,
                "mouse_used": bool(restore.get("mouse_used")),
                "keyboard_used": False, "input_mode": "semantic-api",
                "ttl_seconds": None, "expires": False, "no_expiry": True}

    def _physical_allowed(self, payload: dict[str, Any] | None) -> bool:
        payload = payload or {}
        state = self.physical_input_state()
        if not state["physical_armed"] or payload.get("physical_armed") is not True:
            return False
        if state["physical_consent_status"] != "approved":
            return False
        # v76 multi-tab: consent belongs to the authenticated
        # shared session, not to one tab/client id. Refresh or a
        # second tab on the same screen keeps the same ARMED state;
        # disarming in any tab disarms the shared session.
        return True

    def _require_physical(self, payload: dict[str, Any] | None,
                          action: str) -> None:
        self._require_input()
        if not self._physical_allowed(payload):
            consent = self.physical_input_state()["physical_consent"]
            error = AgentError(
                f"Physical input DISARMED (consent={consent['status']}): "
                f"{action} not executed and the user mouse was not "
                "moved. Muse: call request_physical_input with a "
                "reason/target, then wait for user approval on the "
                "page; never approve it yourself. "
                "See docs/FOR-MUSE.md.", 403)
            error.kind = "physical_not_armed"  # type: ignore[attr-defined]
            error.details = {"kind": "physical_not_armed",
                             "consent_status": consent["status"],
                             "mouse_used": False, "keyboard_used": False}
            raise error
        target = (self.physical_input_state()["physical_consent"]
                  .get("target") or {})
        if target.get("native_handle"):
            foreground = self._foreground_probe_identity()
            if int(foreground.get("native_handle") or 0) != int(
                    target["native_handle"]):
                with self.state_lock:
                    self._physical_armed = False
                    self._physical_expires_at = None
                    self._consent_locked()["status"] = "revoked"
                    self._consent_locked()["expired_reason"] = (
                        "target cambiato: consenso revocato")
                self._restore_pending_cursor()
                error = AgentError(
                    "Target consenso cambiato: input fisico revocato, "
                    f"{action} non eseguito, cursore ripristinato.", 409)
                error.kind = "physical_target_changed"  # type: ignore[attr-defined]
                error.details = {"kind": "physical_target_changed",
                                 "mouse_used": False,
                                 "keyboard_used": False,
                                 "consent_status": "revoked"}
                raise error

    def _get_user_cursor(self) -> tuple[int, int] | None:
        try:
            if platform.system() == "Windows":
                self._ensure_dpi_awareness()
                user32 = ctypes.windll.user32
                self._win32_prototypes(user32)
                point = self._POINT()
                if user32.GetCursorPos(ctypes.byref(point)):
                    return int(point.x), int(point.y)
                return None
            xdotool = shutil.which("xdotool")
            if not xdotool:
                return None
            done = subprocess.run(
                [xdotool, "getmouselocation", "--shell"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3, check=False)
            values = dict(line.split("=", 1) for line in
                          done.stdout.splitlines() if "=" in line)
            return int(values["X"]), int(values["Y"])
        except Exception:
            return None

    def _set_user_cursor(self, point: tuple[int, int] | None) -> bool:
        if point is None:
            return False
        try:
            if platform.system() == "Windows":
                self._ensure_dpi_awareness()
                user32 = ctypes.windll.user32
                self._win32_prototypes(user32)
                return bool(user32.SetCursorPos(int(point[0]), int(point[1])))
            xdotool = shutil.which("xdotool")
            if not xdotool:
                return False
            done = subprocess.run(
                [xdotool, "mousemove", str(point[0]), str(point[1])],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3, check=False)
            return done.returncode == 0
        except Exception:
            return False

    def _cursor_origin_acquire(self):
        """Unico proprietario origine: primo move del gesto la salva.

        Hover/move precedenti non devono avvelenare il before del
        clic seguente (batteria v40: restore sul target hover).
        """
        origin = getattr(self, "_cursor_restore_point", None)
        if origin is None:
            origin = self._get_user_cursor()
            self._cursor_restore_point = origin
            self._cursor_origin_at = time.monotonic()
        return origin

    def _restore_user_cursor(self, before=None) -> dict[str, Any]:
        if before is None:
            before = getattr(self, "_cursor_restore_point", None)
        info: dict[str, Any] = {
            "mouse_used": before is not None,
            "mouse_restored": False, "mouse_restored_exact": False,
            "user_cursor_before": list(before) if before else None,
            "user_cursor_after": None, "cursor_delta": None,
            "restore_error": None, "restore_attempts": 0}
        if before is None:
            info["restore_error"] = "origine cursore utente non nota"
            return info
        after = None
        for attempt in range(3):
            info["restore_attempts"] = attempt + 1
            self._set_user_cursor(before)
            if attempt:
                time.sleep(0.04)
            after = self._get_user_cursor()
            if after is not None and max(
                    abs(after[0] - before[0]),
                    abs(after[1] - before[1])) <= 2:
                break
        info["user_cursor_after"] = list(after) if after else None
        if after is not None:
            delta = max(abs(after[0] - before[0]),
                        abs(after[1] - before[1]))
            info["cursor_delta"] = delta
            info["mouse_restored_exact"] = after == before
            info["mouse_restored"] = delta <= 2
            if not info["mouse_restored"]:
                info["restore_error"] = (
                    f"cursore a {delta}px dall'origine dopo retry")
        else:
            info["restore_error"] = "posizione cursore non leggibile"
        if info["mouse_restored"] and getattr(
                self, "_cursor_restore_point", None) == before:
            self._cursor_restore_point = None
        return info

    def _restore_pending_cursor(self) -> dict[str, Any]:
        if getattr(self, "_cursor_restore_point", None) is None:
            return {"mouse_restored": False, "mouse_used": False}
        return self._restore_user_cursor()

    @contextmanager
    def _preserve_user_cursor(self, label: str = "physical"):
        # RLock: preserve annidati (raise+clic) restore una volta sola,
        # con l'origine acquisita dal primo gesto (anche hover).
        with self._input_event_lock:
            depth = int(getattr(self, "_cursor_preserve_depth", 0) or 0)
            self._cursor_preserve_depth = depth + 1
            before = self._cursor_origin_acquire()
            info: dict[str, Any] = {
                "mouse_used": True, "mouse_restored": False,
                "user_cursor_before": list(before) if before else None,
                "user_cursor_after": None,
                "input_mode": "physical-sendinput",
                "physical_armed": True, "cursor_label": label,
            }
            try:
                yield info
            finally:
                self._cursor_preserve_depth = depth
                if depth == 0:
                    info.update(self._restore_user_cursor(before))
                else:
                    info["mouse_restored"] = False
                    info["restore_deferred"] = True

    def _require_scripts(self) -> None:
        if not self.config.enable_scripts:
            raise AgentError(
                "Script execution disabled. "
                "Restart with --enable-scripts.", 403)

    def _require_clipboard(self) -> None:
        if not self.config.enable_clipboard:
            raise AgentError(
                "Clipboard disabled. Start with START.bat or "
                "--enable-clipboard.", 403)

    def _scan_registry_in_file(self, path: Path) -> None:
        """Scan registro su tutto il file prima di aprire.

        Streaming con overlap (registry_reason_in_file): il cap a
        262.144 byte si aggirava con padding di commenti.
        """
        if registry_reason_in_file is not None:
            try:
                hit = registry_reason_in_file(path)
            except OSError:
                hit = ""
        else:  # pragma: no cover - modulo workspace assente
            try:
                text = path.read_bytes()[:262_144].decode(
                    "utf-8", errors="ignore")
            except OSError:
                text = ""
            hit = registry_touch_detected(text) or ""
        if hit:
            raise AgentError(
                "Apertura bloccata: modifica del registro di sistema "
                "rilevata nel file (restrizione MUSE//CONTROL)", 403)
        if path.suffix.lower() == ".url":
            try:
                with path.open("rb") as handle:
                    text = handle.read(262_144).decode(
                        "utf-8", errors="ignore")
            except OSError:
                text = ""
            match = re.search(r"(?im)^\s*URL\s*=\s*(\S+)", text)
            target = match.group(1).strip().strip('"') if match else ""
            lowered = target.lower()
            if lowered.startswith((
                    "file:", "ms-", "javascript:", "vbscript:",
                    "data:", "shell:", "search-ms:", "mk:", "res:")) \
                    or any(lowered.split("?")[0].endswith(suffix)
                           for suffix in SCRIPT_LIKE_SUFFIXES
                           | {".exe", ".lnk", ".reg"}):
                raise AgentError(
                    "Apertura bloccata: .url punta a file/eseguibile "
                    "locale, non a una pagina web", 403)

    def _require_scripts_for_path(self, path: Path) -> None:
        if path.suffix.lower() in SCRIPT_LIKE_SUFFIXES:
            self._require_scripts()
            self._scan_registry_in_file(path)


    @staticmethod
    def _normalize_virtual_desk(x: int, y: int, vx: int, vy: int,
                                vw: int, vh: int) -> tuple[int, int]:
        """Pixel virtual-screen -> 0..65535 (ABSOLUTE|VIRTUALDESK).
        Offset negativi inclusi, denominatore width-1: gli estremi
        mappano esattamente 0 e 65535 su ogni monitor."""
        dx = round((x - vx) * 65535 / max(1, vw - 1))
        dy = round((y - vy) * 65535 / max(1, vh - 1))
        return (max(0, min(65535, dx)), max(0, min(65535, dy)))

    def _ensure_dpi_awareness(self) -> str:
        """PerMonitorV2 prima di metriche/input; fallback dichiarati."""
        if self._dpi_awareness != "unset":
            return self._dpi_awareness
        if platform.system() != "Windows":
            self._dpi_awareness = "n/a"
            return self._dpi_awareness
        user32 = ctypes.windll.user32
        self._win32_prototypes(user32)
        try:
            user32.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
            user32.SetProcessDpiAwarenessContext.argtypes = [
                ctypes.c_void_p]
            user32.SetProcessDPIAware.restype = ctypes.c_bool
            user32.SetProcessDPIAware.argtypes = []
        except Exception:
            pass
        try:
            # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
            if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                self._dpi_awareness = "per-monitor-v2"
                return self._dpi_awareness
        except Exception:
            pass
        try:
            shcore = ctypes.windll.shcore
            if shcore.SetProcessDpiAwareness(2) == 0:  # PER_MONITOR
                self._dpi_awareness = "per-monitor"
                return self._dpi_awareness
        except Exception:
            pass
        try:
            # Il ritorno conta: False = awareness già fissata a un
            # altro livello, dichiarare "system" sarebbe inventato.
            self._dpi_awareness = (
                "system" if user32.SetProcessDPIAware() else "rejected")
        except Exception:
            self._dpi_awareness = "failed"
        return self._dpi_awareness

    def _send_input_windows(self, events: list[tuple], *,
                            action: str = "",
                            point: tuple[int, int] | None = None) -> dict:
        """SendInput atomico verificato: una chiamata, ritorno ==
        richiesti o errore con GetLastError. Eventi: ("mouse", flags,
        data, (ax, ay)|None) / ("key", vk, scan, flags).
        Diagnostica in _last_input_diag (pagina/status)."""
        self._ensure_dpi_awareness()
        user32 = ctypes.windll.user32

        vx = user32.GetSystemMetrics(76)   # SM_XVIRTUALSCREEN
        vy = user32.GetSystemMetrics(77)   # SM_YVIRTUALSCREEN
        vw = user32.GetSystemMetrics(78)   # SM_CXVIRTUALSCREEN
        vh = user32.GetSystemMetrics(79)   # SM_CYVIRTUALSCREEN
        inputs: list[_WinInput] = []
        normalized = None
        for event in events:
            if event[0] == "mouse":
                _kind, flags, data, at = event
                dx = dy = 0
                if at is not None:
                    dx, dy = self._normalize_virtual_desk(
                        at[0], at[1], vx, vy, vw, vh)
                    normalized = (dx, dy)
                    flags |= 0x8000 | 0x4000  # ABSOLUTE | VIRTUALDESK
                inputs.append(_win_mouse_input(dx, dy, data, flags))
            else:
                _kind, vk, scan, flags = event
                inputs.append(_win_key_input(vk, scan, flags))
        if not inputs:
            return {"inserted": 0, "requested": 0}
        array = (_WinInput * len(inputs))(*inputs)
        user32.SendInput.argtypes = [ctypes.c_uint,
                                     ctypes.POINTER(_WinInput), ctypes.c_int]
        user32.SendInput.restype = ctypes.c_uint
        ctypes.set_last_error(0)
        sent = user32.SendInput(len(inputs), array, ctypes.sizeof(_WinInput))
        error = ctypes.get_last_error()
        diag = {
            "action": action, "requested": len(inputs),
            "inserted": int(sent), "last_error": int(error),
            "sizeof_input": ctypes.sizeof(_WinInput),
            "dpi_awareness": self._dpi_awareness,
            "virtual_screen": {"x": vx, "y": vy, "width": vw, "height": vh},
            "point": list(point) if point else None,
            "normalized": list(normalized) if normalized else None,
            "at": time.time(),
            "note": ("ritorno pieno; UIPI verso finestre elevate può "
                     "restare silenzioso" if sent == len(inputs) else
                     "inserimento parziale/zero: verificare UIPI/integrità"),
        }
        with self.state_lock:
            self._last_input_diag = diag
        if sent != len(inputs):
            raise AgentError(
                f"SendInput {action or 'input'}: inseriti {sent}/"
                f"{len(inputs)}, errore Windows {error} "
                f"(sizeof(INPUT)={ctypes.sizeof(_WinInput)}, "
                f"DPI={self._dpi_awareness})", 500)
        return diag

    def _view_bounds(self, monitor: str | None = None) -> dict[str, int]:
        """Vista mostrata corrente: regione crop se attiva, altrimenti
        monitor intero. È l'origine delle coordinate semantiche/clic."""
        selected = self.normalize_monitor(monitor)
        region = self._region_for_monitor(selected)
        if region is not None:
            return {"left": int(region.x), "top": int(region.y),
                    "width": int(region.width),
                    "height": int(region.height)}
        info = self.last_screens.get(selected)
        if info and info.get("width") and not info.get("crop_applied"):
            return {"left": int(info.get("left") or 0),
                    "top": int(info.get("top") or 0),
                    "width": int(info["width"]),
                    "height": int(info["height"])}
        bounds = self.monitor_bounds(selected)
        return {"left": bounds["left"], "top": bounds["top"],
                "width": bounds["width"], "height": bounds["height"]}

    def _absolute_point(
        self, x: int, y: int, monitor: str | None = None
    ) -> tuple[int, int]:
        """Coordinate vista (0..view) -> virtual-screen assolute.

        Con crop server attivo l'origine è la regione, anche se
        ``last_screens`` è ancora il frame pieno precedente: niente
        disallineamento semantica/zoom.
        """
        selected = self.normalize_monitor(monitor)
        view = self._view_bounds(selected)
        width, height = view["width"], view["height"]
        if not (0 <= x < width and 0 <= y < height):
            raise AgentError(
                f"Coordinate fuori vista: ({x},{y}) per monitor "
                f"{selected} vista {width}x{height} "
                f"origine ({view['left']},{view['top']})"
            )
        ax, ay = view["left"] + x, view["top"] + y
        # v77-A mosaico: il bounding box virtuale contiene zone
        # morte (monitor di altezze diverse). Un punto li' non e'
        # su nessuno schermo: rifiuto prima dell'input, mai clic
        # sul nero sperando che cada sul monitor giusto.
        owner_fn = getattr(self, "monitor_at_absolute", None)
        if selected == "all" and callable(owner_fn):
            try:
                known = bool(self.available_monitors())
            except Exception:
                known = False
            if known and owner_fn(ax, ay) is None:
                raise AgentError(
                    f"Punto ({ax},{ay}) nella zona morta del "
                    "mosaico: su nessuno schermo; nessun input "
                    "inviato", 400,
                    details={"kind": "point_outside_monitors",
                             "executed": False,
                             "absolute_x": ax, "absolute_y": ay})
        return (ax, ay)

    def click(
        self,
        x: int,
        y: int,
        button: str = "left",
        double: bool = False,
        monitor: str | None = None,
    ) -> dict[str, Any]:
        self._require_input()
        if button not in {"left", "right", "middle"}:
            raise AgentError("Pulsante mouse non valido")
        ax, ay = self._absolute_point(x, y, monitor)
        with self._preserve_user_cursor("click") as info:
            if platform.system() == "Windows":
                view = self._view_bounds(monitor)
                dwell = 0.22 if y >= view["height"] - 90 else 0.03
                self._click_windows(ax, ay, button, double, dwell=dwell)
            else:
                self._click_linux(ax, ay, button, double)
        mapping_fn = getattr(self, "point_mapping", None)
        mapping = mapping_fn(x, y, monitor) if callable(
            mapping_fn) else None
        return {**info, "absolute_x": ax, "absolute_y": ay,
                "button": button, "double": bool(double),
                "monitor_number": (mapping or {}).get("monitor_number"),
                "monitor_label": (mapping or {}).get("monitor_label"),
                "point_mapping": mapping}

    def _click_windows(self, x: int, y: int, button: str, double: bool,
                       dwell: float = 0.03) -> None:
        flags = {
            "left": (0x0002, 0x0004),
            "right": (0x0008, 0x0010),
            "middle": (0x0020, 0x0040),
        }[button]
        # Dwell reale tra move e down: taskbar auto-hide/Start consumava
        # il primo clic atomico per alzarsi (solo tooltip v34, doppio
        # clic visivo apriva). Move, attesa, poi down/up.
        self._send_input_windows(
            [("mouse", 0x0001, 0, (x, y))],
            action=f"click-{button}-move", point=(x, y))
        time.sleep(max(0.0, min(0.5, dwell)))
        # v67: down/up in batch separati con dwell reale. Il batch
        # unico down+up (e down/up/down/up/move per doppio) veniva
        # coalescato/ignorato da shell e app per destro/doppio,
        # mentre il sinistro semplice passava. Sequenza classica:
        # down, 35 ms, up; doppio: 90 ms tra i clic, nessun move
        # intermedio e nessun restore cursore tra i due clic.
        for index in range(2 if double else 1):
            if index:
                time.sleep(0.09)
            self._send_input_windows(
                [("mouse", flags[0], 0, (x, y))],
                action=f"click-{button}-down-{index + 1}", point=(x, y))
            time.sleep(0.035)
            self._send_input_windows(
                [("mouse", flags[1], 0, (x, y))],
                action=f"click-{button}-up-{index + 1}", point=(x, y))

    def _click_linux(self, x: int, y: int, button: str, double: bool) -> None:
        xdotool = shutil.which("xdotool")
        if not xdotool:
            # v81 E2E on a fresh VM: xdotool may be absent while the
            # XTest path used by direct clicks is available. Physical
            # Linux click falls back to the same server-side XTest;
            # Windows never reaches here.
            xt = self._xtest() if hasattr(self, "_xtest") else None
            if xt is None:
                raise AgentError("xdotool non installato: input Linux non disponibile", 501)
            X, disp, xtest = xt
            try:
                disp.screen().root.warp_pointer(x, y); disp.sync()
                num = {"left": 1, "middle": 2, "right": 3}[button]
                for index in range(2 if double else 1):
                    if index: time.sleep(0.12)
                    xtest.fake_input(disp, X.ButtonPress, num); disp.sync()
                    time.sleep(0.05)
                    xtest.fake_input(disp, X.ButtonRelease, num); disp.sync()
            finally:
                disp.close()
            return
        button_number = {"left": "1", "middle": "2", "right": "3"}[button]
        # No --sync: if the pointer is already at the target, xdotool can
        # wait forever for a movement event that will never arrive.
        command = [xdotool, "mousemove", str(x), str(y), "click"]
        if double:
            command.extend(["--repeat", "2", "--delay", "120"])
        command.append(button_number)
        completed = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False
        )
        if completed.returncode != 0:
            raise AgentError("Clic Linux non riuscito: " + completed.stderr.strip(), 500)


    # ------------------------------------------------------------------
    # Target tastiera bloccato (v45, sicurezza): mai foreground generico.
    # Incident: typed text landed in the user's open chats while
    # they were using the PC. type/key/key_down richiedono target_identity
    # esplicita (hwnd+processo+titolo), verificata immediatamente prima
    # e prima di OGNI chunk; foreground cambiato o Brave/chat/Muse
    # = abort, zero caratteri dopo lo switch. Fisico armato non basta.
    # Default sicuro resta semantic_set_value (identita' UIA esatta).
    # ------------------------------------------------------------------
    _FORBIDDEN_KEYBOARD_PROCESSES = {
        "brave", "chrome", "msedge", "firefox", "opera", "vivaldi",
        "arc", "chromium",
        "whatsapp", "telegram", "discord", "slack", "teams", "ms-teams",
        "messenger", "signal", "skype", "zoom", "chatgpt", "claude",
        "shellexperiencehost", "startmenuexperiencehost", "searchhost",
        "textinputhost",
    }
    _FORBIDDEN_KEYBOARD_CLASSES = {
        "shell_traywnd", "progman", "workerw",
    }

    @classmethod
    def _keyboard_target_forbidden(cls, identity: dict[str, Any]) -> str:
        proc = normalize_process_name(
            identity.get("process_name") or identity.get("process"))
        title = str(identity.get("title") or "").casefold()
        if proc in cls._FORBIDDEN_KEYBOARD_PROCESSES:
            return f"processo vietato per tastiera fisica: {proc}"
        class_name = str(identity.get("class_name") or "").casefold()
        if class_name in cls._FORBIDDEN_KEYBOARD_CLASSES:
            return f"classe shell vietata per tastiera fisica: {class_name}"
        if proc == "explorer" and class_name not in (
                "cabinetwclass", "#32770", ""):
            return "shell Explorer vietata per tastiera fisica"
        if "muse//control" in title:
            return "finestra MUSE//CONTROL vietata"
        if "muse" in title and ("chat" in title or "brio" in title):
            return "chat Muse vietata"
        return ""

    @staticmethod
    def _normalize_keyboard_target(target: Any) -> dict[str, Any]:
        if not isinstance(target, dict):
            return {}
        handle = target.get("native_handle") or parse_window_key(
            target.get("window_key"))
        try:
            handle = int(handle or 0)
        except (TypeError, ValueError):
            handle = 0
        return {
            "native_handle": handle,
            "window_key": canonical_window_key(handle),
            "process_name": str(target.get("process_name")
                                or target.get("process") or ""),
            "title": str(target.get("title") or ""),
            "class_name": str(target.get("class_name") or ""),
            "pid": int(target.get("pid") or 0),
            "child_handle": int(target.get("child_handle") or 0),
        }

    def _foreground_probe_identity(self) -> dict[str, Any]:
        """Identita' foreground reale ora (hwnd/titolo/processo/classe)."""
        if platform.system() == "Windows":
            try:
                user32 = ctypes.windll.user32  # type: ignore[attr-defined]
                self._win32_prototypes(user32)
                hwnd = int(user32.GetForegroundWindow() or 0)
                if not hwnd:
                    return {}
                length = int(user32.GetWindowTextLengthW(hwnd) or 0)
                buf = ctypes.create_unicode_buffer(max(2, length + 1))
                user32.GetWindowTextW(hwnd, buf, len(buf))
                class_buf = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(hwnd, class_buf, 256)
                pid = ctypes.c_ulong(0)
                user32.GetWindowThreadProcessId(
                    hwnd, ctypes.byref(pid))
                return {
                    "native_handle": hwnd,
                    "window_key": canonical_window_key(hwnd),
                    "title": buf.value,
                    "class_name": class_buf.value,
                    "pid": int(pid.value),
                    "process_name": self._process_name_for_pid(
                        int(pid.value)),
                }
            except Exception:
                return {}
        xdotool = shutil.which("xdotool")
        if not xdotool:
            return {}
        try:
            def _run(*args: str) -> str:
                done = subprocess.run(
                    [xdotool, *args], capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=3,
                    check=False)
                return done.stdout.strip() if done.returncode == 0 else ""
            wid = _run("getactivewindow")
            if not wid.isdigit():
                # Xvfb senza WM: XGetInputFocus e' il foreground reale.
                wid = _run("getwindowfocus")
            if not wid.isdigit():
                return {}
            wid = str(x11_top_window(int(wid)))
            pid_text = _run("getwindowpid", wid)
            process_name = ""
            if pid_text.isdigit():
                try:
                    process_name = Path(
                        f"/proc/{pid_text}/comm").read_text(
                            encoding="utf-8", errors="replace").strip()
                except OSError:
                    process_name = ""
            if not process_name:
                process_name = x11_window_class(int(wid))
            return {
                "native_handle": int(wid),
                "window_key": canonical_window_key(int(wid)),
                "title": _run("getwindowname", wid),
                "pid": int(pid_text) if pid_text.isdigit() else 0,
                "process_name": process_name,
            }
        except Exception:
            return {}

    def _raise_locked_target(self, target: Any) -> dict[str, Any]:
        """Porta avanti SOLO il target esplicito bloccato e verifica.

        Chiamato solo come parte di type/key armata+bloccata, mai a
        lock/select/scan. Fallimento = abort zero caratteri.
        """
        locked = self._normalize_keyboard_target(target)
        if not locked.get("native_handle") or \
                self._keyboard_target_forbidden(locked):
            return {"raised": False, "reason": "target non valido/vietato"}
        foreground = self._foreground_probe_identity()
        if int(foreground.get("native_handle") or 0) == \
                int(locked["native_handle"]):
            return {"raised": False, "already_foreground": True}
        hwnd = int(locked["native_handle"])
        if platform.system() == "Windows":
            # v53: attivazione hwnd verificata contro foreground
            # lock (AllowSetForegroundWindow + AttachThreadInput
            # foreground/target + BringWindowToTop/SetActiveWindow).
            # Fallimento dichiarato: _require_keyboard_target aborta
            # a zero caratteri, mai digitazione su Brave/chat.
            activation = self._activate_window_hwnd(hwnd, timeout=1.8)
            if activation.get("verified"):
                return {"raised": True,
                        "root_handle": activation.get("root_handle"),
                        "activation": activation}
            return {"raised": False,
                    "reason": activation.get("abort_reason")
                    or "target_raise_failed",
                    "activation": activation}
        xdotool = shutil.which("xdotool")
        if xdotool:
            subprocess.run([xdotool, "windowactivate", "--sync",
                            str(hwnd)], capture_output=True, timeout=5,
                           check=False)
            now = self._foreground_probe_identity()
            if int(now.get("native_handle") or 0) == hwnd:
                return {"raised": True}
        return {"raised": False, "reason": "target_raise_failed"}

    def _require_keyboard_target(
            self, target: Any, *, phase: str = "before",
            typed_chars: int = 0) -> dict[str, Any]:
        """Verifica target bloccato contro foreground ORA; abort sicuro."""
        locked = self._normalize_keyboard_target(target)
        foreground = self._foreground_probe_identity()
        reason = ""
        if not locked.get("native_handle") or not locked.get(
                "process_name") or not locked.get("title"):
            reason = ("target tastiera mancante/incompleto: serve "
                      "target_identity hwnd+processo+titolo esplicita; "
                      "mai foreground generico, fisico armato non basta. "
                      "Usa semantic_set_value o seleziona il target")
        elif self._keyboard_target_forbidden(locked):
            reason = self._keyboard_target_forbidden(locked)
        elif not foreground.get("native_handle"):
            reason = "foreground non verificabile: tastiera bloccata"
        elif self._keyboard_target_forbidden(foreground):
            reason = ("foreground vietato: "
                      + self._keyboard_target_forbidden(foreground))
        elif int(foreground["native_handle"]) != int(
                locked["native_handle"]):
            reason = "foreground cambiato rispetto al target bloccato"
        elif normalize_process_name(foreground.get("process_name")) !=                 normalize_process_name(locked.get("process_name")):
            reason = "processo foreground diverso dal target bloccato"
        elif locked.get("pid") and foreground.get("pid") and \
                int(locked["pid"]) != int(foreground["pid"]):
            reason = "pid foreground diverso dal target bloccato"
        # Titolo dinamico (Notepad *, VS Code) non abortisce se
        # hwnd+processo(+pid) coincidono: titolo = display/audit.
        if reason:
            error = AgentError(
                f"Tastiera abortita ({phase}): {reason}. "
                f"Caratteri gia' nel target: {typed_chars}; "
                "zero caratteri dopo lo switch.", 409)
            error.kind = "target_foreground_changed"  # type: ignore[attr-defined]
            error.details = {
                "kind": "target_foreground_changed",
                "abort_reason": reason, "phase": phase,
                "target": locked, "foreground_before": foreground,
                "foreground_after": foreground,
                "typed_chars": typed_chars, "leak_chars": 0,
                "mouse_used": False, "keyboard_used": typed_chars > 0,
            }
            raise error
        return {"target": locked, "foreground_before": foreground,
                "foreground_after": foreground, "abort_reason": None}

    def _keyboard_focus_probe(self, target: Any) -> dict[str, Any]:
        """v75: foreground window != inner keyboard focus.

        Field error: locked prompt window was foreground but its
        inner focus/caret was elsewhere, so typed text vanished.
        Probe GetGUIThreadInfo for the target thread: verified only
        when hwndFocus belongs to the locked root window.
        """
        locked = self._normalize_keyboard_target(target)
        root = int(locked.get("native_handle") or 0)
        if platform.system() != "Windows":
            return {"verified": True, "method": "foreground-only",
                    "focus_handle": root or None, "root_handle": root,
                    "caret_handle": None}
        try:
            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            self._win32_prototypes(user32)

            class _GuiCaretRect(ctypes.Structure):
                _fields_ = [("left", ctypes.c_long),
                            ("top", ctypes.c_long),
                            ("right", ctypes.c_long),
                            ("bottom", ctypes.c_long)]

            class _GuiThreadInfo(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_ulong),
                            ("flags", ctypes.c_ulong),
                            ("hwndActive", ctypes.c_void_p),
                            ("hwndFocus", ctypes.c_void_p),
                            ("hwndCapture", ctypes.c_void_p),
                            ("hwndMenuOwner", ctypes.c_void_p),
                            ("hwndMoveSize", ctypes.c_void_p),
                            ("hwndCaret", ctypes.c_void_p),
                            ("rcCaret", _GuiCaretRect)]

            pid = ctypes.c_ulong(0)
            thread = int(user32.GetWindowThreadProcessId(
                ctypes.c_void_p(root), ctypes.byref(pid)) or 0)
            info = _GuiThreadInfo()
            info.cbSize = ctypes.sizeof(info)
            user32.GetGUIThreadInfo.argtypes = [
                ctypes.c_ulong, ctypes.POINTER(_GuiThreadInfo)]
            user32.GetGUIThreadInfo.restype = ctypes.c_bool
            ok = bool(thread and user32.GetGUIThreadInfo(
                thread, ctypes.byref(info)))
            focus = int(info.hwndFocus or 0) if ok else 0
            caret = int(info.hwndCaret or 0) if ok else 0
            focus_root = int(user32.GetAncestor(
                ctypes.c_void_p(focus), 2) or focus) if focus else 0
            return {"verified": bool(focus and focus_root == root),
                    "method": "get-gui-thread-info",
                    "focus_handle": focus or None,
                    "focus_root_handle": focus_root or None,
                    "caret_handle": caret or None,
                    "root_handle": root, "thread": thread or None,
                    "probe_ok": ok}
        except Exception as exc:
            return {"verified": False, "method": "get-gui-thread-info",
                    "focus_handle": None, "root_handle": root,
                    "caret_handle": None,
                    "error": f"{type(exc).__name__}: {exc}"}

    def _ensure_keyboard_focus(self, target: Any,
                               attempts: int = 3) -> dict[str, Any]:
        """Raise + verify foreground AND inner focus, with retry.

        Retry = re-activate the exact locked window, then (Windows)
        AttachThreadInput + SetFocus to the known child/root and
        re-probe. Never generic foreground, never a mouse click.
        Caller aborts with zero chars when verified is False.
        """
        locked = self._normalize_keyboard_target(target)
        root = int(locked.get("native_handle") or 0)
        last: dict[str, Any] = {}
        raised: dict[str, Any] = {}
        for attempt in range(1, max(1, int(attempts)) + 1):
            raised = self._raise_locked_target(target)
            check = self._require_keyboard_target(
                target, phase=f"focus-attempt-{attempt}")
            last = self._keyboard_focus_probe(target)
            last = {**last, "attempts": attempt, "raised": raised,
                    "foreground_before": check["foreground_before"]}
            if last.get("verified"):
                return last
            if platform.system() == "Windows" and root:
                try:
                    user32 = ctypes.windll.user32  # type: ignore
                    kernel32 = ctypes.windll.kernel32  # type: ignore
                    self._win32_prototypes(user32)
                    pid = ctypes.c_ulong(0)
                    thread = int(user32.GetWindowThreadProcessId(
                        ctypes.c_void_p(root), ctypes.byref(pid)) or 0)
                    current = int(kernel32.GetCurrentThreadId())
                    attached = bool(thread and thread != current and
                                    user32.AttachThreadInput(
                                        current, thread, True))
                    try:
                        preferred = int(locked.get("child_handle") or 0)
                        if not preferred or not user32.IsWindow(
                                ctypes.c_void_p(preferred)):
                            preferred = root
                        user32.SetActiveWindow(ctypes.c_void_p(root))
                        user32.SetFocus(ctypes.c_void_p(preferred))
                    finally:
                        if attached:
                            user32.AttachThreadInput(
                                current, thread, False)
                except Exception as exc:
                    last["focus_retry_error"] = (
                        f"{type(exc).__name__}: {exc}")
            time.sleep(0.08)
            last = {**self._keyboard_focus_probe(target),
                    "attempts": attempt, "raised": raised,
                    "foreground_before": check["foreground_before"]}
            if last.get("verified"):
                return last
        return last

    def _require_keyboard_focus(self, target: Any,
                                typed_chars: int = 0) -> dict[str, Any]:
        focus = self._ensure_keyboard_focus(target)
        if not focus.get("verified"):
            error = AgentError(
                "Keyboard focus lost: locked window is foreground "
                "but its inner focus/caret is not in the prompt; "
                f"typed_chars={typed_chars}, no more text sent. "
                "Snap/focus the window or click the prompt, then retry.",
                409)
            error.kind = "keyboard_focus_lost"  # type: ignore[attr-defined]
            error.details = {
                "kind": "keyboard_focus_lost", "focus": focus,
                "target": self._normalize_keyboard_target(target),
                "typed_chars": typed_chars, "leak_chars": 0,
                "hint": "snap/focus the exact window or direct-click "
                        "the prompt, then retry typing"}
            raise error
        return focus

    def type_text(self, text: str, target_identity: Any = None) -> dict[str, Any]:
        self._require_input()
        if len(text) > 20_000:
            raise AgentError("Testo troppo lungo (max 20000 caratteri)")
        # v75: foreground alone lost text when the prompt's inner
        # focus was gone; verify/retry inner focus before any char.
        focus = self._require_keyboard_focus(target_identity)
        raised = focus.get("raised") or {}
        check = self._require_keyboard_target(
            target_identity, phase="before-type")
        check["raised"] = raised
        released = self.release_all_input()
        # Release puo' cambiare focus: riverifica immediatamente prima.
        focus = self._require_keyboard_focus(target_identity)
        check = self._require_keyboard_target(
            target_identity, phase="before-first-chunk")
        if platform.system() == "Windows":
            info = self._type_windows(text, target_identity)
            try:
                after = self._require_keyboard_target(
                    target_identity, phase="after-type",
                    typed_chars=int(info.get("typed_chars") or 0))
                after_reason = None
            except AgentError as exc:
                after = {"foreground_after": self._foreground_probe_identity()}
                after_reason = str(getattr(exc, "details", {}).get(
                    "abort_reason") or exc)
            return {**info, "focus": focus, "focus_verified": True,
                    "released_before_type": released,
                    "target": check["target"],
                    "foreground_before": check["foreground_before"],
                    "foreground_after": after["foreground_after"],
                    "abort_reason": after_reason, "leak_chars": 0}
        xdotool = shutil.which("xdotool")
        if not xdotool:
            raise AgentError("xdotool non installato: input Linux non disponibile", 501)
        typed = 0
        chunks = [text[i:i + 16] for i in range(0, len(text), 16)] or [""]
        for chunk in chunks:
            self._require_keyboard_target(
                target_identity, phase="chunk", typed_chars=typed)
            if chunk:
                completed = subprocess.run(
                    [xdotool, "type", "--clearmodifiers", "--delay", "0",
                     "--", chunk],
                    capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=30, check=False)
                if completed.returncode != 0:
                    raise AgentError(
                        "Digitazione Linux non riuscita: "
                        + completed.stderr.strip(), 500)
                typed += len(chunk)
        try:
            after = self._require_keyboard_target(
                target_identity, phase="after-type", typed_chars=typed)
            after_reason = None
        except AgentError as exc:
            after = {"foreground_after": self._foreground_probe_identity()}
            after_reason = str(getattr(exc, "details", {}).get(
                "abort_reason") or exc)
        return {"typed_chars": typed, "chunks": len(chunks),
                "focus": focus, "focus_verified": True,
                "released_before_type": released,
                "target": check["target"],
                "foreground_before": check["foreground_before"],
                "foreground_after": after["foreground_after"],
                "abort_reason": after_reason, "leak_chars": 0}

    def _type_windows(self, text: str, target_identity: Any = None) -> dict[str, Any]:
        # Chunk con pacing: un unico SendInput enorme viene contato
        # come inserito ma app UWP/Electron perdono caratteri.
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        chunks: list[str] = []
        current = ""
        for char in normalized:
            if len(current) >= 16:
                chunks.append(current); current = ""
            current += char
        if current:
            chunks.append(current)
        sent_events = 0; typed_chars = 0
        user32.SendInput.argtypes = [
            ctypes.c_uint, ctypes.POINTER(_WinInput), ctypes.c_int]
        user32.SendInput.restype = ctypes.c_uint
        for index, chunk in enumerate(chunks):
            # Verifica DURANTE: prima di ogni chunk, abort zero leak.
            self._require_keyboard_target(
                target_identity, phase=f"chunk-{index + 1}",
                typed_chars=typed_chars)
            if target_identity is not None and index:
                # Focus can be stolen mid-block: retry, else abort
                # declaring exactly how many chars already landed.
                self._require_keyboard_focus(
                    target_identity, typed_chars=typed_chars)
            inputs: list[_WinInput] = []
            for char in chunk:
                if char == "\n":
                    inputs.append(_win_key_input(0x0D, 0, 0))
                    inputs.append(_win_key_input(0x0D, 0, KEYEVENTF_KEYUP))
                    continue
                if char == "\t":
                    inputs.append(_win_key_input(0x09, 0, 0))
                    inputs.append(_win_key_input(0x09, 0, KEYEVENTF_KEYUP))
                    continue
                code = ord(char)
                units = ([int.from_bytes(char.encode("utf-16le")[i:i+2], "little")
                          for i in range(0, 4, 2)] if code > 0xFFFF else [code])
                for unit in units:
                    inputs.append(_win_key_input(0, unit, KEYEVENTF_UNICODE))
                    inputs.append(_win_key_input(
                        0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
            array = (_WinInput * len(inputs))(*inputs)
            ctypes.set_last_error(0)
            sent = user32.SendInput(len(inputs), array,
                                    ctypes.sizeof(_WinInput))
            sent_events += int(sent)
            if sent != len(inputs):
                error = ctypes.get_last_error()
                raise AgentError(
                    f"SendInput digitazione parziale: {typed_chars} "
                    f"caratteri gia' digitati, chunk {index+1}/"
                    f"{len(chunks)} inviati {sent}/{len(inputs)}, "
                    f"errore Windows {error}", 500)
            typed_chars += len(chunk)
            if index + 1 < len(chunks):
                time.sleep(0.008)
        return {"typed_chars": typed_chars, "chunks": len(chunks),
                "events_inserted": sent_events}

    def press_key(self, key: str, target_identity: Any = None,
                  _internal: bool = False) -> dict[str, Any]:
        self._require_input()
        normalized = key.strip().lower().replace("alt-tab", "alt+tab")
        if not normalized or len(normalized) > 40:
            raise AgentError("Tasto non valido")
        alt_tab_key = normalized in {
            "alt+tab", "shift+alt+tab", "lalt+tab", "ralt+tab"}
        check = None
        focus = None
        if not _internal and not alt_tab_key:
            focus = self._require_keyboard_focus(target_identity)
            raised = focus.get("raised") or {}
            check = self._require_keyboard_target(
                target_identity, phase="before-key")
            check["raised"] = raised
        if platform.system() == "Windows":
            self._press_key_windows(
                normalized,
                target_identity=None if (_internal or alt_tab_key)
                else target_identity)
        else:
            xdotool = shutil.which("xdotool")
            if not xdotool:
                raise AgentError("xdotool non installato: input Linux non disponibile", 501)
            linux_key = {
                "esc": "Escape",
                "escape": "Escape",
                "enter": "Return",
                "return": "Return",
                "backspace": "BackSpace",
                "delete": "Delete",
                "tab": "Tab",
                "space": "space",
                "left": "Left",
                "right": "Right",
                "up": "Up",
                "down": "Down",
                "home": "Home",
                "end": "End",
                "pageup": "Prior",
                "pagedown": "Next",
            }.get(normalized, normalized)
            # Translate ctrl+c style input to xdotool syntax.
            linux_key = linux_key.replace("ctrl+", "ctrl+").replace("alt+", "alt+")
            completed = subprocess.run(
                [xdotool, "key", "--clearmodifiers", linux_key],
                capture_output=True,
                text=True, encoding="utf-8", errors="replace",
                timeout=10,
                check=False,
            )
            if completed.returncode != 0:
                raise AgentError("Tasto Linux non riuscito: " + completed.stderr.strip(), 500)
        if check is not None:
            try:
                after = self._require_keyboard_target(
                    target_identity, phase="after-key")
                reason = None
            except AgentError as exc:
                after = {"foreground_after": self._foreground_probe_identity()}
                reason = str(getattr(exc, "details", {}).get(
                    "abort_reason") or exc)
            return {"target": check["target"], "focus": focus,
                    "focus_verified": bool(focus and focus.get("verified")),
                    "foreground_before": check["foreground_before"],
                    "foreground_after": after["foreground_after"],
                    "abort_reason": reason, "leak_chars": 0}
        return {"target": None, "abort_reason": None, "leak_chars": 0}

    def _press_key_windows(self, key: str,
                           target_identity: Any = None) -> None:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        modifiers: list[int] = []
        parts = key.split("+")
        main = parts[-1]
        for part in parts[:-1]:
            # Stessi alias del percorso stream: lalt/ralt/lctrl...
            # non devono fallire solo in action:"key".
            if part in {"ctrl", "control", "lctrl", "lcontrol"}:
                modifiers.append(0xA2)
            elif part in {"rctrl", "rcontrol"}:
                modifiers.append(0xA3)
            elif part in {"alt", "lalt"}:
                modifiers.append(0xA4)
            elif part == "ralt":
                modifiers.append(0xA5)
            elif part in {"shift", "lshift"}:
                modifiers.append(0xA0)
            elif part == "rshift":
                modifiers.append(0xA1)
            elif part in {"win", "windows", "meta", "lwin"}:
                modifiers.append(0x5B)
            elif part == "rwin":
                modifiers.append(0x5C)
            else:
                raise AgentError(f"Modificatore non supportato: {part}")
        key_map = {
            "esc": 0x1B,
            "escape": 0x1B,
            "enter": 0x0D,
            "return": 0x0D,
            "backspace": 0x08,
            "delete": 0x2E,
            "tab": 0x09,
            "space": 0x20,
            "left": 0x25,
            "right": 0x27,
            "up": 0x26,
            "down": 0x28,
            "home": 0x24,
            "end": 0x23,
            "pageup": 0x21,
            "pagedown": 0x22,
        }
        # Stessa normalizzazione del percorso stream: ArrowDown, KeyD,
        # Insert, F13-F24 non devono fallire solo in action:"key".
        vk = self._windows_vk(self._normalize_key(main))
        # Fasi separate con dwell: Alt+Tab atomico in un unico
        # SendInput non commutava (switcher mai stabilizzato v34).
        # Alt+Tab anche con Shift (inverso) e Alt destro: scan code
        # reali MapVirtualKeyW (Alt 0x38, Tab 0x0F) con
        # KEYEVENTF_SCANCODE; generico invariato. RAlt è extended.
        alt_tab = (main == "tab"
                   and any(m in (0xA4, 0xA5) for m in modifiers)
                   and all(m in (0xA0, 0xA1, 0xA4, 0xA5)
                           for m in modifiers))
        def key_event(code: int, up: bool):
            # v75 Alt+Z inserted a bare "z": generic VK modifiers in
            # separate batches could be missed by the app, which
            # then translated the letter as text. Modifier combos
            # use real scan codes (same as Alt+Tab/stream).
            if modifiers:
                try:
                    scan = int(user32.MapVirtualKeyW(code, 0) or 0)
                except Exception:
                    scan = 0
                if scan:
                    flags = 0x0008 | (0x0002 if up else 0)
                    if code in (0xA3, 0xA5, 0x5B, 0x5C):
                        flags |= 0x0001  # KEYEVENTF_EXTENDEDKEY
                    return ("key", 0, scan, flags)
            return ("key", code, 0, 0x0002 if up else 0)
        modifiers_down = False
        try:
            if target_identity is not None:
                self._require_keyboard_target(
                    target_identity, phase="before-key-events")
            if modifiers and alt_tab:
                self._send_input_windows(
                    [key_event(m, False) for m in modifiers],
                    action=f"key-{key}-modifiers-down")
                modifiers_down = True
                time.sleep(0.12)
            if target_identity is not None:
                self._require_keyboard_target(
                    target_identity, phase="before-main-key")
            if modifiers and not alt_tab:
                # v75: ONE atomic SendInput batch mods-down +
                # main-down/up + mods-up. No separate batches, so
                # the main key can never be seen without its
                # modifier (Alt+Z must not insert "z").
                self._send_input_windows(
                    [key_event(m, False) for m in modifiers]
                    + [key_event(vk, False), key_event(vk, True)]
                    + [key_event(m, True)
                       for m in reversed(modifiers)],
                    action=f"key-{key}-atomic-combo")
            elif alt_tab:
                # Tab con dwell reale in fasi separate: down+up nello
                # stesso batch non registrava sullo switcher Win11.
                self._send_input_windows(
                    [key_event(vk, False)], action=f"key-{key}-down")
                time.sleep(0.08)
                self._send_input_windows(
                    [key_event(vk, True)], action=f"key-{key}-up")
            else:
                self._send_input_windows(
                    [key_event(vk, False), key_event(vk, True)],
                    action=f"key-{key}")
        finally:
            # Un fallimento del tasto principale non deve lasciare
            # Alt/Ctrl fisicamente premuti per ogni input seguente.
            if modifiers_down:
                time.sleep(0.25 if alt_tab else 0.05)
            if modifiers and alt_tab:
                self._send_input_windows(
                    [key_event(m, True) for m in reversed(modifiers)],
                    action=f"key-{key}-modifiers-up")

    # ------------------------------------------------------------------
    # Direct monitor input: mouse stream, wheel and key down/up
    # ------------------------------------------------------------------
    def _mouse_flags(self, button: str, down: bool) -> int:
        flags = {
            "left": (0x0002, 0x0004),
            "right": (0x0008, 0x0010),
            "middle": (0x0020, 0x0040),
        }
        if button not in flags:
            raise AgentError("Pulsante mouse non valido")
        return flags[button][0 if down else 1]

    def _xdotool(self, args: list[str]) -> None:
        xdotool = shutil.which("xdotool")
        if not xdotool:
            raise AgentError("xdotool non installato: input Linux non disponibile", 501)
        completed = subprocess.run(
            [xdotool, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False
        )
        if completed.returncode != 0:
            raise AgentError("Input Linux non riuscito: " + completed.stderr.strip(), 500)

    def _note_input(self, down: bool = False) -> None:
        now = time.monotonic()
        with self.state_lock:
            self.last_input_at = now
            self._last_client_activity_at = now
            if down and not (self.pressed_buttons or self.pressed_keys):
                self._input_down_at = now

    def mouse_move(self, x: int, y: int,
                   monitor: str | None = None) -> dict[str, Any]:
        self._require_input()
        self._note_input()
        origin = self._cursor_origin_acquire()
        ax, ay = self._absolute_point(x, y, monitor)
        if platform.system() == "Windows":
            self._send_input_windows(
                [("mouse", 0x0001, 0, (ax, ay))],
                action="mouse_move", point=(ax, ay))
        else:
            self._xdotool(["mousemove", str(ax), str(ay)])
        return {"mouse_used": True, "mouse_restored": False,
                "user_cursor_before": list(origin) if origin else None,
                "cursor_restore_pending": origin is not None,
                "input_mode": "physical-sendinput",
                "physical_armed": True, "absolute_x": ax,
                "absolute_y": ay,
                "note": "mouse_move armato: origine salvata, restore a clic/up/disarmo"}

    def mouse_button(
        self,
        button: str,
        down: bool,
        x: int,
        y: int,
        monitor: str | None = None,
    ) -> dict[str, Any]:
        with self._input_event_lock:
            return self._mouse_button_locked(button, down, x, y, monitor)

    def _mouse_button_locked(
        self,
        button: str,
        down: bool,
        x: int,
        y: int,
        monitor: str | None = None,
    ) -> dict[str, Any]:
        self._require_input()
        self._note_input(down=down)
        if button not in {"left", "right", "middle"}:
            raise AgentError("Pulsante mouse non valido")
        ax, ay = self._absolute_point(x, y, monitor)
        if down:
            self._cursor_origin_acquire()
        if platform.system() == "Windows":
            if down:
                self._send_input_windows(
                    [("mouse", 0x0001, 0, (ax, ay))],
                    action=f"mouse_down-{button}-move", point=(ax, ay))
                # v67: dwell lungo solo bordo taskbar; altrove 30 ms,
                # altrimenti drag/doppio spezzato superava soglie.
                view = self._view_bounds(monitor)
                time.sleep(0.18 if y >= view["height"] - 90 else 0.03)
            self._send_input_windows(
                [("mouse", 0x0001, 0, (ax, ay)),
                 ("mouse", self._mouse_flags(button, down), 0, (ax, ay))],
                action=f"mouse_{'down' if down else 'up'}-{button}",
                point=(ax, ay))
        else:
            number = {"left": "1", "middle": "2", "right": "3"}[button]
            self._xdotool(
                [
                    "mousemove",
                    str(ax),
                    str(ay),
                    "mousedown" if down else "mouseup",
                    number,
                ]
            )
        with self.state_lock:
            if down:
                if not (self.pressed_buttons or self.pressed_keys):
                    self._input_down_at = time.monotonic()
                self.pressed_buttons.add(button)
            else:
                self.pressed_buttons.discard(button)
            self.last_input_at = time.monotonic()
            if not (self.pressed_buttons or self.pressed_keys):
                self._input_down_at = 0.0
            remaining = bool(self.pressed_buttons)
        before = getattr(self, "_cursor_restore_point", None)
        restore = (self._restore_user_cursor(before)
                   if not down and not remaining else
                   {"mouse_restored": False,
                    "user_cursor_before": list(before) if before else None,
                    "user_cursor_after": None})
        return {"mouse_used": True, **restore,
                "input_mode": "physical-sendinput",
                "physical_armed": True, "button": button, "down": down}

    def scroll(
        self,
        delta_x: int,
        delta_y: int,
        x: int,
        y: int,
        monitor: str | None = None,
    ) -> dict[str, Any]:
        self._require_input()
        ax, ay = self._absolute_point(x, y, monitor)
        delta_x = max(-2400, min(2400, int(delta_x)))
        delta_y = max(-2400, min(2400, int(delta_y)))
        with self._preserve_user_cursor("scroll") as info:
            self._scroll_locked(delta_x, delta_y, ax, ay)
        return {**info, "absolute_x": ax, "absolute_y": ay}

    def _scroll_locked(self, delta_x: int, delta_y: int,
                       ax: int, ay: int) -> None:
        if platform.system() == "Windows":
            events = [("mouse", 0x0001, 0, (ax, ay))]
            if delta_y:
                events.append(("mouse", 0x0800, -delta_y, (ax, ay)))
            if delta_x:
                events.append(("mouse", 0x01000, delta_x, (ax, ay)))
            self._send_input_windows(events, action="scroll", point=(ax, ay))
        else:
            self._xdotool(["mousemove", str(ax), str(ay)])
            steps_y = min(20, abs(delta_y) // 120)
            if steps_y:
                self._xdotool(
                    ["click", "--repeat", str(steps_y), "--delay", "10",
                     "5" if delta_y > 0 else "4"]
                )
            steps_x = min(20, abs(delta_x) // 120)
            if steps_x:
                self._xdotool(
                    ["click", "--repeat", str(steps_x), "--delay", "10",
                     "7" if delta_x > 0 else "6"]
                )

    def _normalize_key(self, key: str, code: str = "") -> str:
        raw = (code or key or "").strip()
        aliases = {
            "ControlLeft": "lctrl", "ControlRight": "rctrl",
            "AltLeft": "lalt", "AltRight": "ralt",
            "ShiftLeft": "lshift", "ShiftRight": "rshift",
            "MetaLeft": "win", "MetaRight": "rwin",
            "CapsLock": "capslock", "NumLock": "numlock",
            "ScrollLock": "scrolllock", "Pause": "pause",
            "ContextMenu": "contextmenu",
            "NumpadMultiply": "*", "NumpadDivide": "/",
            "NumpadAdd": "+", "NumpadSubtract": "-",
            "NumpadDecimal": ".",
            "Escape": "esc", "Enter": "enter", "NumpadEnter": "enter",
            "Tab": "tab", "Backspace": "backspace", "Delete": "delete",
            "Insert": "insert", "Home": "home", "End": "end",
            "PageUp": "pageup", "PageDown": "pagedown",
            "ArrowLeft": "left", "ArrowRight": "right",
            "ArrowUp": "up", "ArrowDown": "down",
            "Space": "space", " ": "space",
            "Control": "ctrl", "Alt": "alt", "Shift": "shift",
            "Meta": "win",
        }
        if raw in aliases:
            return aliases[raw]
        if raw.startswith("Key") and len(raw) == 4:
            return raw[-1].lower()
        if raw.startswith("Digit") and len(raw) == 6:
            return raw[-1]
        if raw.startswith("Numpad") and len(raw) == 7 and raw[-1].isdigit():
            return raw[-1]
        lowered = raw.lower()
        if lowered in {
            "esc", "escape", "enter", "return", "tab", "backspace",
            "delete", "insert", "home", "end", "pageup", "pagedown",
            "left", "right", "up", "down", "space", "ctrl", "control",
            "arrowleft", "arrowright", "arrowup", "arrowdown",
            "alt", "shift", "win", "windows", "meta", "lalt", "ralt",
            "lctrl", "rctrl", "lshift", "rshift", "rwin",
            "capslock", "numlock", "scrolllock", "pause", "contextmenu",
        }:
            return {"escape": "esc", "return": "enter", "control": "ctrl",
                    "windows": "win", "meta": "win", "arrowleft": "left",
                    "arrowright": "right", "arrowup": "up",
                    "arrowdown": "down"}.get(lowered, lowered)
        if len(lowered) == 1:
            return lowered
        if lowered.startswith("f") and lowered[1:].isdigit() and 1 <= int(lowered[1:]) <= 24:
            return lowered
        punctuation = {
            "Minus": "-", "Equal": "=", "BracketLeft": "[", "BracketRight": "]",
            "Backslash": "\\", "Semicolon": ";", "Quote": "'",
            "Comma": ",", "Period": ".", "Slash": "/", "Backquote": "`",
        }
        if raw in punctuation:
            return punctuation[raw]
        raise AgentError(f"Tasto non supportato: {raw or key}")

    def _windows_vk(self, normalized: str) -> int:
        key_map = {
            "esc": 0x1B, "enter": 0x0D, "tab": 0x09, "backspace": 0x08,
            "delete": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
            "pageup": 0x21, "pagedown": 0x22, "left": 0x25, "up": 0x26,
            "right": 0x27, "down": 0x28, "space": 0x20,
            "ctrl": 0x11, "lctrl": 0xA2, "rctrl": 0xA3,
            "alt": 0xA4, "lalt": 0xA4, "ralt": 0xA5,
            "shift": 0xA0, "lshift": 0xA0, "rshift": 0xA1,
            "win": 0x5B, "rwin": 0x5C,
            "capslock": 0x14, "numlock": 0x90, "scrolllock": 0x91,
            "pause": 0x13, "contextmenu": 0x5D,
            "*": 0x6A, "+": 0x6B,
            "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, "\\": 0xDC,
            ";": 0xBA, "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF,
            "`": 0xC0,
        }
        if normalized in key_map:
            return key_map[normalized]
        if len(normalized) == 1 and normalized.isalnum():
            return ord(normalized.upper())
        if normalized.startswith("f") and normalized[1:].isdigit():
            return 0x70 + int(normalized[1:]) - 1
        raise AgentError(f"Tasto non supportato: {normalized}")

    def _windows_key_event(self, normalized: str, vk: int,
                           down: bool) -> tuple:
        """Evento tasto stream; Alt/Tab in scan code reali.

        Alt tenuto + Tab via stream (key_down/key_up separati) è lo
        stesso switcher di action:"key" alt+tab: con soli VK non
        commutava. Down e release usano lo stesso evento.
        """
        if normalized in {"alt", "lalt", "ralt", "tab"}:
            scan = 0
            try:
                scan = int(ctypes.windll.user32.MapVirtualKeyW(vk, 0) or 0)
            except Exception:
                scan = 0
            if not scan:
                scan = 0x0F if normalized == "tab" else 0x38
            flags = 0x0008 | (0 if down else 0x0002)
            if normalized == "ralt":
                flags |= 0x0001  # KEYEVENTF_EXTENDEDKEY
            return ("key", 0, scan, flags)
        return ("key", vk, 0, 0 if down else 0x0002)

    def key_button(self, key: str, code: str, down: bool,
                   target_identity: Any = None,
                   _internal: bool = False) -> str:
        with self._input_event_lock:
            return self._key_button_locked(
                key, code, down, target_identity, _internal)

    def _key_button_locked(self, key: str, code: str, down: bool,
                           target_identity: Any = None,
                           _internal: bool = False) -> str:
        self._require_input()
        if down and not _internal:
            # key_up/release sempre permessi (sicurezza); key_down no.
            self._raise_locked_target(target_identity)
            self._require_keyboard_target(
                target_identity, phase="before-key-down")
        self._note_input(down=down)
        normalized = self._normalize_key(key, code)
        if platform.system() == "Windows":
            vk = self._windows_vk(normalized)
            self._send_input_windows(
                [self._windows_key_event(normalized, vk, down)],
                action=f"key_{'down' if down else 'up'}-{normalized}")
        else:
            linux_key = {
                "esc": "Escape", "enter": "Return", "tab": "Tab",
                "backspace": "BackSpace", "delete": "Delete",
                "insert": "Insert", "home": "Home", "end": "End",
                "pageup": "Prior", "pagedown": "Next", "left": "Left",
                "right": "Right", "up": "Up", "down": "Down",
                "space": "space", "ctrl": "ctrl", "alt": "alt",
                "shift": "shift", "win": "super",
            }.get(normalized, normalized)
            self._xdotool(["keydown" if down else "keyup", linux_key])
        with self.state_lock:
            if down:
                if not (self.pressed_buttons or self.pressed_keys):
                    self._input_down_at = time.monotonic()
                self.pressed_keys.add(normalized)
            else:
                self.pressed_keys.discard(normalized)
            self.last_input_at = time.monotonic()
            if not (self.pressed_buttons or self.pressed_keys):
                self._input_down_at = 0.0
        return normalized

    def release_all_input(self) -> dict[str, Any]:
        """Rilascia input tenuto; rimuove dai set SOLO i successi.

        Un rilascio fallito (es. xdotool assente) resta in
        ``pressed_*`` e viene dichiarato in ``failed_*``: mai dichiarare
        rilasciato ciò che è ancora tenuto.
        """
        with self._input_event_lock:
            with self.state_lock:
                buttons = sorted(self.pressed_buttons)
                keys = sorted(self.pressed_keys)
            released_buttons: list[str] = []
            failed_buttons: list[dict[str, str]] = []
            for button in buttons:
                try:
                    if platform.system() == "Windows":
                        self._send_input_windows(
                            [("mouse", self._mouse_flags(button, False),
                              0, None)], action=f"release-{button}")
                    else:
                        number = {"left": "1", "middle": "2",
                                  "right": "3"}[button]
                        self._xdotool(["mouseup", number])
                except Exception as exc:
                    failed_buttons.append(
                        {"button": button, "error": str(exc)})
                    continue
                released_buttons.append(button)
                with self.state_lock:
                    self.pressed_buttons.discard(button)
            released_keys: list[str] = []
            failed_keys: list[dict[str, str]] = []
            for normalized in keys:
                try:
                    if platform.system() == "Windows":
                        self._send_input_windows(
                            [self._windows_key_event(
                                normalized,
                                self._windows_vk(normalized), False)],
                            action=f"release-key-{normalized}")
                    else:
                        linux_key = {
                            "esc": "Escape", "enter": "Return",
                            "ctrl": "ctrl", "alt": "alt",
                            "shift": "shift", "win": "super",
                        }.get(normalized, normalized)
                        self._xdotool(["keyup", linux_key])
                except Exception as exc:
                    failed_keys.append(
                        {"key": normalized, "error": str(exc)})
                    continue
                released_keys.append(normalized)
                with self.state_lock:
                    self.pressed_keys.discard(normalized)
            with self.state_lock:
                still_buttons = sorted(self.pressed_buttons)
                still_keys = sorted(self.pressed_keys)
                if not (still_buttons or still_keys):
                    self._input_down_at = 0.0
            complete = not failed_buttons and not failed_keys
            before = getattr(self, "_cursor_restore_point", None)
            restore = (self._restore_user_cursor(before)
                       if complete and not still_buttons else
                       {"mouse_restored": False})
            return {"mouse_used": bool(buttons) or bool(
                        restore.get("mouse_used")), **restore,
                    "released_buttons": released_buttons,
                    "released_keys": released_keys,
                    "failed_buttons": failed_buttons,
                    "failed_keys": failed_keys,
                    "still_pressed_buttons": still_buttons,
                    "still_pressed_keys": still_keys,
                    "complete": complete}

    def _release_stale_input(self) -> None:
        """Stale solo oltre 30 s di input fermo E client inattivo.

        Un drag tenuto fermo (o heartbeat/attività pagina recenti) non
        viene mai rilasciato sotto le mani dell'utente.
        """
        now = time.monotonic()
        with self.state_lock:
            held = bool(self.pressed_buttons or self.pressed_keys)
            last_input = self.last_input_at or self._input_down_at
            stale = bool(
                held and last_input
                and now - last_input > STALE_INPUT_SECONDS
                and now - self._last_client_activity_at
                > STALE_INPUT_SECONDS)
        if stale:
            result = self.release_all_input()
            self.audit("stale_input_released",
                       {"complete": result["complete"]})

    # ------------------------------------------------------------------

