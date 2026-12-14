#!/usr/bin/env python3
"""
MUSE//CONTROL Agent

A loopback-only control page for operating the computer on which this
process runs. The intended transport is the user's own browser (for
example Brave with the Muse extension): the browser opens
http://127.0.0.1:47831/, sees the desktop screenshot served by this
agent, and sends structured actions back to the same local origin.

Security defaults:
- binds only to a loopback address;
- requires a random session token;
- validates Host and Origin;
- mouse/keyboard input is disabled unless --enable-input is passed;
- script execution is disabled unless --enable-scripts is passed;
- file actions are confined to --root directories;
- every action is written to an audit log;
- frames are streamed as in-memory JPEGs, never written to disk;
- only delete commands are rate-limited: one every ten seconds, and ten
  delete attempts within one second lock the agent until restart.
"""

from __future__ import annotations

import argparse
import copy
from collections import OrderedDict, deque
import base64
import ctypes
import getpass
import hashlib
import heapq
import io
import json
import math
import os
import platform
import re
import secrets
import shutil
import stat as stat_module
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
import urllib.parse
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

CaptureService = Region = CaptureError = list_monitors = None  # type: ignore

from muse_agent_common import *  # noqa: F401,F403
from muse_agent_common import (  # noqa: F401
    _AUDIT_SENSITIVE_KEYS, _PS_SCRIPT_CACHE, _PYTHON_TEST_RUNNER,
    _WinHardwareInput, _WinInput, _WinInputUnion, _WinKeyboardInput,
    _WinMouseInput, _clean_powershell_error, _powershell_file_command,
    _powershell_script_file, _win_key_input, _win_mouse_input,
)
from muse_agent_apps import AppsMixin
from muse_agent_files import FilesMixin
from muse_agent_input import InputMixin
from muse_agent_semantic import SemanticMixin
from muse_agent_project import ProjectMixin
from muse_agent_shell import ShellMixin
from muse_agent_ui_tree import UiTreeMixin
from muse_agent_audit import AuditMixin
from muse_agent_direct import DirectMixin
from muse_agent_command import CommandMixin
from muse_agent_snapshot import SnapshotMixin, MOSAIC_ALIASES
from muse_agent_recovery import (  # noqa: F401
    LOGIN_HTML, SESSION_COOKIE_MAX_AGE, SESSION_COOKIE_NAME,
    _RECOVERY_REASONS, _probe_existing_agent, _reopen_existing_agent,
    auth_state, canonical_url, clear_cookie_header, open_local_page,
    page_recovery_reason, recovery_details, recovery_html,
    session_cookie_header, submitted_token_candidate, token_matches)
from muse_contract import (CONTRACT_VERSION, ContractError, normalize_payload,
                           contract_summary, validate_payload,
                           validate_result)


class LocalAgent(ShellMixin, InputMixin, FilesMixin, SemanticMixin,
                 AppsMixin, UiTreeMixin, ProjectMixin, AuditMixin,
                 DirectMixin, CommandMixin, SnapshotMixin):
    def __init__(self, config: Config):
        self.config = config
        # v46: una sola semantica runtime. Roots normalizzate PRIMA di
        # mkdir/token/audit/workspace; runtime relativo = base root
        # dichiarata, mai cwd del server (split-brain v45).
        if not self.config.roots:
            self.config.roots = whole_pc_roots()
        self.config.roots = [root.expanduser().resolve()
                             for root in self.config.roots]
        runtime = Path(self.config.runtime_dir).expanduser()
        if not runtime.is_absolute():
            runtime = self.config.roots[0] / runtime
        self.config.runtime_dir = runtime.resolve()
        self.config.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.action_lock = threading.Lock()
        # Lock separati: shell (dismiss/switch/context) e input tenuto
        # non restano dietro comandi lunghi; cancel/release fuori lock.
        self.shell_lock = threading.RLock()
        self._input_event_lock = threading.RLock()
        self._app_catalog_lock = threading.Lock()
        self._app_catalog_build_lock = threading.Lock()
        self.state_lock = threading.RLock()
        self.frame_version = 0
        self.delete_attempts: deque[float] = deque()
        self.last_delete_at = 0.0
        self.agent_locked = False
        self._frame_worker: subprocess.Popen[str] | None = None
        self._frame_worker_disabled_until = 0.0
        self._ui_tree_cache: dict[str, Any] | None = None
        self._ui_tree_cached_at = 0.0
        self._ui_generation = 0
        self._last_external_window: dict[str, Any] | None = None
        self._desktop_cache: list[dict[str, Any]] | None = None
        self._desktop_cached_at = 0.0
        self._current_process: subprocess.Popen[str] | None = None
        self._jobs: dict[str, dict[str, Any]] = {}
        self._job_counter = 0
        self._jobs_lock = threading.Lock()
        self._job_boot_id = uuid.uuid4().hex[:8]
        self._app_catalog_cache: dict[str, Any] | None = None
        self._app_catalog_cached_at = 0.0
        self._capture_region = None
        self._capture_region_monitor: str | None = None
        self._capture_region_client_id: str | None = None; self._transient_lens = False; self._lens_return_state = None
        self._cancelled_processes: set[int] = set()
        self._sequence_cancel_event: threading.Event | None = None
        self._run_script_timeout = 180.0
        self._project_command_timeout = 300.0
        # --monitor validato anche da Config diretto, non solo CLI.
        self.config.monitor = self._normalize_monitor_value(config.monitor)
        self.initial_monitor = str(self.config.monitor)
        self._monitors_cache: list[dict[str, Any]] = []
        self._monitors_cached_at = 0.0
        self._last_frame_present_at = 0.0
        self._full_screens: dict[str, dict[str, Any]] = {}
        self._frame_metrics = FrameMetrics() if FrameMetrics else None
        self._export_previews: dict[str, dict[str, Any]] = {}
        self._ui_scanned_at = 0.0
        self._ui_scan_lock = threading.Lock()
        self._ui_refreshing = False
        self._ui_snapshot_generation = 0
        self._windows_cap = 80
        self._windows_total_seen: int | None = None
        self._capture_caps_cache: dict[str, Any] | None = None
        self._clipboard_fallback = ""
        self.capture_service = CaptureService() if CaptureService else None
        self.uia_client = UIAClient() if UIAClient else None
        self.workspace_service = Workspace(
            self.config.roots or whole_pc_roots(),
            enable_write=self.config.enable_write,
            enable_jobs=self.config.enable_scripts,
        ) if Workspace else None
        self.audio_meter = AudioMeter() if AudioMeter else None
        self.pressed_buttons: set[str] = set()
        self.pressed_keys: set[str] = set()
        self._physical_expires_at = None; self._physical_client_id = ""
        self._physical_armed, self._physical_consent = self._startup_physical_state()
        self._cursor_restore_point = None; self._cursor_preserve_depth = 0
        self._seen_input_command_ids: dict[str, float] = {}
        self._last_uia_audit_hash = ""
        self._last_uia_audit_at = 0.0
        self.last_input_at = 0.0
        self._last_input_diag: dict[str, Any] = {}
        self._dpi_awareness = "unset"
        self._input_down_at = 0.0
        self._last_client_activity_at = time.monotonic()
        self._client_activity: dict[str, float] = {}
        self._tab_activity: dict[str, float] = {}
        self.last_screen: dict[str, Any] = {
            "width": 0,
            "height": 0,
            "left": 0,
            "top": 0,
            "captured_at": None,
            "monitor": self.config.monitor,
        }
        self.last_screens: dict[str, dict[str, Any]] = {}
        # Monitor iniziale numerico non rilevato = errore subito, se il
        # rilevamento è disponibile (headless senza monitor: dichiarato
        # più tardi da list_monitors/capture, non inventato qui).
        self._validate_detected_monitor(self.config.monitor)
        if not self.config.token:
            self.config.token = self._load_or_create_token()
        elif not self._valid_token(str(self.config.token)):
            raise AgentError(
                "Token configurato non valido: servono 32-256 "
                "caratteri [A-Za-z0-9_-]", 500)

    @staticmethod
    def _valid_token(value: str) -> bool:
        # Formato cookie/header-safe e lunghezza minima: un token env
        # corto ("x") o con ';'/spazi rendeva login indovinabile o
        # cookie/header iniettabili e rotti.
        return bool(re.fullmatch(r"[A-Za-z0-9_-]{32,256}", value or ""))

    def _load_or_create_token(self) -> str:
        env_token = os.environ.get("MUSE_CONTROL_AGENT_TOKEN", "").strip()
        if env_token:
            if not self._valid_token(env_token):
                raise AgentError(
                    "Token da variabile d'ambiente non valido: servono "
                    "32-256 caratteri [A-Za-z0-9_-]", 500)
            return env_token
        token_path = self.config.runtime_dir / "token.txt"
        if token_path.is_file() and not token_path.is_symlink():
            try:
                existing = token_path.read_text(
                    encoding="utf-8").strip()
            except OSError:
                existing = ""
            if self._valid_token(existing):
                return existing
        generated = secrets.token_urlsafe(32)
        # Scrittura atomica con permessi già ristretti sul temp:
        # write_text+chmod dopo lasciava una finestra leggibile e
        # seguiva un eventuale symlink piantato su token.txt.
        fd, temp_name = tempfile.mkstemp(
            prefix=".token-", dir=str(self.config.runtime_dir))
        temporary = Path(temp_name)
        try:
            try:
                os.fchmod(fd, 0o600)
            except (OSError, AttributeError):
                pass
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(generated + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            temporary.replace(token_path)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        return generated

    def audit(self, event: str, details: dict[str, Any] | None = None) -> None:
        record = {
            "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "event": event,
            "details": sanitize_audit_value(details or {}),
        }
        try:
            with self.config.audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            pass

    # ------------------------------------------------------------------
    # Frame stream (in memory only, nothing written to disk)
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_monitor_value(monitor: Any) -> str:
        value = str(monitor if monitor is not None else "").strip().lower()
        if value in MOSAIC_ALIASES:  # v77-A: mosaic/mosaico = all
            return "all"
        if value in {"primary", "principale"}:
            return "primary"
        if value.isdigit() and 1 <= int(value) <= 16:
            return str(int(value))
        raise AgentError("Monitor non valido: usa il numero di un monitor rilevato, primary oppure all (alias mosaic)")

    def normalize_monitor(self, monitor: str | None) -> str:
        if monitor is None or str(monitor).strip() == "":
            return self._normalize_monitor_value(self.config.monitor)
        return self._normalize_monitor_value(monitor)

    def note_client_activity(self, client_id: str = "",
                             tab_id: str = "") -> None:
        now = time.monotonic()
        with self.state_lock:
            self._last_client_activity_at = now
            if client_id:
                self._client_activity[str(client_id)[:128]] = now
            if tab_id:
                self._tab_activity[str(tab_id)[:128]] = now
            # Prune dead tabs/clients: refresh replaces a tab id,
            # it must not inflate the shared-session count forever.
            self._client_activity = {
                k: v for k, v in self._client_activity.items()
                if now - v <= 30}
            self._tab_activity = {
                k: v for k, v in self._tab_activity.items()
                if now - v <= 30}

    def shared_session_state(self) -> dict[str, Any]:
        """v76: one session/screen across refresh and tabs."""
        now = time.monotonic()
        with self.state_lock:
            tabs = [k for k, v in self._tab_activity.items()
                    if now - v <= 30]
            clients = [k for k, v in self._client_activity.items()
                       if now - v <= 30]
        physical = self.physical_input_state()
        return {
            "shared_session": True,
            "multi_tab": True,
            "same_screen_all_tabs": True,
            "no_auto_reload": True,
            "reconnect_in_place": True,
            "refresh_recovers_state": True,
            "selected_monitor": self.config.monitor,
            "monitor": self.config.monitor,
            "mosaic_default": True,
            "mosaic_alias": "mosaic=all",
            "physical_armed": physical["physical_armed"],
            "physical_shared_session": True,
            "active_tabs": len(tabs),
            "active_clients": len(clients),
            "direct_target": self.direct_state().get("direct_target"),
        }

    def heartbeat(self, client_id: str = "") -> dict[str, Any]:
        """Heartbeat pagina: dichiara attività, non rilascia input tenuto."""
        self.note_client_activity(client_id)
        with self.state_lock:
            return {
                "heartbeat": True, "client_id": client_id or None,
                "pressed_buttons": sorted(self.pressed_buttons),
                "pressed_keys": sorted(self.pressed_keys),
                "input_held": bool(self.pressed_buttons
                                   or self.pressed_keys),
                "stale_input_seconds": STALE_INPUT_SECONDS,
                "monitor": self.config.monitor,
                "capture_region": self._capture_region_payload(),
                **self.shared_session_state(),
            }

    def _canonical_monitor_id(self, monitor: str) -> str:
        """primary e il suo numero sono lo stesso monitor legato."""
        selected = self.normalize_monitor(monitor)
        if selected == "primary":
            for item in self.available_monitors():
                if item.get("primary") and item.get("number"):
                    return str(item["number"])
        return selected

    def _validate_detected_monitor(self, monitor: str) -> str:
        selected = self.normalize_monitor(monitor)
        monitors = self.available_monitors()
        if monitors and selected not in {"all", "primary"}:
            numbers = {str(item["number"]) for item in monitors
                       if item.get("number")}
            if numbers and selected not in numbers:
                raise AgentError(
                    f"Monitor {selected} non rilevato. Monitor disponibili: "
                    + ", ".join(sorted(numbers, key=int)), 404)
        return selected

    def _capture_region_payload(self) -> dict[str, Any] | None:
        region = getattr(self, "_capture_region", None)
        if region is None:
            return None
        bound = getattr(self, "_capture_region_monitor", None)
        transient = bool(getattr(self, "_transient_lens", False))
        return_state = getattr(self, "_lens_return_state", None)
        return_payload = self._lens_return_payload(return_state) \
            if return_state is not None else None
        return {"x": region.x, "y": region.y,
                "width": region.width, "height": region.height,
                "monitor": bound, "bound_monitor": bound,
                "client_id": getattr(
                    self, "_capture_region_client_id", None),
                "selected_monitor": self.config.monitor,
                "transient_lens": transient,
                "return_to_previous_view": transient,
                "return_to_mosaic": bool(
                    transient and return_payload
                    and return_payload["monitor"] == "all"),
                "return_monitor": (return_payload or {}).get("monitor"),
                "return_view": (return_payload or {}).get("return_view"),
                "previous_monitor": (return_payload or {}).get("monitor"),
                "previous_view": (return_payload or {}).get("return_view"),
                "lens_return_state": return_payload,
                "lens_gesture": "Shift+click",
                "crop_enabled": True}

    def _region_for_monitor(self, monitor: str):
        """Regione crop solo per il monitor a cui è legata (o vista all)."""
        region = getattr(self, "_capture_region", None)
        if region is None:
            return None
        bound = getattr(self, "_capture_region_monitor", None)
        if not bound:
            return region
        selected = self.normalize_monitor(monitor)
        if selected == "all" or bound == "all" and selected == "all":
            return region
        if self._canonical_monitor_id(selected) == \
                self._canonical_monitor_id(bound):
            return region
        return None

    @staticmethod
    def monitor_label(monitor: str) -> str:
        return "Tutti gli schermi (mosaico)" if monitor == "all" else (
            "Monitor principale" if monitor == "primary" else f"Monitor {monitor}")

    def available_monitors(self, refresh: bool = False) -> list[dict[str, Any]]:
        now = time.monotonic()
        if not refresh and self._monitors_cached_at \
                and now - self._monitors_cached_at < 2.0:
            return [dict(item) for item in self._monitors_cache]
        monitors: list[dict[str, Any]] = []
        try:
            if list_monitors is not None:
                for item in list_monitors():
                    data = item.as_dict() if hasattr(item, "as_dict") else dict(item)
                    number = data.get("number")
                    monitors.append({
                        "number": number,
                        "value": str(number) if number else None,
                        "label": f"Monitor {number}" if number else "Monitor",
                        "device_name": data.get("device_name"),
                        "name": data.get("device_name"),
                        "primary": bool(data.get("primary")),
                        "left": int(data.get("left") or 0),
                        "top": int(data.get("top") or 0),
                        "width": int(data.get("width") or 0),
                        "height": int(data.get("height") or 0),
                        "resolution": f"{int(data.get('width') or 0)}×{int(data.get('height') or 0)}",
                        "position": [int(data.get("left") or 0), int(data.get("top") or 0)],
                    })
        except Exception:
            monitors = []
        if not monitors:
            # Fallback onesto dai frame già catturati (mai inventare monitor).
            seen = {}
            for info in [self.last_screen, *self.last_screens.values()]:
                for item in (info or {}).get("monitors") or []:
                    if isinstance(item, dict) and item.get("number"):
                        seen[int(item["number"])] = item
            for number, data in sorted(seen.items()):
                monitors.append({
                    "number": number, "value": str(number),
                    "label": f"Monitor {number}",
                    "device_name": data.get("device_name"),
                    "name": data.get("device_name"),
                    "primary": bool(data.get("primary")),
                    "left": int(data.get("left") or 0),
                    "top": int(data.get("top") or 0),
                    "width": int(data.get("width") or 0),
                    "height": int(data.get("height") or 0),
                    "resolution": f"{int(data.get('width') or 0)}×{int(data.get('height') or 0)}",
                    "position": [int(data.get("left") or 0), int(data.get("top") or 0)],
                })
        for item in monitors:  # v77-A bounds globali espliciti
            item["bounds"] = {
                "left": item["left"], "top": item["top"],
                "width": item["width"], "height": item["height"],
                "right": item["left"] + item["width"],
                "bottom": item["top"] + item["height"]}
        monitors.sort(key=lambda item: (item["number"] is None, item["number"] or 0))
        self._monitors_cache = monitors
        self._monitors_cached_at = now
        return [dict(item) for item in monitors]

    def list_monitors_action(self, refresh: bool = True) -> dict[str, Any]:
        monitors = self.available_monitors(refresh=refresh)
        return {"monitors": monitors, "total": len(monitors),
                "shown": len(monitors), "omitted": 0, "cap": None,
                "complete": bool(monitors), "truncated": False,
                "truncated_reason": "",
                "incomplete_reason": ("" if monitors else
                                      "nessun monitor rilevato"),
                "selected_monitor": self.config.monitor,
                "monitor": self.config.monitor,
                "monitor_label": self.monitor_label(self.config.monitor),
                "virtual_desktop": {"value": "all", "alias": "mosaic",
                                    "label": "Tutti gli schermi (mosaico)"},
                "mosaic": self.mosaic_state(monitors),
                "default_monitor": "all",
                "default_view": "mosaic"}

    def switch_monitor(self, monitor: str | None) -> dict[str, Any]:
        selected = self.normalize_monitor(monitor)
        monitors = self.available_monitors(refresh=True)
        if monitors and selected not in {"all", "primary"}:
            numbers = {str(item["number"]) for item in monitors if item.get("number")}
            if selected not in numbers:
                raise AgentError(
                    f"Monitor {selected} non rilevato. Monitor disponibili: "
                    + ", ".join(sorted(numbers, key=int)), 404)
        previous = self.config.monitor
        released = self.release_all_input()
        self.config.monitor = selected
        self._capture_region = None
        self._capture_region_monitor = None
        self._capture_region_client_id = None; self._transient_lens = False; self._lens_return_state = None
        self.last_screen = {"width": 0, "height": 0, "left": 0, "top": 0,
                            "captured_at": None, "monitor": selected,
                            "monitors": monitors}
        bounds = None
        if selected == "all" and monitors:
            left = min(item["left"] for item in monitors)
            top = min(item["top"] for item in monitors)
            right = max(item["left"] + item["width"] for item in monitors)
            bottom = max(item["top"] + item["height"] for item in monitors)
            bounds = {"left": left, "top": top,
                      "width": right - left, "height": bottom - top}
        elif monitors:
            chosen = next((item for item in monitors
                           if str(item.get("number")) == selected or
                           (selected == "primary" and item.get("primary"))), None)
            if chosen:
                bounds = {key: chosen[key] for key in
                          ("left", "top", "width", "height")}
        self._invalidate_ui_cache()
        result = {"monitor": selected, "selected_monitor": selected,
                  "previous_monitor": previous,
                  "monitor_label": self.monitor_label(selected),
                  "monitors": monitors, "total_monitors": len(monitors),
                  "monitor_bounds": bounds, "crop_cleared": True,
                  "capture_region": None, "released_input": released,
                  "persisted": "session",
                  "mosaic": self.mosaic_state(monitors, selected),
                  "stream_url": f"/api/stream.mjpg?monitor={selected}"}
        self.audit("switch_monitor", {"from": previous, "to": selected})
        return result


    def capture_frame(self, monitor: str | None = None,
                      force_fresh: bool = False) -> tuple[bytes, dict[str, Any]]:
        """Capture one JPEG frame in memory; never write it to disk.

        ``info`` dichiara sempre: motore + etichetta fallback, metriche
        fps/latenza misurate, vista mostrata (post-crop) e bounds del
        monitor intero, così semantica e clic restano allineati anche
        con crop server attivo.
        """
        self._release_stale_input()
        selected = self._validate_detected_monitor(
            self.normalize_monitor(monitor))
        started = time.monotonic()
        with self.lock:
            region = self._region_for_monitor(selected)
            try:
                if self.capture_service is None:
                    raise RuntimeError("modulo cattura assente")
                data, info = self.capture_service.capture(
                    monitor=selected, region=region,
                    max_width=FRAME_MAX_WIDTH, quality=FRAME_JPEG_QUALITY,
                    include_cursor=True, force_fresh=force_fresh)
                info = dict(info)
            except Exception as capture_exc:
                if platform.system() == "Windows":
                    data, info = self._capture_windows_frame(selected)
                else:
                    data, info = self._capture_linux_frame(selected)
                info = dict(info)
                info["fallback_reason"] = (
                    f"{type(capture_exc).__name__}: {capture_exc}")[:500]
                info["fallback_used"] = True
            info.setdefault("capture_engine",
                            info.get("engine") or "sconosciuto")
            info.setdefault("capture_mode", "worker")
            info.setdefault("fallback_used", bool(
                info.get("fallback_reason")
                or info.get("fallback_errors")
                or info.get("worker_errors")))
            info.setdefault("fallback_reason", None)
            if engine_label is not None:
                info["engine_label"] = engine_label(
                    info["capture_engine"], bool(info["fallback_used"]))
            else:
                info.setdefault("engine_label", info["capture_engine"])
            info["fallback_label"] = (info["engine_label"]
                                      if info["fallback_used"] else None)
            info["dxgi_active"] = (
                info.get("capture_engine") == "dxgi-desktop-duplication")
            info["monitor"] = selected
            info["captured_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            info["format"] = "jpeg-stream"
            # Vista vs monitor intero: con crop, width/left sono la
            # regione; monitor_bounds resta il monitor completo.
            view = {"left": int(info.get("left") or 0),
                    "top": int(info.get("top") or 0),
                    "width": int(info.get("width") or 0),
                    "height": int(info.get("height") or 0)}
            info.setdefault("view_bounds", view)
            if region is None and view["width"]:
                self._full_screens[selected] = dict(view)
                info["monitor_bounds"] = dict(view)
            elif not info.get("monitor_bounds"):
                full = self._full_screens.get(selected)
                info["monitor_bounds"] = dict(full) if full else dict(view)
            if region is not None and info.get("fallback_used"):
                data, info = self._crop_fallback_frame(data, info, region)
                view = {"left": int(info.get("left") or 0),
                        "top": int(info.get("top") or 0),
                        "width": int(info.get("width") or 0),
                        "height": int(info.get("height") or 0)}
                info["view_bounds"] = view
            info["crop_enabled"] = region is not None
            if region is None:
                info["crop_applied"] = False
            else:
                info.setdefault("crop_applied", True)
            info["crop_region"] = self._capture_region_payload() \
                if region is not None else None
            info["capture_region"] = info["crop_region"]
            info["crop_bound_monitor"] = getattr(
                self, "_capture_region_monitor", None)
            info["crop_client_id"] = getattr(
                self, "_capture_region_client_id", None)
            info["coordinate_space"] = {
                "units": "virtual_screen_pixels",
                "view_origin": [view["left"], view["top"]],
                "view_width": view["width"],
                "view_height": view["height"],
                "monitor_bounds": info["monitor_bounds"],
                "crop_applied": region is not None,
                "semantic_to_absolute":
                    "absolute = view_origin + semantic_xy",
            }
            latency_ms = (time.monotonic() - started) * 1000
            info["latency_ms"] = round(latency_ms, 2)
            if self._frame_metrics is not None:
                info["metrics"] = self._frame_metrics.record(
                    latency_ms, len(data), info["capture_engine"],
                    bool(info["fallback_used"]),
                    info.get("fallback_reason"),
                    frame_cached=info.get("frame_cached"),
                    content_age_ms=info.get("content_age_ms",
                                            info.get("frame_age_ms")),
                    static_verified=bool(
                        info.get("static_verified")))
            elif info.get("metrics"):
                pass
            else:
                info["metrics"] = {"fps": None,
                                   "latency_ms": info["latency_ms"],
                                   "frames_total": self.frame_version + 1,
                                   "engine_label": info["engine_label"],
                                   "fallback_used": info["fallback_used"],
                                   "fallback_reason":
                                       info.get("fallback_reason")}
            info["fps"] = info["metrics"].get("fps")
            info["presented_fps"] = info["metrics"].get("presented_fps")
            info["content_fps"] = info["metrics"].get("content_fps")
            _frame_age = info.get("content_age_ms",
                                  info.get("frame_age_ms"))
            info["present_age_ms"] = info["metrics"].get(
                "present_age_ms")
            info["stream_fresh"] = bool(
                info["metrics"].get("stream_fresh")
                or (isinstance(_frame_age, (int, float))
                    and _frame_age <= 2000)
                or info.get("static_verified"))
            info["monitors"] = info.get("monitors") or self.available_monitors()
            info["mosaic"] = self.mosaic_state(
                [m for m in info["monitors"] if isinstance(m, dict)]
                or None, selected)
            info["coordinate_space"]["monitors"] = \
                info["mosaic"]["monitors"]
            info["coordinate_space"]["virtual_bounds"] = \
                info["mosaic"]["virtual_bounds"]
            info["selected_monitor"] = self.config.monitor
            info["monitor_label"] = self.monitor_label(selected)
            self._last_frame_present_at = time.monotonic()
            with self.state_lock:
                self.frame_version += 1
                info["frame_version"] = self.frame_version
            self.last_screen = info
            self.last_screens[selected] = info
            return data, dict(info)

    def stream_metrics(self) -> dict[str, Any]:
        """Metriche stream correnti senza catturare un nuovo frame."""
        if self._frame_metrics is not None:
            return self._frame_metrics.snapshot()
        screen = self.last_screen or {}
        return dict(screen.get("metrics") or {
            "fps": None, "latency_ms": None, "frames_total": 0,
            "engine_label": screen.get("engine_label"),
            "fallback_used": bool(screen.get("fallback_used")),
            "fallback_reason": screen.get("fallback_reason")})

    def _crop_fallback_frame(self, data, info, region):
        """Fallback frame pieno + crop attivo: ritaglia i byte JPEG.

        Senza questo la pagina dichiarava crop ma mostrava il monitor
        intero (regione intera/fallback stale). Se Pillow manca dichiara
        crop_applied=False invece di mentire.
        """
        try:
            from PIL import Image
            opened = Image.open(io.BytesIO(data))
            # JPEG e' gia' RGB: convert("RGB") lo copierebbe intero.
            image = opened if opened.mode == "RGB" \
                else opened.convert("RGB")
            left = int(info.get("left") or 0); top = int(info.get("top") or 0)
            scale_x = image.width / max(1, int(info.get("width") or image.width))
            scale_y = image.height / max(1, int(info.get("height") or image.height))
            box = (max(0, int((region.x-left)*scale_x)), max(0, int((region.y-top)*scale_y)),
                   min(image.width, int((region.x-left+region.width)*scale_x)),
                   min(image.height, int((region.y-top+region.height)*scale_y)))
            if box[2]-box[0] < 8 or box[3]-box[1] < 8:
                raise ValueError("regione fuori dal frame fallback")
            cropped = image.crop(box)
            buffer = io.BytesIO(); cropped.save(buffer, format="JPEG", quality=FRAME_JPEG_QUALITY)
            info = dict(info); info.update({"left": region.x, "top": region.y,
                "width": region.width, "height": region.height,
                "crop_applied": True, "crop_fallback_cropped": True})
            return buffer.getvalue(), info
        except Exception as exc:
            info = dict(info); info["crop_applied"] = False
            info["crop_fallback_error"] = f"{type(exc).__name__}: {exc}"
            return data, info

    def capture_screenshot(self, monitor: str | None = None) -> dict[str, Any]:
        """Compatibility helper: frame metadata only, no file on disk.

        v73: screenshots are always force-fresh (no cached frame).
        """
        return self.capture_frame(monitor, force_fresh=True)[1]

    def _start_windows_frame_worker(self) -> subprocess.Popen[str]:
        script = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class MuseControlNative {
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
  [StructLayout(LayoutKind.Sequential)] public struct POINT { public int x; public int y; }
  [StructLayout(LayoutKind.Sequential)] public struct CURSORINFO {
    public int cbSize; public int flags; public IntPtr hCursor; public POINT ptScreenPos;
  }
  [StructLayout(LayoutKind.Sequential)] public struct ICONINFO {
    public bool fIcon; public int xHotspot; public int yHotspot;
    public IntPtr hbmMask; public IntPtr hbmColor;
  }
  [DllImport("user32.dll")] public static extern bool GetCursorInfo(ref CURSORINFO pci);
  [DllImport("user32.dll")] public static extern bool GetIconInfo(IntPtr hIcon, out ICONINFO piconinfo);
  [DllImport("user32.dll")] public static extern bool DrawIconEx(
    IntPtr hdc, int xLeft, int yTop, IntPtr hIcon, int cxWidth, int cyWidth,
    int istepIfAniCur, IntPtr hbrFlickerFreeDraw, int diFlags);
  [DllImport("gdi32.dll")] public static extern bool DeleteObject(IntPtr hObject);
  [DllImport("user32.dll")] public static extern IntPtr GetDC(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern int ReleaseDC(IntPtr hWnd, IntPtr hDC);
  [DllImport("gdi32.dll")] public static extern IntPtr CreateCompatibleDC(IntPtr hdc);
  [DllImport("gdi32.dll")] public static extern IntPtr CreateCompatibleBitmap(IntPtr hdc, int w, int h);
  [DllImport("gdi32.dll")] public static extern IntPtr SelectObject(IntPtr hdc, IntPtr obj);
  [DllImport("gdi32.dll")] public static extern bool BitBlt(
    IntPtr dst, int x, int y, int w, int h, IntPtr src, int sx, int sy, int rop);
  [DllImport("gdi32.dll")] public static extern bool DeleteDC(IntPtr hdc);
  // Direct BitBlt with SRCCOPY|CAPTUREBLT: Graphics.CopyFromScreen rejects
  // the combined CopyPixelOperation enum on .NET Framework/PowerShell.
  public static IntPtr CaptureScreen(int left, int top, int width, int height) {
    IntPtr screenDc = GetDC(IntPtr.Zero);
    IntPtr memDc = CreateCompatibleDC(screenDc);
    IntPtr bitmap = CreateCompatibleBitmap(screenDc, width, height);
    IntPtr old = SelectObject(memDc, bitmap);
    bool ok = BitBlt(memDc, 0, 0, width, height, screenDc, left, top,
                     0x00CC0020 | 0x40000000);
    SelectObject(memDc, old);
    DeleteDC(memDc);
    ReleaseDC(IntPtr.Zero, screenDc);
    if (!ok) { DeleteObject(bitmap); return IntPtr.Zero; }
    return bitmap;
  }
  // Draws the hardware cursor (excluded by screen capture) into the frame.
  // Returns false instead of throwing: a cursor failure must never kill a frame.
  public static bool DrawCursor(IntPtr hdc, int boundsLeft, int boundsTop, int width, int height) {
    try {
      CURSORINFO ci = new CURSORINFO();
      ci.cbSize = Marshal.SizeOf(typeof(CURSORINFO));
      if (!GetCursorInfo(ref ci)) return false;
      if (ci.flags != 1 || ci.hCursor == IntPtr.Zero) return false; // not showing
      int x = ci.ptScreenPos.x - boundsLeft;
      int y = ci.ptScreenPos.y - boundsTop;
      if (x < 0 || y < 0 || x >= width || y >= height) return false; // other monitor
      ICONINFO ii;
      if (GetIconInfo(ci.hCursor, out ii)) {
        x -= ii.xHotspot; y -= ii.yHotspot;
        if (ii.hbmMask != IntPtr.Zero) DeleteObject(ii.hbmMask);
        if (ii.hbmColor != IntPtr.Zero) DeleteObject(ii.hbmColor);
      }
      return DrawIconEx(hdc, x, y, ci.hCursor, 0, 0, 0, IntPtr.Zero, 3); // DI_NORMAL
    } catch { return false; }
  }
}
"@
# PerMonitorV2 prima di leggere Screen.Bounds: con la sola
# system-awareness i bounds del monitor secondario con scaling
# diverso sono virtualizzati e frame/coordinate non coincidono.
$dpiAwareness = 'rejected'
try {
  if ([MuseControlNative]::SetProcessDpiAwarenessContext([IntPtr](-4))) {
    $dpiAwareness = 'per-monitor-v2'
  } elseif ([MuseControlNative]::SetProcessDPIAware()) {
    $dpiAwareness = 'system'
  }
} catch { $dpiAwareness = "error: $($_.Exception.Message)" }
while ($true) {
  $requested = [Console]::In.ReadLine()
  if ($null -eq $requested) { break }
  $requested = $requested.Trim()
  if (-not $requested) { continue }
  $screens = @([System.Windows.Forms.Screen]::AllScreens)
  $monitors = @()
  foreach ($screen in $screens) {
    $number = $null
    if ($screen.DeviceName -match 'DISPLAY(\d+)$') { $number = [int]$Matches[1] }
    $monitors += @{
      number = $number; device_name = $screen.DeviceName
      primary = [bool]$screen.Primary
      width = $screen.Bounds.Width; height = $screen.Bounds.Height
      left = $screen.Bounds.Left; top = $screen.Bounds.Top
    }
  }
  $selected = $null; $deviceName = $null; $isPrimary = $false
  if ($requested -eq 'all') {
    $bounds = [System.Windows.Forms.SystemInformation]::VirtualScreen
  } elseif ($requested -eq 'primary') {
    $selected = [System.Windows.Forms.Screen]::PrimaryScreen
    $bounds = $selected.Bounds; $deviceName = $selected.DeviceName; $isPrimary = $true
  } else {
    $wanted = [int]$requested
    foreach ($screen in $screens) {
      if ($screen.DeviceName -match "DISPLAY${wanted}`$") { $selected = $screen; break }
    }
    if (-not $selected -and $wanted -ge 1 -and $wanted -le $screens.Count) {
      $selected = $screens[$wanted - 1]
    }
    if (-not $selected) { throw "Monitor $wanted non trovato" }
    $bounds = $selected.Bounds; $deviceName = $selected.DeviceName
    $isPrimary = [bool]$selected.Primary
  }
  $hBitmap = [MuseControlNative]::CaptureScreen($bounds.Left, $bounds.Top, $bounds.Width, $bounds.Height)
  if ($hBitmap -eq [IntPtr]::Zero) { throw "BitBlt cattura non riuscita" }
  $bmp = [System.Drawing.Bitmap]::FromHbitmap($hBitmap)
  [MuseControlNative]::DeleteObject($hBitmap) | Out-Null
  $gfx = [System.Drawing.Graphics]::FromImage($bmp)
  $outBmp = $bmp; $outGfx = $null; $stream = $null
  try {
    $cursorDrawn = $false
    try {
      $hdc = $gfx.GetHdc()
      try {
        $cursorDrawn = [MuseControlNative]::DrawCursor($hdc, $bounds.Left, $bounds.Top, $bounds.Width, $bounds.Height)
      } finally { $gfx.ReleaseHdc($hdc) }
    } catch { $cursorDrawn = $false }
    if ($bounds.Width -gt 1600) {
      $scale = 1600.0 / $bounds.Width
      $newW = 1600; $newH = [int][Math]::Round($bounds.Height * $scale)
      $outBmp = New-Object System.Drawing.Bitmap($newW, $newH)
      $outGfx = [System.Drawing.Graphics]::FromImage($outBmp)
      $outGfx.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
      $outGfx.DrawImage($bmp, 0, 0, $newW, $newH)
    }
    $stream = New-Object System.IO.MemoryStream
    $outBmp.Save($stream, [System.Drawing.Imaging.ImageFormat]::Jpeg)
    $base64 = [Convert]::ToBase64String($stream.ToArray())
  } finally {
    if ($stream) { $stream.Dispose() }
    if ($outGfx) { $outGfx.Dispose() }
    if ($outBmp -ne $bmp) { $outBmp.Dispose() }
    $gfx.Dispose(); $bmp.Dispose()
  }
  @{
    width=$bounds.Width; height=$bounds.Height; left=$bounds.Left; top=$bounds.Top
    device_name=$deviceName; primary=$isPrimary; monitors=$monitors
    capture_engine='gdi-captureblt'; cursor_drawn=[bool]$cursorDrawn
    dpi_awareness=$dpiAwareness; image_base64=$base64
  } | ConvertTo-Json -Compress -Depth 5
  [Console]::Out.Flush()
}
"""
        return subprocess.Popen(
            _powershell_file_command(script, "frame-worker"),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            bufsize=1,
        )

    def _capture_windows_frame(self, monitor: str) -> tuple[bytes, dict[str, Any]]:
        last_error = ""
        if time.monotonic() >= self._frame_worker_disabled_until:
            for _attempt in range(2):
                worker = self._frame_worker
                if worker is None or worker.poll() is not None:
                    worker = self._start_windows_frame_worker()
                    self._frame_worker = worker
                diagnostics: list[str] = []
                try:
                    assert worker.stdin is not None and worker.stdout is not None
                    worker.stdin.write(monitor + "\n")
                    worker.stdin.flush()
                    while True:
                        line = worker.stdout.readline()
                        if not line:
                            detail = " | ".join(diagnostics[-4:])
                            raise OSError(
                                "worker frame Windows terminato"
                                + (f": {detail}" if detail else "")
                            )
                        stripped = line.strip()
                        if stripped.startswith("{"):
                            payload = json.loads(stripped)
                            data = base64.b64decode(payload.pop("image_base64"))
                            payload["capture_mode"] = "worker"
                            return data, payload
                        if stripped:
                            diagnostics.append(stripped)
                except Exception as exc:
                    last_error = str(exc)
                    try:
                        worker.kill()
                    except Exception:
                        pass
                    self._frame_worker = None
            self._frame_worker_disabled_until = time.monotonic() + 60.0
        try:
            data, info = self._capture_windows_frame_oneshot(monitor)
            info["capture_mode"] = "fallback"
            if last_error:
                info["worker_error"] = last_error[:500]
            return data, info
        except Exception as fallback_exc:
            raise AgentError(
                "Frame Windows non riuscito. "
                f"Worker: {last_error or 'disabilitato temporaneamente'}; "
                f"fallback: {fallback_exc}",
                500,
            )

    def _capture_windows_frame_oneshot(
        self, monitor: str
    ) -> tuple[bytes, dict[str, Any]]:
        """One-shot in-memory JPEG capture, based on the proven screenshot path."""
        script = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class MuseControlNative {
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
  [StructLayout(LayoutKind.Sequential)] public struct POINT { public int x; public int y; }
  [StructLayout(LayoutKind.Sequential)] public struct CURSORINFO {
    public int cbSize; public int flags; public IntPtr hCursor; public POINT ptScreenPos;
  }
  [StructLayout(LayoutKind.Sequential)] public struct ICONINFO {
    public bool fIcon; public int xHotspot; public int yHotspot;
    public IntPtr hbmMask; public IntPtr hbmColor;
  }
  [DllImport("user32.dll")] public static extern bool GetCursorInfo(ref CURSORINFO pci);
  [DllImport("user32.dll")] public static extern bool GetIconInfo(IntPtr hIcon, out ICONINFO piconinfo);
  [DllImport("user32.dll")] public static extern bool DrawIconEx(
    IntPtr hdc, int xLeft, int yTop, IntPtr hIcon, int cxWidth, int cyWidth,
    int istepIfAniCur, IntPtr hbrFlickerFreeDraw, int diFlags);
  [DllImport("gdi32.dll")] public static extern bool DeleteObject(IntPtr hObject);
  [DllImport("user32.dll")] public static extern IntPtr GetDC(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern int ReleaseDC(IntPtr hWnd, IntPtr hDC);
  [DllImport("gdi32.dll")] public static extern IntPtr CreateCompatibleDC(IntPtr hdc);
  [DllImport("gdi32.dll")] public static extern IntPtr CreateCompatibleBitmap(IntPtr hdc, int w, int h);
  [DllImport("gdi32.dll")] public static extern IntPtr SelectObject(IntPtr hdc, IntPtr obj);
  [DllImport("gdi32.dll")] public static extern bool BitBlt(
    IntPtr dst, int x, int y, int w, int h, IntPtr src, int sx, int sy, int rop);
  [DllImport("gdi32.dll")] public static extern bool DeleteDC(IntPtr hdc);
  // Direct BitBlt with SRCCOPY|CAPTUREBLT: Graphics.CopyFromScreen rejects
  // the combined CopyPixelOperation enum on .NET Framework/PowerShell.
  public static IntPtr CaptureScreen(int left, int top, int width, int height) {
    IntPtr screenDc = GetDC(IntPtr.Zero);
    IntPtr memDc = CreateCompatibleDC(screenDc);
    IntPtr bitmap = CreateCompatibleBitmap(screenDc, width, height);
    IntPtr old = SelectObject(memDc, bitmap);
    bool ok = BitBlt(memDc, 0, 0, width, height, screenDc, left, top,
                     0x00CC0020 | 0x40000000);
    SelectObject(memDc, old);
    DeleteDC(memDc);
    ReleaseDC(IntPtr.Zero, screenDc);
    if (!ok) { DeleteObject(bitmap); return IntPtr.Zero; }
    return bitmap;
  }
  // Draws the hardware cursor (excluded by screen capture) into the frame.
  // Returns false instead of throwing: a cursor failure must never kill a frame.
  public static bool DrawCursor(IntPtr hdc, int boundsLeft, int boundsTop, int width, int height) {
    try {
      CURSORINFO ci = new CURSORINFO();
      ci.cbSize = Marshal.SizeOf(typeof(CURSORINFO));
      if (!GetCursorInfo(ref ci)) return false;
      if (ci.flags != 1 || ci.hCursor == IntPtr.Zero) return false; // not showing
      int x = ci.ptScreenPos.x - boundsLeft;
      int y = ci.ptScreenPos.y - boundsTop;
      if (x < 0 || y < 0 || x >= width || y >= height) return false; // other monitor
      ICONINFO ii;
      if (GetIconInfo(ci.hCursor, out ii)) {
        x -= ii.xHotspot; y -= ii.yHotspot;
        if (ii.hbmMask != IntPtr.Zero) DeleteObject(ii.hbmMask);
        if (ii.hbmColor != IntPtr.Zero) DeleteObject(ii.hbmColor);
      }
      return DrawIconEx(hdc, x, y, ci.hCursor, 0, 0, 0, IntPtr.Zero, 3); // DI_NORMAL
    } catch { return false; }
  }
}
"@
# PerMonitorV2 prima di leggere Screen.Bounds: con la sola
# system-awareness i bounds del monitor secondario con scaling
# diverso sono virtualizzati e frame/coordinate non coincidono.
$dpiAwareness = 'rejected'
try {
  if ([MuseControlNative]::SetProcessDpiAwarenessContext([IntPtr](-4))) {
    $dpiAwareness = 'per-monitor-v2'
  } elseif ([MuseControlNative]::SetProcessDPIAware()) {
    $dpiAwareness = 'system'
  }
} catch { $dpiAwareness = "error: $($_.Exception.Message)" }
$requested = $env:MUSE_CONTROL_MONITOR
$screens = @([System.Windows.Forms.Screen]::AllScreens)
$selected = $null; $deviceName = $null; $isPrimary = $false
if ($requested -eq 'all') {
  $bounds = [System.Windows.Forms.SystemInformation]::VirtualScreen
} elseif ($requested -eq 'primary') {
  $selected = [System.Windows.Forms.Screen]::PrimaryScreen
  $bounds = $selected.Bounds; $deviceName = $selected.DeviceName; $isPrimary = $true
} else {
  $wanted = [int]$requested
  foreach ($screen in $screens) {
    if ($screen.DeviceName -match "DISPLAY${wanted}`$") { $selected = $screen; break }
  }
  if (-not $selected -and $wanted -ge 1 -and $wanted -le $screens.Count) {
    $selected = $screens[$wanted - 1]
  }
  if (-not $selected) { throw "Monitor $wanted non trovato" }
  $bounds = $selected.Bounds; $deviceName = $selected.DeviceName
  $isPrimary = [bool]$selected.Primary
}
$hBitmap = [MuseControlNative]::CaptureScreen($bounds.Left, $bounds.Top, $bounds.Width, $bounds.Height)
if ($hBitmap -eq [IntPtr]::Zero) { throw "BitBlt cattura non riuscita" }
$bmp = [System.Drawing.Bitmap]::FromHbitmap($hBitmap)
[MuseControlNative]::DeleteObject($hBitmap) | Out-Null
$gfx = [System.Drawing.Graphics]::FromImage($bmp)
$stream = New-Object System.IO.MemoryStream
try {
  $cursorDrawn = $false
  try {
    $hdc = $gfx.GetHdc()
    try {
      $cursorDrawn = [MuseControlNative]::DrawCursor($hdc, $bounds.Left, $bounds.Top, $bounds.Width, $bounds.Height)
    } finally { $gfx.ReleaseHdc($hdc) }
  } catch { $cursorDrawn = $false }
  $bmp.Save($stream, [System.Drawing.Imaging.ImageFormat]::Jpeg)
  $base64 = [Convert]::ToBase64String($stream.ToArray())
} finally {
  $stream.Dispose(); $gfx.Dispose(); $bmp.Dispose()
}
@{
  width=$bounds.Width; height=$bounds.Height; left=$bounds.Left; top=$bounds.Top
  device_name=$deviceName; primary=$isPrimary; image_base64=$base64
  capture_engine='gdi-captureblt'; cursor_drawn=[bool]$cursorDrawn
  dpi_awareness=$dpiAwareness
} | ConvertTo-Json -Compress
"""
        env = child_env()
        env["MUSE_CONTROL_MONITOR"] = monitor
        completed = subprocess.run(
            _powershell_file_command(script, "frame-worker"),
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=30,
            env=env,
            check=False,
        )
        if completed.returncode != 0:
            raise AgentError(
                completed.stderr.strip() or completed.stdout.strip() or "errore PowerShell",
                500,
            )
        lines = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
        payload = json.loads(lines[-1])
        data = base64.b64decode(payload.pop("image_base64"))
        return data, payload

    def _capture_linux_frame(self, monitor: str) -> tuple[bytes, dict[str, Any]]:
        try:
            from PIL import Image, ImageDraw, ImageGrab
        except Exception as exc:  # pragma: no cover - environment dependent
            raise AgentError(f"Pillow non disponibile per il frame Linux: {exc}", 500)

        if monitor not in {"1", "primary", "all"}:
            raise AgentError(f"Monitor {monitor} non disponibile in questo ambiente Linux")
        display = os.environ.get("DISPLAY", "")
        image = None
        errors: list[str] = []
        if display:
            try:
                image = ImageGrab.grab(xdisplay=display)
            except Exception as exc:
                errors.append(str(exc))
        if image is None:
            image = Image.new("RGB", (1280, 800), (24, 24, 32))
            draw = ImageDraw.Draw(image)
            draw.rectangle((40, 40, 1240, 760), outline=(255, 122, 0), width=4)
            draw.text((70, 80), "MUSE//CONTROL", fill=(255, 255, 255))
            draw.text(
                (70, 130),
                "Nessun desktop grafico disponibile in questo processo.",
                fill=(220, 220, 220),
            )
            if errors:
                draw.text((70, 180), errors[-1][:110], fill=(255, 180, 120))
        width, height = image.width, image.height
        if width > FRAME_MAX_WIDTH:
            image = image.resize(
                (FRAME_MAX_WIDTH, round(height * FRAME_MAX_WIDTH / width))
            )
        buffer = io.BytesIO()
        image.convert("RGB").save(
            buffer, format="JPEG", quality=FRAME_JPEG_QUALITY
        )
        return buffer.getvalue(), {
            "width": width,
            "height": height,
            "left": 0,
            "top": 0,
            "placeholder": not bool(display),
            "capture_engine": "linux-placeholder" if not display else "linux-pillow-x11",
            "capture_mode": "fallback",
        }

    # ------------------------------------------------------------------
    # Semantic channel: Windows UI Automation
    # ------------------------------------------------------------------
    def capture_capabilities(self) -> dict[str, Any]:
        """Declare capture engine honestly; probe WGC without claiming it."""
        if getattr(self, "capture_service", None) is not None:
            caps = dict(self.capture_service.capabilities())
            caps.setdefault("engine", caps.get("capture_engine", "dxgi-or-gdi"))
            caps.setdefault("wgc_active", False)
            # Metriche agente: includono anche il fallback PowerShell.
            caps["metrics"] = self.stream_metrics()
            caps["fps"] = caps["metrics"].get("fps")
            caps["latency_ms"] = caps["metrics"].get("latency_ms")
            caps["engine_label"] = caps["metrics"].get(
                "engine_label") or caps.get("engine_label")
            caps["fallback_used"] = caps["metrics"].get("fallback_used")
            caps["fallback_label"] = caps["metrics"].get("fallback_label")
            return caps
        if platform.system() != "Windows":
            metrics = self.stream_metrics()
            return {"engine": "linux", "wgc_available": False,
                    "wgc_active": False, "metrics": metrics,
                    "fps": metrics.get("fps"),
                    "latency_ms": metrics.get("latency_ms"),
                    "engine_label": metrics.get("engine_label"),
                    "fallback_used": metrics.get("fallback_used"),
                    "fallback_label": metrics.get("fallback_label")}
        cached = getattr(self, "_capture_caps_cache", None)
        if cached is not None:
            return dict(cached)
        available = False
        try:
            completed = subprocess.run(
                _powershell_file_command(
                    "$ProgressPreference='SilentlyContinue'; "
                    "try { [void][Windows.Graphics.Capture.GraphicsCaptureSession,Windows.Graphics.Capture,ContentType=WindowsRuntime]; 'yes' } catch { 'no' }",
                    "wgc-probe"),
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False)
            available = completed.stdout.strip().endswith("yes")
        except Exception:
            available = False
        caps = {"engine": "gdi-captureblt", "wgc_available": available,
                "wgc_active": False,
                "note": "WGC rilevata ma non attiva; cattura GDI CaptureBlt"}
        self._capture_caps_cache = caps
        result = dict(caps)
        result["metrics"] = self.stream_metrics()
        result["fps"] = result["metrics"].get("fps")
        result["latency_ms"] = result["metrics"].get("latency_ms")
        result["engine_label"] = result["metrics"].get("engine_label") \
            or "GDI CaptureBlt"
        result["fallback_used"] = result["metrics"].get("fallback_used")
        result["fallback_label"] = result["metrics"].get("fallback_label")
        return result

    def fast_state(self) -> dict[str, Any]:
        """Cheap state for frequent polling; no PowerShell/UIA involved."""
        now = time.monotonic()
        if self._desktop_cache is None or now - self._desktop_cached_at > 2.0:
            self._desktop_cache = self.desktop_files()
            self._desktop_cached_at = now
        windows = self.list_windows()
        if annotate_windows is not None:
            try:
                windows = annotate_windows(windows)
            except Exception:
                pass
        windows_total = self._windows_total_seen
        if windows_total is None:
            windows_total = len(windows)
        return {
            "windows": windows,
            "windows_total": windows_total,
            "windows_shown": len(windows),
            "windows_truncated": bool(windows_total > 80),
            "desktop_files": self._desktop_cache,
            "desktop_total": len(self._desktop_cache or []),
            "desktop_cache_age_ms": int(
                max(0.0, now - self._desktop_cached_at) * 1000),
            "stream_metrics": self.stream_metrics(),
            "monitor": self.config.monitor,
            "selected_monitor": self.config.monitor,
            "monitor_label": self.monitor_label(self.config.monitor),
            "monitors": self.available_monitors(),
            "mosaic": self.mosaic_state(),
            "default_monitor": "all",
            "roots": [str(root) for root in self.config.roots],
            "base_root": str(self.config.roots[0])
            if self.config.roots else None,
            "input_enabled": self.config.enable_input,
            **self.physical_input_state(),
            **self.direct_state(),
            "app_version": APP_VERSION,
            "build_hash": BUILD_HASH,
            "disk_mismatch": disk_mismatch(),
            "restart_required": disk_mismatch(),
            "last_input_diag": dict(self._last_input_diag),
            "write_enabled": self.config.enable_write,
            "scripts_enabled": self.config.enable_scripts,
            "capture_region": self._capture_region_payload(),
            "pressed_buttons": sorted(self.pressed_buttons),
            "pressed_keys": sorted(self.pressed_keys),
            **self.shared_session_state(),
            "capture": self.capture_capabilities(),
        }

    def _plan_export_path(self, requested: str,
                          preset: str) -> tuple[Path, bool]:
        """Destinazione export assoluta e libera (anti-overwrite).

        Relativo = rispetto alla prima root, dichiarata dal chiamante;
        se il nome è occupato si rinomina con contatore, mai overwrite.
        """
        if requested:
            lexical = Path(str(requested).strip()).expanduser()
            if not lexical.is_absolute():
                base = self.config.roots[0] if self.config.roots \
                    else Path.home()
                lexical = base / lexical
            if lexical.is_symlink():
                # resolve() seguirebbe il link (anche rotto) e
                # scriverebbe sul target: nome occupato, rinomina
                # lessicale prima di risolvere/policy.
                stem, suffix = lexical.stem, lexical.suffix or ".jpg"
                counter = 2
                candidate = lexical.with_name(f"{stem}-{counter}{suffix}")
                while (candidate.exists() or candidate.is_symlink()) \
                        and counter <= 1000:
                    counter += 1
                    candidate = lexical.with_name(
                        f"{stem}-{counter}{suffix}")
                if candidate.exists() or candidate.is_symlink():
                    raise AgentError("Nessun nome export libero", 409)
                return (self.resolve_allowed_path(str(candidate),
                                                  write=True), True)
            target = self.resolve_allowed_path(requested, write=True)
        else:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            export_base = self.config.roots[0] if self.config.roots \
                else Path.home()
            target = self.resolve_allowed_path(
                str(export_base / "exports"
                    / f"muse-control-{preset}-{stamp}.jpg"), write=True)
        renamed = False
        # lexists: symlink rotto = nome occupato (exists() False
        # faceva ripianificare lo stesso target in loop infinito).
        if target.exists() or target.is_symlink():
            stem, suffix = target.stem, target.suffix or ".jpg"
            counter = 2
            while (target.exists() or target.is_symlink()) and counter <= 1000:
                target = target.with_name(f"{stem}-{counter}{suffix}")
                counter += 1
            if target.exists() or target.is_symlink():
                raise AgentError("Nessun nome export libero", 409)
            renamed = True
        return target, renamed

    def media_action(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Azione media con preview stabile e anti-overwrite.

        Preview (``preview``/``dry_run``): dichiara la destinazione
        ASSOLUTA finale e un ``preview_id``; la conferma con quel id
        (o con ``planned_destination``/``save_path`` della preview)
        scrive esattamente lì se ancora libero, altrimenti rinomina
        dichiarandolo. Nessuna preview relativa rigenerata, nessun
        overwrite anche se richiesto.
        """
        data, info = self.capture_frame(
            str(payload.get("monitor", self.config.monitor)))
        # Export non deve usare in silenzio un frame di 15 s fa:
        # ricattura una volta; se resta statico/cached lo dichiara.
        age = info.get("frame_age_ms")
        if isinstance(age, (int, float)) and age > 2000:
            data, info = self.capture_frame(
                str(payload.get("monitor", self.config.monitor)))
            info = dict(info)
            info["export_recaptured_for_age"] = True
        request = {k: v for k, v in payload.items()
                   if k not in {"action", "monitor"}}
        action_name = str(payload.get("media_action")
                          or request.get("action") or "zoom")
        request["action"] = action_name
        preview = bool(payload.get("preview") or payload.get("dry_run")
                       or action_name == "social_export_preview")
        if preview and action_name == "social_export_preview":
            request["action"] = "social_export"
        # La destinazione la gestisce l'agent (preview stabile):
        # niente destination_dir al modulo, che scriverebbe per conto suo.
        for key in ("destination_dir", "destination", "planned_destination",
                    "save_path", "preview", "dry_run", "preview_id",
                    "preview_token", "expected_output_sha256",
                    "freeze_destination", "overwrite"):
            request.pop(key, None)
        try:
            result = media_action(request, data)
        except MediaError as exc:
            raise AgentError(str(exc), getattr(exc, "status", 400))
        out = dict(result.info)
        out["source_screen"] = {
            key: info.get(key) for key in
            ("width", "height", "left", "top", "capture_engine",
             "engine_label", "fallback_used", "monitor_bounds",
             "view_bounds", "coordinate_space", "crop_applied",
             "frame_cached", "frame_age_ms", "content_age_ms",
             "content_static", "cache_revalidated",
             "export_recaptured_for_age",
             "content_version", "monitor", "monitor_label",
             "output_width", "output_height", "scale")}
        # Coordinate assolute virtual-screen del crop/zoom applicato:
        # allinea semantica (assoluta) e media (pixel della vista).
        view = info.get("view_bounds") or {}
        origin_x = int(view.get("left") or info.get("left") or 0)
        origin_y = int(view.get("top") or info.get("top") or 0)
        # crop_box/center sono pixel FRAME sorgente (output_width);
        # assoluto vista = origine + pixel * view/source (384 frame
        # su vista 1080 = 540, non 384+origine: v40).
        src_w = float(info.get("output_width") or view.get("width")
                      or info.get("width") or 0)
        src_h = float(info.get("output_height") or view.get("height")
                      or info.get("height") or 0)
        scale_x = (float(view.get("width") or src_w) / src_w
                   if src_w else 1.0)
        scale_y = (float(view.get("height") or src_h) / src_h
                   if src_h else 1.0)
        out["coordinate_scale"] = [scale_x, scale_y]
        if out.get("crop_box"):
            box = out["crop_box"]
            out["crop_box_absolute"] = [
                round(origin_x + box[0] * scale_x, 2),
                round(origin_y + box[1] * scale_y, 2),
                round(origin_x + box[2] * scale_x, 2),
                round(origin_y + box[3] * scale_y, 2)]
        center = out.get("center_applied_pixels") or out.get(
            "center_applied_source_pixels")
        if center:
            out["center_applied_absolute"] = [
                round(origin_x + center[0] * scale_x, 2),
                round(origin_y + center[1] * scale_y, 2)]
        out["image_base64_length"] = len(base64.b64encode(result.data))
        out["image_sha256"] = hashlib.sha256(result.data).hexdigest()
        out["image_bytes"] = len(result.data)
        export_actions = {"social_export", "social", "crop", "zoom",
                          "thumbnail", "resize"}
        requested = str(payload.get("planned_destination")
                        or payload.get("save_path") or "")
        preview_id = str(payload.get("preview_id") or "")
        stored = self._export_previews.get(preview_id) if preview_id \
            else None
        if stored and not requested:
            requested = str(stored["destination_path"])
        if not requested and action_name not in export_actions \
                and not preview:
            out.update({"preview": False, "dry_run": False,
                        "written": False, "destination_path": None,
                        "saved_path": None, "overwritten": False})
            return out
        preset = str(request.get("preset") or action_name)
        freeze = bool(payload.get("freeze_destination") or stored
                      or payload.get("preview_token"))
        if freeze and requested and Path(requested).exists():
            raise AgentError(
                "destination_changed: destinazione congelata occupata; "
                "nuova preview richiesta, nessuna rinomina silenziosa", 409)
        target, renamed = self._plan_export_path(requested, preset)
        if freeze and requested and str(target) != str(Path(requested)):
            raise AgentError(
                "destination_changed: destinazione congelata cambiata; "
                "nuova preview richiesta", 409)
        out.update({
            "destination_path": str(target),
            "destination_dir": str(target.parent),
            "destination_is_absolute": True,
            "destination_base": (str(self.config.roots[0])
                                 if requested and self.config.roots
                                 and not Path(requested).is_absolute()
                                 else None),
            "base_root": (str(self.config.roots[0])
                          if requested and self.config.roots
                          and not Path(requested).is_absolute()
                          else None),
            "resolved_from": ("base_root" if requested
                              and not Path(requested).is_absolute()
                              else "absolute" if requested
                              else "default_exports"),
            "path_absolute": str(target),
            "path_input": requested or None,
            "planned_destination": str(target),
            "save_path": str(target),
            "renamed_due_to_existing": renamed,
            "would_overwrite": False,
            "overwritten": False,
        })
        if payload.get("overwrite"):
            out["overwrite_ignored"] = True
        if preview:
            new_preview_id = secrets.token_hex(8)
            self._export_previews[new_preview_id] = {
                "destination_path": str(target), "preset": preset,
                "created_at": time.time(), "data": result.data,
                "sha256": out["image_sha256"],
                "source_screen": out["source_screen"]}
            # Tetto memoria: solo le ultime 20 preview.
            while len(self._export_previews) > 20:
                self._export_previews.pop(
                    next(iter(self._export_previews)))
            out.update({"preview": True, "dry_run": True,
                        "written": False, "saved_path": None,
                        "preview_id": new_preview_id,
                        "preview_image_base64": base64.b64encode(
                            result.data).decode("ascii"),
                        "preview_image_mime": "image/jpeg",
                        "preview_sha256": out["image_sha256"],
                        "preview_token": hashlib.sha256(
                            (str(target) + "|" + out["image_sha256"])
                            .encode("utf-8")).hexdigest(),
                        "destination_frozen": True,
                        "frozen_destination_path": str(target),
                        "expected_output_sha256": out["image_sha256"],
                        "note": "anteprima: nessuna scrittura; conferma "
                                "con preview_id per scrivere qui"})
            return out
        if not self.config.enable_write:
            raise AgentError("Writing not enabled", 403)
        data_to_write = result.data
        exact_preview = False
        if stored and stored.get("data"):
            if time.time() - float(stored.get("created_at") or 0) > 600:
                raise AgentError("Anteprima export scaduta: rigenerala", 409)
            data_to_write = stored["data"]
            exact_preview = True
            expected = str(payload.get("expected_output_sha256") or "")
            if expected and expected != stored.get("sha256"):
                raise AgentError(
                    "preview_token_mismatch: hash preview diverso", 409)
            token = str(payload.get("preview_token") or "")
            want = hashlib.sha256(
                (str(stored["destination_path"]) + "|" +
                 str(stored.get("sha256") or "")).encode("utf-8")
            ).hexdigest()
            if token and token != want:
                raise AgentError(
                    "preview_token_mismatch: token preview diverso", 409)
            out["image_sha256"] = stored.get("sha256")
            out["source_screen"] = stored.get("source_screen") or out["source_screen"]
        target.parent.mkdir(parents=True, exist_ok=True)
        # Scrittura esclusiva: anche in race, rinomina dichiarata.
        while True:
            fd, tmp_name = tempfile.mkstemp(
                prefix=".muse-export-", dir=str(target.parent))
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data_to_write)
                os.link(tmp_path, target)  # anti-overwrite atomico
                break
            except FileExistsError:
                if freeze:
                    raise AgentError(
                        "destination_changed: destinazione congelata "
                        "occupata in race; nessuna rinomina", 409)
                target, _ = self._plan_export_path(str(target), preset)
                renamed = True
                out["renamed_due_to_existing"] = True
            finally:
                tmp_path.unlink(missing_ok=True)
        if preview_id:
            self._export_previews.pop(preview_id, None)
        out.update({"preview": False, "dry_run": False, "written": True,
                    "destination_path": str(target),
                    "planned_destination": str(target),
                    "save_path": str(target),
                    "saved_path": str(target),
                    "saved_bytes": len(data_to_write),
                    "exact_preview_bytes": exact_preview,
                    "preview_id": preview_id or None})
        return out

    def close_services(self) -> None:
        for service in (getattr(self, "capture_service", None),
                        getattr(self, "uia_client", None)):
            try:
                if service is not None:
                    service.close()
            except Exception:
                pass

    def status(self) -> dict[str, Any]:
        return {
            "app": APP_NAME,
            "app_version": APP_VERSION,
            "contract_version": CONTRACT_VERSION,
            "version": APP_VERSION,
            "build_hash": BUILD_HASH,
            "disk_build_hash": disk_build_hash(),
            "disk_mismatch": disk_mismatch(),
            "restart_required": disk_mismatch(),
            "platform": platform.platform(),
            "system": platform.system(),
            "user": getpass.getuser(),
            "host": self.config.host,
            "port": self.config.port,
            "input_enabled": self.config.enable_input,
            **self.physical_input_state(),
            **self.direct_state(),
            "scripts_enabled": self.config.enable_scripts,
            "write_enabled": self.config.enable_write,
            "roots": [str(root) for root in self.config.roots],
            "base_root": str(self.config.roots[0])
            if self.config.roots else None,
            # Cartella app corrente (file agent): root limitato
            # dichiarato per snapshot/search audit, mai la drive
            # root di base_root/roots (PC intero).
            "app_root": str(Path(__file__).resolve().parent.parent),
            "src_dir": str(Path(__file__).resolve().parent),
            "clipboard_enabled": self.config.enable_clipboard,
            "supported_actions": list(SUPPORTED_ACTIONS),
            "selftest": self.selftest_status(),
            "monitor": self.config.monitor,
            "selected_monitor": self.config.monitor,
            "monitor_label": self.monitor_label(self.config.monitor),
            "monitors": self.available_monitors(),
            "mosaic": self.mosaic_state(),
            "default_monitor": "all",
            "read_before_act": {
                "supported": True,
                "fields": ["read_before_act", "expected_text",
                           "expected_window", "require_stable_frame"],
                "snapshot_action": "read_snapshot",
                "lens_action": "zoom",
                "lens_click_action": "zoom_click",
                "lens_no_coordinates": True,
                "lens_no_hud_controls": True,
                "lens_transient": True, "lens_gesture": "Shift+click", "lens_return_view": "previous", "lens_return_previous_view": True, "lens_dezoom_restores_exact_previous_view": True, "default_view": "mosaic",
                "ocr": self._ocr_capability(),
                "stop_if_unreadable": True},
            "server_time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "screen": self.last_screen,
            "stream_metrics": self.stream_metrics(),
            "capture_region": self._capture_region_payload(),
            **self.shared_session_state(),
            "crop_enabled": self._capture_region is not None,
            "app_catalog_cache_age_ms": (
                int((time.monotonic() - self._app_catalog_cached_at)
                    * 1000)
                if self._app_catalog_cache is not None
                and self._app_catalog_cached_at else None),
            "app_catalog_ttl_seconds": APP_CATALOG_TTL_SECONDS,
            "safety": {
                "frame_version": self.frame_version,
                "frame_format": "jpeg-stream-in-memory",
                "delete_min_interval_seconds": DELETE_MIN_INTERVAL_SECONDS,
                "delete_burst_limit": DELETE_BURST_LIMIT,
                "delete_burst_window_seconds": DELETE_BURST_WINDOW_SECONDS,
                "agent_locked": self.agent_locked,
                "pressed_buttons": sorted(self.pressed_buttons),
                "pressed_keys": sorted(self.pressed_keys),
                "input_held": bool(self.pressed_buttons
                                   or self.pressed_keys),
                "stale_input_seconds": STALE_INPUT_SECONDS,
            },
        }

    def selftest_quick(self, report_dir: str = "") -> dict[str, Any]:
        """Report self-test quick verificabile, generato server-side.

        Nessun input fisico/semantico, nessuna chat, nessuna app
        aperta: verifiche in-process e scrittura solo di
        report.json/html/txt nella cartella report dichiarata
        (``report_dir`` esplicita o prima candidata scrivibile).
        Stato finale terminale, rileggibile da ``selftest_status``.
        """
        app_root = Path(__file__).resolve().parent.parent
        service = getattr(self, "workspace_service", None)
        if service is not None and hasattr(service, "selftest_quick"):
            return service.selftest_quick(
                report_dir or None, app_version=APP_VERSION,
                app_root=app_root, source="agent")
        import muse_workspace
        return muse_workspace.run_selftest_quick(
            report_dir or None, app_version=APP_VERSION,
            app_root=app_root, source="agent")

    def _count_delete_commands(self, payload: dict[str, Any]) -> int:
        """Conta OGNI delete, anche dentro sequence (ricorsivo)."""
        action = str(payload.get("action", "")).strip().lower()
        if action in DELETE_ACTIONS:
            return 1
        if action in {"key", "key_down", "direct_key"}:
            key = str(payload.get("key", "")).strip().lower()
            code = str(payload.get("code", "")).strip().lower()
            return 1 if key in {"delete", "del"} or code == "delete" else 0
        if action in {"sequence", "macro", "batch"}:
            steps = payload.get("steps", [])
            if isinstance(steps, list):
                return sum(self._count_delete_commands(step)
                           for step in steps if isinstance(step, dict))
        if action == "command":
            return self._count_delete_commands({"action": "macro",
                "steps": payload.get("steps") or []})
        return 0

    def _is_delete_command(self, payload: dict[str, Any]) -> bool:
        return self._count_delete_commands(payload) > 0

    def _gate_requirements(self, action: str,
                           payload: dict[str, Any]) -> set[str]:
        """Gate flag centralizzato per azioni mutanti (ricorsivo)."""
        input_actions = INPUT_ACTIONS | (STREAM_ACTIONS - {"release_all"}) | {
            "semantic_click", "semantic_invoke", "semantic_hover",
            "semantic_expand", "semantic_set_value", "semantic_focus",
            "background_window", "window_action", "alt_tab",
            "move_window_to_monitor", "move_foreground_to_monitor",
            "launch_app", "open_desktop_file", "open_app_path",
            "dismiss_shell", "context_menu", "semantic_context_menu",
            "set_physical_input", "request_physical_input", "decide_physical_input",
        } | DIRECT_ACTIONS
        write_actions = {
            "write_text", "replace_text", "rename_desktop_file",
            "create_desktop_text_file", "apply_patch",
        } | DELETE_ACTIONS
        script_actions = {"run_script", "run_project_command", "start_job"}
        required: set[str] = set()
        if action in input_actions:
            required.add("input")
        if action in write_actions:
            required.add("write")
        if action in script_actions:
            required.add("scripts")
        if action == "clipboard":
            required.add("clipboard")
        if action == "apply_patch" and payload.get("test_command"):
            required.add("scripts")
        if action in {"open_app_path", "open_desktop_file"}:
            candidate = str(payload.get("path") or payload.get("name")
                            or "")
            if Path(candidate).suffix.lower() in SCRIPT_LIKE_SUFFIXES:
                required.add("scripts")
        if action == "media_action":
            preview = bool(payload.get("preview") or payload.get("dry_run")
                           or payload.get("media_action")
                           == "social_export_preview")
            saving = bool(payload.get("preview_id")
                          or payload.get("planned_destination")
                          or payload.get("save_path"))
            if saving and not preview:
                required.add("write")
        if action in {"sequence", "macro", "batch"}:
            steps = payload.get("steps", [])
            if isinstance(steps, list):
                for step in steps:
                    if isinstance(step, dict):
                        required |= self._gate_requirements(
                            str(step.get("action", "")).strip(), step)
        if action in {"command", "macro"} and payload.get("dry_run"):
            return required  # piano senza effetti: nessun gate
        if action == "command":  # gate anticipati per verbo (v63)
            verb = str(payload.get("verb") or "").lower()
            for gate, verbs in (("input", {"launch", "open", "focus", "move", "window", "paste", "launch_type", "snap"}),
                    ("write", {"write", "replace", "undo"}),
                    ("scripts", {"run", "script", "ps", "shell", "powershell", "cmd"})):
                if verb in verbs: required.add(gate)
        return required

    def _require_physical_gate(self, action: str,
                               payload: dict[str, Any]) -> None:
        """Input fisico solo armed+payload esplicito; sequence prevalidata."""
        physical = {"click", "double_click", "mouse_move", "mouse_down",
                    "mouse_up", "scroll", "type", "key_down", "key_up",
                    "context_menu"}
        if action == "key":
            key = str(payload.get("key", "")).strip().lower()
            if key not in {"alt+tab", "alt-tab", "shift+alt+tab",
                           "lalt+tab", "ralt+tab"}:
                self._require_physical(payload, action)
            return
        if action in physical:
            self._require_physical(payload, action)
            return
        if action == "sequence":
            for step in payload.get("steps", []) or []:
                if isinstance(step, dict):
                    merged = {"client_id": payload.get("client_id"),
                              "physical_armed": payload.get("physical_armed"),
                              **step}
                    self._require_physical_gate(
                        str(step.get("action", "")).strip(), merged)

    def _require_action_gate(self, action: str,
                             payload: dict[str, Any]) -> None:
        required = self._gate_requirements(action, payload)
        if "input" in required:
            self._require_input()
        if "write" in required:
            self._require_write()
        if "scripts" in required:
            self._require_scripts()
        if "clipboard" in required:
            self._require_clipboard()

    def _guard_delete_attempts(self, action: str,
                               payload: dict[str, Any]) -> None:
        """Rate-limit delete: ogni delete conta, anche in sequence."""
        count = self._count_delete_commands(payload)
        if not count:
            return
        now = time.monotonic()
        with self.state_lock:
            while (self.delete_attempts
                   and now - self.delete_attempts[0]
                   >= DELETE_BURST_WINDOW_SECONDS):
                self.delete_attempts.popleft()
            for _ in range(count):
                self.delete_attempts.append(now)
            if len(self.delete_attempts) >= DELETE_BURST_LIMIT:
                self.agent_locked = True
                self.audit("delete_burst_agent_locked",
                           {"attempts": len(self.delete_attempts),
                            "delete_count": count})
                raise AgentError(
                    "Dieci comandi elimina in un secondo: agente "
                    "bloccato come protezione. Riavvia il programma "
                    "Python per sbloccarlo.", 423)
            if count > 1:
                self.audit("delete_rate_limited",
                           {"action": action, "delete_count": count})
                raise AgentError(
                    f"Sequenza con {count} comandi elimina bloccata: "
                    "massimo uno ogni 10 secondi, nessuno eseguito",
                    409)
            if now - self.last_delete_at < DELETE_MIN_INTERVAL_SECONDS:
                remaining = DELETE_MIN_INTERVAL_SECONDS - (
                    now - self.last_delete_at)
                self.audit(
                    "delete_rate_limited",
                    {"action": action,
                     "remaining_seconds": round(remaining, 2)})
                raise AgentError(
                    "Comando elimina bloccato: massimo uno ogni "
                    f"10 secondi, riprova tra {remaining:.1f} secondi",
                    409)
            self.last_delete_at = now

    def perform(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Execute an action con lock separati per categoria.

        Comandi lunghi (script/progetto/sequenza/file) stanno sotto
        ``action_lock``; cancel/release/heartbeat/job_status sono fuori
        lock e dismiss/switch/context sotto ``shell_lock``: non restano
        mai in coda dietro un comando lungo. Delete: uno ogni 10 s,
        dieci tentativi in un secondo bloccano l'agente.
        """
        try:
            payload = normalize_payload(payload)
        except ContractError as exc:
            raise AgentError(str(exc), 400, details={
                "kind": "contract_violation",
                "contract_version": CONTRACT_VERSION}) from exc
        action = str(payload.get("action", "")).strip()
        if not action:
            raise AgentError("Missing action")
        try:
            validate_payload(action, payload)
        except ContractError as exc:
            raise AgentError(str(exc), 400, details={
                "kind": "contract_violation",
                "contract_version": CONTRACT_VERSION,
                "action": action}) from exc
        self.note_client_activity(str(payload.get("client_id") or ""), str(payload.get("tab_id") or ""))
        # Input scaduto in coda: mai digitare/cliccare tardi (v40
        # Digita 39,8s). sent_at_ms pagina, finestra 8s.
        if action in INPUT_ACTIONS | STREAM_ACTIONS | DIRECT_ACTIONS:
            sent_at = payload.get("sent_at_ms")
            if isinstance(sent_at, (int, float)) and \
                    time.time() * 1000 - float(sent_at) > 8000:
                raise AgentError(
                    "Input scaduto in coda: non eseguito", 409,
                    details={"kind": "input_expired",
                             "mouse_used": False,
                             "keyboard_used": False})
            command_id = str(payload.get("command_id") or "")
            if command_id:
                now = time.monotonic()
                with self.state_lock:
                    self._seen_input_command_ids = {
                        k: v for k, v in
                        self._seen_input_command_ids.items()
                        if now - v < 60}
                    if command_id in self._seen_input_command_ids:
                        raise AgentError(
                            "Input duplicato (command_id gia' visto): "
                            "non rieseguito", 409,
                            details={"kind": "duplicate_input"})
        if action in INPUT_ACTIONS | STREAM_ACTIONS | DIRECT_ACTIONS:
            lock = self._input_event_lock
        elif action in BYPASS_ACTION_LOCK_ACTIONS or \
                action in READ_ONLY_ACTIONS or \
                action not in MUTATING_ACTIONS:
            lock = self.shell_lock if action in SHELL_LOCK_ACTIONS else None
        else:
            lock = self.action_lock
        if lock is None:
            result = self._perform_guarded(action, payload)
        else:
            with lock:
                result = self._perform_guarded(action, payload)
        # Dedup solo dopo successo: un rifiuto (403) ritentabile.
        if action in INPUT_ACTIONS | STREAM_ACTIONS | DIRECT_ACTIONS:
            command_id = str(payload.get("command_id") or "")
            if command_id:
                with self.state_lock:
                    self._seen_input_command_ids[command_id] = \
                        time.monotonic()
        return result

    def _perform_guarded(self, action: str,
                         payload: dict[str, Any]) -> dict[str, Any]:
        payload = normalize_payload({**payload, "action": action})
        action = str(payload.get("action") or action)
        if self.agent_locked and action not in SAFETY_ACTIONS \
                and action not in READ_ONLY_ACTIONS:
            raise AgentError(
                "Agente bloccato: troppi comandi elimina ravvicinati. "
                "Riavvia il programma Python per sbloccarlo.", 423)
        self._guard_delete_attempts(action, payload)
        self._require_action_gate(action, payload)
        self._require_physical_gate(action, payload)
        # v77-A read-before-act: command/macro lo applicano nel
        # layer comandi (per verbo/passo); qui per le azioni GUI.
        guard_report = None
        if action not in {"command", "macro", "read_snapshot",
                          "zoom", "lens", "zoom_click"}:
            guard_report = self.read_before_act_guard(action, payload)
        transient_click = self._transient_lens_click(action)
        try: result = self._perform_once(payload)
        except Exception:
            if transient_click: self.return_to_previous_view("lens_click_error")
            raise
        # v77-A: ogni azione a punto dichiara il mapping vista ->
        # assoluto globale -> monitor proprietario.
        if action in {"direct_click", "direct_drag", "direct_scroll",
                      "click", "double_click", "mouse_move",
                      "mouse_down", "mouse_up", "scroll",
                      "context_menu", "semantic_click",
                      "semantic_hover"} and isinstance(
                payload.get("x"), int) and isinstance(
                payload.get("y"), int) and isinstance(result, dict):
            inner0 = result.get("result")
            target0 = inner0 if isinstance(inner0, dict) else result
            if "point_mapping" not in target0:
                try:
                    target0["point_mapping"] = self.point_mapping(
                        int(payload["x"]), int(payload["y"]),
                        str(payload.get("monitor")
                            or self.config.monitor))
                except Exception as exc:
                    target0["point_mapping"] = {
                        "error": str(exc), "inside_monitor": False}
        if guard_report is not None and isinstance(result, dict):
            inner = result.get("result")
            if isinstance(inner, dict):
                inner["read_before_act"] = guard_report
            else:
                result["read_before_act"] = guard_report
        if transient_click: result = self._finish_transient_lens_click(result)
        if action in INPUT_ACTIONS | STREAM_ACTIONS | DIRECT_ACTIONS | {
                "semantic_click", "semantic_invoke", "semantic_hover",
                "semantic_expand", "semantic_set_value", "semantic_focus",
                "background_window", "alt_tab", "sequence",
                "launch_app", "open_app_path", "open_desktop_file",
                "move_window_to_monitor", "move_foreground_to_monitor",
                "raise_taskbar", "switch_monitor", "dismiss_shell",
                "context_menu", "semantic_context_menu"}:
            # Niente tree pre-azione servito dopo invoke/clic/Esc:
            # Start/menu appena aperti devono comparire subito.
            self._invalidate_ui_cache()
        if action in INPUT_ACTIONS | STREAM_ACTIONS | DIRECT_ACTIONS:
            self.last_input_at = time.monotonic()
        problems = validate_result(action, result)
        if problems:
            raise AgentError(
                "Violazione contratto risultato: "
                + "; ".join(problems), 500, details={
                    "kind": "contract_violation",
                    "contract_version": CONTRACT_VERSION,
                    "action": action, "problems": problems})
        result = self._normalize_flags(result)
        result["frame_version"] = self.frame_version
        return result

    @classmethod
    def _normalize_flags(cls, value: Any) -> Any:
        """Solo validazione/completamento: MAI riscrivere la semantica.

        ``truncated``/``complete``/``omitted`` esistenti restano come
        dichiarati dal dominio (errori list_dir, job in esecuzione,
        filtro query catalogo non sono troncamenti). I campi mancanti
        vengono derivati; le incoerenze sono dichiarate in
        ``flags_inconsistent``/``flags_expected`` senza sovrascrivere.
        """
        if isinstance(value, list):
            return [cls._normalize_flags(item) for item in value]
        if not isinstance(value, dict):
            return value
        result = {key: cls._normalize_flags(item)
                  for key, item in value.items()}
        total, shown = result.get("total"), result.get("shown")
        expected_omitted = None
        if isinstance(total, (int, float)) and \
                isinstance(shown, (int, float)):
            expected_omitted = max(0, int(total) - int(shown))
            if "omitted" not in result:
                result["omitted"] = expected_omitted
        if "truncated" not in result and expected_omitted is not None:
            result["truncated"] = expected_omitted > 0
        if isinstance(result.get("truncated"), bool):
            if "complete" not in result:
                result["complete"] = not result["truncated"]
            if result["truncated"] and \
                    not str(result.get("truncated_reason") or "").strip():
                result["truncated_reason"] = "limite raggiunto"
            elif not result["truncated"] and \
                    "truncated_reason" not in result:
                result["truncated_reason"] = ""
        inconsistencies = []
        if expected_omitted is not None and \
                isinstance(result.get("omitted"), (int, float)) and \
                int(result["omitted"]) != expected_omitted:
            # omitted può includere errori/filtri: dichiarato, non corretto.
            if "omitted_cap" not in result and \
                    "omitted_reason" not in result and \
                    not result.get("errors"):
                inconsistencies.append("omitted")
        if isinstance(result.get("truncated"), bool) and \
                isinstance(result.get("complete"), bool) and \
                result["truncated"] and result["complete"]:
            inconsistencies.append("complete")
        if inconsistencies:
            result["flags_inconsistent"] = True
            result["flags_expected"] = {
                "omitted": expected_omitted,
                "truncated": (expected_omitted > 0
                              if expected_omitted is not None else None),
            }
            result["flags_inconsistent_fields"] = inconsistencies
        return result

    def _perform_once(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action", "")).strip()
        if not action:
            raise AgentError("Missing action")
        # Sanitizzazione ricorsiva: steps/changes/clipboard/write mai
        # grezzi nell'audit, solo lunghezze dichiarate.
        safe_details = sanitize_audit_value(payload)
        self.audit("action_start", {"action": action, **safe_details})
        try:
            if action == "command":
                result = self.command(payload)
            elif action == "macro":
                result = self.macro(payload)
            elif action == "command_catalog":
                result = self.command_catalog()
            elif action == "direct_click":
                result = self.direct_click(
                    int(payload["x"]), int(payload["y"]),
                    str(payload.get("button") or "left"),
                    bool(payload.get("double")),
                    payload.get("monitor"))
            elif action == "direct_drag":
                result = self.direct_drag(
                    int(payload["x"]), int(payload["y"]),
                    int(payload["x2"]), int(payload["y2"]),
                    str(payload.get("button") or "left"),
                    payload.get("monitor"))
            elif action == "direct_scroll":
                result = self.direct_scroll(
                    int(payload["x"]), int(payload["y"]),
                    int(payload.get("delta_x") or 0),
                    int(payload.get("delta_y") or 0),
                    payload.get("monitor"))
            elif action == "direct_type":
                result = self.direct_type(str(payload.get("text") or ""))
            elif action == "direct_key":
                result = self.direct_key(str(payload.get("key") or ""))
            elif action == "heartbeat":
                result = self.heartbeat(
                    str(payload.get("client_id") or ""))
            elif action == "status":
                result = self.status()
            elif action == "ui_tree":
                result = {"ui": self.ui_tree(force=bool(payload.get("force")), budget_ms=payload.get("budget_ms"))}
            elif action == "read_snapshot":
                snapshot = self.read_snapshot(payload)
                result = {"snapshot": snapshot,
                          "verified": bool(snapshot["verified"]),
                          "readable": bool(snapshot["readable"]),
                          "mouse_used": False, "keyboard_used": False,
                          "input_mode": "read-before-act"}
            elif action in {"zoom", "lens", "zoom_click"}:
                result = self.zoom_lens(payload)
            elif action == "set_physical_input":
                result = self.set_physical_input(bool(payload.get("armed")), int(payload.get("ttl_seconds") or 120), str(payload.get("client_id") or ""), target_identity=payload.get("target_identity"), reason=str(payload.get("reason") or ""))
            elif action == "request_physical_input":
                result = self.request_physical_input(str(payload.get("reason") or ""), target_identity=payload.get("target_identity"), ttl_seconds=int(payload.get("ttl_seconds") or 120), request_ttl_seconds=int(payload.get("request_ttl_seconds") or 120), client_id=str(payload.get("client_id") or ""))
            elif action == "decide_physical_input":
                result = self.decide_physical_input(bool(payload.get("approved")), request_id=str(payload.get("request_id") or ""), client_id=str(payload.get("client_id") or ""))
            elif action == "list_windows":
                windows = self.list_windows()
                if annotate_windows is not None:
                    try:
                        windows = annotate_windows(windows)
                    except Exception:
                        pass
                result = {"windows": windows, "total": len(windows),
                          "shown": len(windows), "mouse_used": False,
                          "keyboard_used": False,
                          "input_mode": "win32-api"}
            elif action == "semantic_select_field":
                result = self.semantic_select_field(payload)
            elif action == "dismiss_shell":
                result = self.dismiss_shell(
                    allow_physical=self._physical_allowed(payload))
            elif action == "context_menu":
                result = self.context_menu(
                    int(payload["x"]), int(payload["y"]),
                    str(payload.get("monitor", self.config.monitor)),
                    allow_physical=self._physical_allowed(payload))
            elif action == "semantic_context_menu":
                result = self.semantic_context_menu(payload)
            elif action == "semantic_click":
                monitor = str(payload.get("monitor", self.config.monitor))
                x = int(payload["x"]); y = int(payload["y"])
                button = str(payload.get("button", "left"))
                # Disarmato+identita': invoke semantico senza validare
                # coordinate fuori vista (mouse non usato).
                try:
                    absolute = self._absolute_point(x, y, monitor)
                except AgentError:
                    if self._physical_allowed(payload) or not any(
                            payload.get(k) for k in (
                                "name", "automation_id", "element_id",
                                "native_handle")):
                        raise
                    absolute = (x, y)
                # Taskbar/Start auto-hide: alza prima, poi clic bounds
                # reali con dwell (primo clic v34 solo tooltip).
                if not self._physical_allowed(payload):
                    if any(payload.get(k) for k in (
                            "name", "automation_id", "element_id",
                            "native_handle")):
                        invoked = self.semantic_invoke(
                            str(payload.get("name", "")),
                            str(payload.get("role", "")),
                            str(payload.get("automation_id", "")),
                            element_id=str(payload.get("element_id", "") or ""),
                            native_handle=int(payload.get("native_handle") or 0),
                            source=str(payload.get("source", "") or ""),
                            expected_bounds=(payload.get("bounds")
                                             if isinstance(payload.get("bounds"), dict)
                                             else None),
                            allow_physical=False)
                        result = {**invoked, "mouse_restored": False,
                                  "semantic_click": {
                                      "name": str(payload.get("name", "")),
                                      "role": str(payload.get("role", "")),
                                      "x": x, "y": y, "button": button,
                                      "absolute_x": absolute[0],
                                      "absolute_y": absolute[1],
                                      "coordinate_click_skipped": True}}
                    else:
                        self._require_physical(payload, action)
                else:
                    taskbar_raise = None
                    if str(payload.get("source", "")) in {"shell", "taskbar"} or \
                            self._is_start_candidate(
                                str(payload.get("name", "")),
                                str(payload.get("automation_id", "")),
                                str(payload.get("source", "") or "")):
                        try:
                            taskbar_raise = self.raise_taskbar(
                                monitor, allow_physical=True)
                        except Exception as exc:
                            taskbar_raise = {
                                "taskbar": "raise_failed",
                                "verified": False,
                                "error": f"{type(exc).__name__}: {exc}"}
                    click_info = self.click(x, y, button, monitor=monitor)
                    result = {
                        "verified": False,
                        "verification": ("clic coordinato inviato; effetto "
                                         "da verificare da scan/stream"),
                        "mouse_used": True,
                        "mouse_restored": bool(
                            click_info.get("mouse_restored")),
                        "user_cursor_before": click_info.get(
                            "user_cursor_before"),
                        "user_cursor_after": click_info.get(
                            "user_cursor_after"),
                        "input_mode": "physical-sendinput",
                        "semantic_click": {
                            "name": str(payload.get("name", "")),
                            "role": str(payload.get("role", "")),
                            "taskbar_raise": taskbar_raise,
                            "x": x, "y": y, "button": button,
                            "absolute_x": absolute[0],
                            "absolute_y": absolute[1],
                            "view_bounds": self._view_bounds(monitor),
                            "crop_applied": self._region_for_monitor(
                                monitor) is not None,
                            "capture_region": self._capture_region_payload(),
                        }
                    }
            elif action == "switch_monitor":
                result = self.switch_monitor(
                    str(payload.get("monitor") or payload.get("value") or ""))
            elif action == "list_monitors":
                result = self.list_monitors_action(
                    refresh=bool(payload.get("refresh", True)))
            elif action == "raise_taskbar":
                result = self.raise_taskbar(
                    str(payload.get("monitor", self.config.monitor)),
                    allow_physical=self._physical_allowed(payload))
            elif action == "move_foreground_to_monitor":
                result = self.move_foreground_to_monitor(
                    str(payload.get("monitor", self.config.monitor))
                )
            elif action == "open_desktop_file":
                result = self.open_desktop_file(
                    str(payload.get("name", "")),
                    str(payload.get("path", "")))
            elif action == "rename_desktop_file":
                result = self.rename_desktop_file(
                    str(payload.get("name", "")),
                    str(payload.get("new_name", "")),
                    str(payload.get("path", "")))
            elif action == "create_desktop_text_file":
                result = self.create_desktop_text_file(
                    str(payload.get("name", "nuovo-file.txt")),
                    str(payload.get("folder", "")))
            elif action == "move_window_to_monitor":
                result = self.move_window_to_monitor(
                    int(payload.get("native_handle") or 0),
                    str(payload.get("monitor", self.config.monitor)),
                    expected_title=str(payload.get("expected_title", "")),
                    expected_process=str(
                        payload.get("expected_process", "")),
                    expected_window_key=str(
                        payload.get("expected_window_key", "")),
                )
            elif action == "launch_app":
                result = self.launch_app(
                    str(payload.get("app", "")),
                    str(payload.get("monitor", self.config.monitor)),
                    verify_timeout_ms=payload.get("verify_timeout_ms"),
                )
            elif action == "run_project_command":
                result = self.run_project_command(
                    str(payload.get("command", "")), str(payload.get("path", ""))
                )
            elif action == "window_action":
                result = self.window_action(
                    int(payload.get("native_handle") or 0),
                    str(payload.get("window_action", "")),
                )
            elif action == "semantic_invoke":
                result = self.semantic_invoke(
                    str(payload.get("name", "")), str(payload.get("role", "")),
                    str(payload.get("automation_id", "")),
                    element_id=str(payload.get("element_id", "") or ""),
                    native_handle=int(payload.get("native_handle") or 0),
                    source=str(payload.get("source", "") or ""),
                    expected_bounds=(payload.get("bounds")
                                     if isinstance(payload.get("bounds"), dict)
                                     else None),
                    expand_only=bool(payload.get("expand_only")),
                    allow_physical=self._physical_allowed(payload),
                    monitor=str(payload.get(
                        "monitor", self.config.monitor)),
                )
            elif action == "semantic_hover":
                result = self.semantic_hover(
                    str(payload.get("name", "")),
                    str(payload.get("role", "")),
                    str(payload.get("automation_id", "")),
                    element_id=str(payload.get("element_id", "") or ""),
                    native_handle=int(payload.get("native_handle") or 0),
                    dwell_ms=int(payload.get("dwell_ms") or 450),
                    x=(int(payload["x"]) if payload.get("x") is not None
                       else None),
                    y=(int(payload["y"]) if payload.get("y") is not None
                       else None),
                    monitor=str(payload.get(
                        "monitor", self.config.monitor)),
                    expand_submenu=bool(payload.get("expand_submenu")),
                    source=str(payload.get("source", "") or ""),
                    expected_bounds=(payload.get("bounds")
                                     if isinstance(payload.get("bounds"), dict)
                                     else None),
                    allow_physical=self._physical_allowed(payload))
            elif action == "semantic_expand":
                result = self.semantic_expand(
                    str(payload.get("name", "")),
                    str(payload.get("role", "")),
                    str(payload.get("automation_id", "")),
                    element_id=str(payload.get("element_id", "") or ""),
                    native_handle=int(payload.get("native_handle") or 0),
                    dwell_ms=int(payload.get("dwell_ms") or 500),
                    source=str(payload.get("source", "") or ""),
                    expected_bounds=(payload.get("bounds")
                                     if isinstance(payload.get("bounds"), dict)
                                     else None),
                    allow_physical=self._physical_allowed(payload),
                    monitor=str(payload.get(
                        "monitor", self.config.monitor)))
            elif action == "semantic_set_value":
                result = self.semantic_set_value(
                    str(payload.get("name", "")), str(payload.get("role", "")),
                    str(payload.get("automation_id", "")),
                    str(payload.get("text", "")),
                    element_id=str(payload.get("element_id", "") or ""),
                    native_handle=int(payload.get("native_handle") or 0),
                    source=str(payload.get("source", "") or ""),
                    expected_bounds=payload.get("bounds")
                    if isinstance(payload.get("bounds"), dict) else None)
                result["type_source"] = str(payload.get("type_source", ""))
                result["text_length"] = len(str(payload.get("text", "")))
                result["text_sha256"] = hashlib.sha256(
                    str(payload.get("text", "")).encode("utf-8")).hexdigest()
            elif action == "semantic_focus":
                result = self.semantic_focus(
                    str(payload.get("name", "")), str(payload.get("role", "")),
                    str(payload.get("automation_id", "")),
                    element_id=str(payload.get("element_id", "") or ""),
                    native_handle=int(payload.get("native_handle") or 0),
                    source=str(payload.get("source", "") or ""),
                    expected_bounds=payload.get("bounds")
                    if isinstance(payload.get("bounds"), dict) else None)
            elif action == "alt_tab":
                result = self.alt_tab(bool(payload.get("reverse")),
                                      allow_physical=self._physical_allowed(payload))
            elif action == "background_window":
                result = self.background_window(
                    int(payload.get("native_handle") or 0),
                    str(payload.get("window_action", "minimize")),
                    expected_title=str(payload.get("expected_title")
                                       or payload.get("title", "")),
                    expected_process=str(
                        payload.get("expected_process")
                        or payload.get("process_name", "")),
                    expected_window_key=str(
                        payload.get("expected_window_key", "")))
            elif action == "virtual_workspace":
                result = self.virtual_workspace()
            elif action == "list_jobs":
                result = self.list_jobs()
            elif action == "cancel_command":
                result = self.cancel_command()
            elif action == "search_text":
                result = self.search_text(
                    str(payload.get("path", "")),
                    str(payload.get("query", "")),
                    regex=bool(payload.get("regex")),
                    case_sensitive=bool(payload.get("case_sensitive")),
                    max_seconds=payload.get("max_seconds",
                                            payload.get("timeout_seconds")),
                    max_results=payload.get("max_results",
                                            payload.get("limit")))
            elif action == "read_many":
                paths = payload.get("paths", [])
                if not isinstance(paths, list):
                    raise AgentError("paths deve essere una lista")
                result = self.read_many(paths, base_path=str(payload.get("base_path", "") or ""))
            elif action == "project_snapshot":
                result = self.project_snapshot(str(payload.get("path", "")))
            elif action == "apply_patch":
                changes = payload.get("changes", [])
                if not isinstance(changes, list):
                    raise AgentError("changes deve essere una lista")
                result = self.apply_patch(
                    changes, str(payload.get("test_command", "")),
                    str(payload.get("test_path", "")),
                )
            elif action == "clipboard":
                result = self.clipboard(
                    str(payload.get("operation", "get")),
                    str(payload.get("text", "")),
                )
                if payload.get("operation") == "set":
                    result["type_source"] = str(
                        payload.get("type_source", ""))
                    result["text_length"] = len(
                        str(payload.get("text", "")))
                    result["text_sha256"] = hashlib.sha256(
                        str(payload.get("text", "")).encode(
                            "utf-8")).hexdigest()
            elif action == "app_catalog":
                result = self.app_catalog(
                    refresh=bool(payload.get("refresh")),
                    query=str(payload.get("query")
                              or payload.get("app_query") or ""))
            elif action == "open_app_path":
                result = self.open_app_path(str(payload.get("path", "")), str(payload.get("uri", "")))
            elif action == "start_job":
                result = self.start_job(
                    str(payload.get("command", "")), str(payload.get("path", "")),
                    str(payload.get("client_request_id", "")))
            elif action == "job_status":
                result = self.job_status(
                    str(payload.get("job_id", "")),
                    int(payload.get("offset") or 0),
                    stdout_offset=(int(payload["stdout_offset"])
                                   if payload.get("stdout_offset")
                                   is not None else None),
                    stderr_offset=(int(payload["stderr_offset"])
                                   if payload.get("stderr_offset")
                                   is not None else None))
            elif action == "cancel_job":
                result = self.cancel_job(str(payload.get("job_id", "")))
            elif action == "capture_region":
                result = self.set_capture_region(payload)
            elif action == "media_action":
                result = self.media_action(payload)
            elif action == "selftest_status":
                # Pulsante Selftest: con generate_quick/quick il
                # server produce subito il report quick terminale
                # (sola cartella report dichiarata, nessun input/
                # chat/app); senza flag resta la sola lettura.
                if payload.get("generate_quick") or \
                        payload.get("quick"):
                    result = self.selftest_quick(
                        str(payload.get("report_dir", "") or ""))
                else:
                    result = self.selftest_status(
                        str(payload.get("report_dir", "") or ""))
            elif action == "audit_catalog":
                result = self.audit_catalog()
            elif action == "audit_start":
                result = self.audit_start(payload)
            elif action == "audit_status":
                result = self.audit_status(
                    str(payload.get("job_id", "") or ""))
            elif action == "audit_cancel":
                result = self.audit_cancel(
                    str(payload.get("job_id", "") or ""))
            elif action == "audit_report":
                result = self.audit_report(
                    str(payload.get("job_id", "") or ""),
                    str(payload.get("format", "json") or "json"))
            elif action == "audio_level":
                result = self.audio_meter.read(force=True) if self.audio_meter else {
                    "supported": False, "available": False, "peak": None,
                    "level_percent": None, "peak_dbfs": None,
                    "device_name": None, "device_id": None,
                    "device": {"name": None, "id": None, "state": None,
                               "state_label": None},
                    "scale": None,
                    "reason": "modulo media assente"}
            elif action == "capabilities":
                result = {"app_version": APP_VERSION, "contract": contract_summary(),
                          "contract_version": CONTRACT_VERSION,
                          "build_hash": BUILD_HASH,
                          "disk_mismatch": disk_mismatch(),
                          "supported_actions": list(SUPPORTED_ACTIONS),
                          "module_errors": MODULE_ERRORS,
                          "capture": self.capture_capabilities(),
                          "media": media_capabilities() if media_capabilities else {},
                          "uia": self.uia_client.status() if self.uia_client else {},
                          "audio": (self.audio_meter.status()
                                    if self.audio_meter else
                                    {"supported": False,
                                     "available": False, "peak": None,
                                     "level_percent": None,
                                     "peak_dbfs": None,
                                     "device_name": None,
                                     "device_id": None, "scale": None,
                                     "reason": "modulo media assente"}),
                          "stream_metrics": self.stream_metrics(),
                          "monitor": self.config.monitor,
                          "restrictions": {
                              "whole_pc": True,
                              "registry_write_blocked": True,
                              "protected_write_dirs": [
                                  "C:\\Windows\\System32",
                                  "C:\\Windows\\SysWOW64",
                                  "C:\\Windows\\WinSxS",
                                  "cartelle sistema critiche"],
                              "system_read_allowed": True},
                          "workspace": self.workspace_service.limits() if self.workspace_service else {}}
                result["input_separation"] = {
                    **self.physical_input_state(),
            **self.direct_state(),
                    "virtual_cursor_overlay": True,
                    "semantic_invoke_mouse_free": True,
                    "semantic_set_value_mouse_free": True,
                    "targeted_window_field_discovery": True,
                    "window_activation_verified": True,
                    "physical_mouse_shared": True,
                    "physical_keyboard_shared": True,
                    "physical_input_default_armed": bool(getattr(self.config, "enable_physical_input_start", False) and self.config.enable_input),
                    "physical_consent_required": not bool(getattr(self.config, "enable_physical_input_start", False)), "physical_consent_no_expiry": True, "physical_disarmable_by_user": True, "physical_consent_dom_visible": True, "physical_consent_guide": "docs/FOR-MUSE.md",
                    "coordinate_click_restores_user_cursor": True,
                    "virtual_hid_driver": False,
                    "virtual_monitor_driver": False,
                    "note": ("START.bat: physical input ARMED with "
                             "no expiry, disarmable; clicks restore "
                             "the user cursor.")}
                result["monitors"] = self.available_monitors()
                result["selected_monitor"] = self.config.monitor
                result["monitor_label"] = self.monitor_label(self.config.monitor)
                result["capture_region"] = self._capture_region_payload()
                result["base_root"] = (str(self.config.roots[0]) if self.config.roots else None) \
                    if self.config.roots else None
                result["gates"] = {
                    "input_enabled": self.config.enable_input,
                    "write_enabled": self.config.enable_write,
                    "scripts_enabled": self.config.enable_scripts,
                    "clipboard_enabled": self.config.enable_clipboard}
                audio_status = result.get("audio") or {}
                media = result.get("media") or {}
                media["audio_meter_available"] = audio_status.get("available")
                media["audio_meter_last_error"] = audio_status.get("last_error")
                media["audio_meter_status"] = audio_status.get("status")
                media["audio_device"] = audio_status.get("device_name")
                result["media"] = media
            elif action == "sequence":
                steps = payload.get("steps", [])
                if not isinstance(steps, list) or not steps or len(steps) > 50:
                    raise AgentError("Sequenza non valida: servono 1-50 passi")
                # Prevalidazione intera prima di eseguire: un passo
                # invalido/annidato a metà non deve lasciare effetti
                # parziali dei passi precedenti già applicati.
                for step in steps:
                    if not isinstance(step, dict):
                        raise AgentError("Passo sequenza non valido")
                    step_action = str(step.get("action", "")).strip()
                    if not step_action or step_action == "sequence":
                        raise AgentError(
                            "Sequenze annidate non consentite"
                            if step_action == "sequence"
                            else "Passo sequenza senza azione")
                    if step_action == "wait":
                        try:
                            int(step.get("ms", 0))
                        except (TypeError, ValueError) as exc:
                            raise AgentError(
                                "wait ms non valido") from exc
                results = []
                cancel_event = threading.Event()
                self._sequence_cancel_event = cancel_event
                cancelled = False
                try:
                    for step in steps:
                        if cancel_event.is_set():
                            cancelled = True
                            break
                        if not isinstance(step, dict):
                            raise AgentError("Passo sequenza non valido")
                        step_action = str(step.get("action", "")).strip()
                        if step_action == "sequence":
                            raise AgentError(
                                "Sequenze annidate non consentite")
                        if step_action == "wait":
                            wait_ms = max(0, min(5000,
                                                 int(step.get("ms", 0))))
                            waited = 0
                            while waited < wait_ms:
                                if cancel_event.wait(
                                        min(0.05,
                                            (wait_ms - waited) / 1000.0)):
                                    cancelled = True
                                    break
                                waited += 50
                            results.append({"wait_ms": wait_ms,
                                            "cancelled": cancelled})
                            if cancelled:
                                break
                        else:
                            merged = {
                                "monitor": payload.get(
                                    "monitor", self.config.monitor),
                                "client_id": payload.get("client_id"),
                                "physical_armed": payload.get("physical_armed"),
                                **step, "action": step_action}
                            step_guard = self.read_before_act_guard(
                                step_action, merged)
                            step_result = self._perform_once(
                                merged).get("result")
                            if step_guard is not None and isinstance(
                                    step_result, dict):
                                step_result["read_before_act"] = step_guard
                            results.append(step_result)
                finally:
                    if self._sequence_cancel_event is cancel_event:
                        self._sequence_cancel_event = None
                omitted = len(steps) - len(results)
                result = {"sequence": results, "steps": len(steps),
                          "cancelled": cancelled,
                          "total": len(steps), "shown": len(results),
                          "omitted": omitted, "omitted_reason":
                          "annullata" if cancelled else "",
                          "cap": 50, "truncated": False,
                          "truncated_reason": "",
                          "complete": not cancelled and omitted == 0,
                          "incomplete_reason":
                          "sequenza annullata" if cancelled else ""}
            elif action == "screenshot":
                monitor = str(payload.get("monitor", self.config.monitor))
                result = {"screen": self.capture_screenshot(monitor)}
            elif action in {"click", "double_click"}:
                x = int(payload["x"])
                y = int(payload["y"])
                button = str(payload.get("button", "left"))
                monitor = str(payload.get("monitor", self.config.monitor))
                mapping = self.point_mapping(x, y, monitor)
                absolute = (mapping["absolute_x"], mapping["absolute_y"])
                click_info = self.click(
                    x,
                    y,
                    button,
                    double=action == "double_click",
                    monitor=monitor,
                )
                time.sleep(0.45)
                result = {
                    **click_info,
                    "clicked": {
                        "x": x,
                        "y": y,
                        "absolute_x": absolute[0],
                        "absolute_y": absolute[1],
                        "view_bounds": self._view_bounds(monitor),
                        "button": button,
                        "double": action == "double_click",
                        "monitor": self.normalize_monitor(monitor),
                        "monitor_number": mapping["monitor_number"],
                        "monitor_label": mapping["monitor_label"],
                        "monitor_bounds": mapping["monitor_bounds"],
                        "point_mapping": mapping,
                    },
                    "point_mapping": mapping,
                    "screen": self.capture_screenshot(monitor),
                }
            elif action == "type":
                text = str(payload.get("text", ""))
                _t0 = time.monotonic()
                type_info = self.type_text(
                    text, payload.get("target_identity"))
                monitor = str(payload.get("monitor", self.config.monitor))
                result = {
                    **type_info,
                    "typed_length": type_info.get("typed_chars", len(text)),
                    "elapsed_ms": round(
                        (time.monotonic() - _t0) * 1000),
                    "complete": True, "keyboard_used": True,
                    "mouse_used": False,
                    "input_mode": "physical-sendinput",
                    "type_source": str(payload.get("type_source", "")),
                    "text_length": len(text),
                    "text_sha256": hashlib.sha256(
                        text.encode("utf-8")).hexdigest(),
                }
            elif action == "key":
                key = str(payload.get("key", ""))
                fg_before = None
                if key.strip().lower() in {"alt+tab", "alt-tab"}:
                    try:
                        fg_before = next(
                            (w for w in self.list_windows()
                             if w.get("foreground")), None)
                    except Exception:
                        fg_before = None
                alt_variant = key.strip().lower() in {
                    "alt+tab", "alt-tab", "shift+alt+tab",
                    "lalt+tab", "ralt+tab"}
                alt_result = None
                if alt_variant:
                    # Dedicato deterministico: switcher fisico dietro
                    # Brave non verificava (v38).
                    alt_result = self.alt_tab(
                        reverse="shift" in key.strip().lower(),
                        allow_physical=self._physical_allowed(payload))
                else:
                    key_info = self.press_key(
                        key, payload.get("target_identity"))
                    time.sleep(0.35)
                monitor = str(payload.get("monitor", self.config.monitor))
                result = {"key": key,
                          "target": (key_info or {}).get("target")
                          if not alt_variant else None,
                          "foreground_before": (key_info or {}).get(
                              "foreground_before") if not alt_variant else None,
                          "abort_reason": (key_info or {}).get(
                              "abort_reason") if not alt_variant else None,
                          "leak_chars": 0,
                          "keyboard_used": not bool(alt_result and not alt_result.get("keyboard_used")),
                          "mouse_used": bool((alt_result or {}).get("mouse_used")),
                          "input_mode": "physical-sendinput",
                          "screen": self.capture_screenshot(monitor)}
                if alt_result:
                    result.update(alt_result)
                    result["input_mode"] = alt_result.get(
                        "method", "win32-foreground")
                if fg_before is not None or key.strip().lower() in {
                        "alt+tab", "alt-tab"}:
                    fg_after = None
                    try:
                        fg_after = next(
                            (w for w in self.list_windows()
                             if w.get("foreground")), None)
                    except Exception:
                        fg_after = None
                    result["foreground_before"] = fg_before
                    result["foreground_after"] = fg_after
                    result["verified"] = bool(
                        (alt_result or {}).get("verified") or
                        (fg_before and fg_after and
                         fg_before.get("native_handle") !=
                         fg_after.get("native_handle")))
                    result["note"] = (
                        "Alt+Tab verificato dal cambio foreground"
                        if result["verified"] else
                        "Alt+Tab inviato ma cambio foreground non "
                        "verificato (overlay/switcher possibile)")
            elif action == "mouse_move":
                monitor = str(payload.get("monitor", self.config.monitor))
                absolute = self._absolute_point(
                    int(payload["x"]), int(payload["y"]), monitor)
                move_info = self.mouse_move(
                    int(payload["x"]), int(payload["y"]), monitor)
                result = {**move_info, "moved": {"x": int(payload["x"]),
                                    "y": int(payload["y"]),
                                    "absolute_x": absolute[0],
                                    "absolute_y": absolute[1]}}
            elif action in {"mouse_down", "mouse_up"}:
                monitor = str(payload.get("monitor", self.config.monitor))
                button = str(payload.get("button", "left"))
                button_info = self.mouse_button(
                    button,
                    down=action == "mouse_down",
                    x=int(payload["x"]),
                    y=int(payload["y"]),
                    monitor=monitor,
                )
                result = {
                    **button_info,
                    "button": button,
                    "down": action == "mouse_down",
                    "x": int(payload["x"]),
                    "y": int(payload["y"]),
                    "monitor": self.normalize_monitor(monitor),
                }
            elif action == "scroll":
                monitor = str(payload.get("monitor", self.config.monitor))
                scroll_info = self.scroll(
                    int(payload.get("delta_x", 0)),
                    int(payload.get("delta_y", 0)),
                    int(payload["x"]),
                    int(payload["y"]),
                    monitor,
                )
                result = {**scroll_info, "scrolled": True}
            elif action in {"key_down", "key_up"}:
                normalized = self.key_button(
                    str(payload.get("key", "")),
                    str(payload.get("code", "")),
                    down=action == "key_down",
                    target_identity=payload.get("target_identity"),
                )
                result = {"key": normalized, "down": action == "key_down",
                          "target": payload.get("target_identity"),
                          "mouse_used": False, "keyboard_used": True,
                          "input_mode": "physical-sendinput",
                          "physical_armed": True}
            elif action == "release_all":
                result = self.release_all_input()
            elif action == "list_dir":
                result = self.list_dir(str(payload.get("path", "")))
            elif action == "read_text":
                result = self.read_text(str(payload.get("path", "")))
            elif action == "write_text":
                result = self.write_text(
                    str(payload.get("path", "")),
                    str(payload.get("text", "")),
                    expected_sha256=(
                        str(payload["expected_sha256"])
                        if payload.get("expected_sha256")
                        else None
                    ),
                    create_parent=bool(payload.get("create_parent", False)),
                    confirmation_token=str(
                        payload.get("confirmation_token", "") or ""),
                )
            elif action == "replace_text":
                result = self.replace_text(
                    str(payload.get("path", "")),
                    str(payload.get("old_text", "")),
                    str(payload.get("new_text", "")),
                    expected_sha256=(
                        str(payload["expected_sha256"])
                        if payload.get("expected_sha256") else None),
                    confirmation_token=str(
                        payload.get("confirmation_token", "") or ""),
                )
            elif action in DELETE_ACTIONS:
                result = self.delete_file(str(payload.get("path", "")))
            elif action == "git_status":
                result = self.git_status(str(payload.get("path", "")))
            elif action == "run_script":
                args = payload.get("args", [])
                if not isinstance(args, list):
                    raise AgentError("args deve essere una lista")
                result = self.run_script(
                    str(payload.get("path", "")), args,
                    text=str(payload.get("text", "") or ""),
                    language=str(payload.get("language", "") or ""))
            else:
                raise AgentError(f"Unknown action: {action}")
        except Exception as exc:
            self.audit("action_error", {"action": action, "error": str(exc)})
            raise
        self.audit("action_ok", {"action": action})
        return {"ok": True, "action": action, "result": result}


def _load_page_html() -> str:
    """Load the control page from page.html beside agent.py (modular UI)."""
    page_path = Path(__file__).resolve().parent / "page.html"
    try:
        return page_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(f"page.html mancante accanto ad agent.py: {page_path}") from exc


INDEX_HTML = _load_page_html()
import hashlib as _hashlib


def _compute_build_hash() -> str:
    """Hash di TUTTI i sorgenti serviti/caricati (pagina + moduli).

    Solo page.html nascondeva un'installazione mista: pagina nuova
    servita da processo/moduli vecchi (FAIL context_menu v38).
    """
    base = Path(__file__).resolve().parent
    digest = _hashlib.sha256()
    names = sorted(
        [path.name for path in base.glob("muse_*.py")]
        + ["agent.py", "page.html", "muse_uia_worker.ps1"])
    for name in names:
        digest.update(name.encode("utf-8"))
        try:
            digest.update((base / name).read_bytes())
        except OSError:
            digest.update(b"<missing>")
    return digest.hexdigest()[:16]


BUILD_HASH = _compute_build_hash()
_DISK_HASH_CACHE = {"at": 0.0, "value": BUILD_HASH}


def disk_build_hash() -> str:
    now = time.monotonic()
    if now - _DISK_HASH_CACHE["at"] > 5.0:
        _DISK_HASH_CACHE["value"] = _compute_build_hash()
        _DISK_HASH_CACHE["at"] = now
    return str(_DISK_HASH_CACHE["value"])


def disk_mismatch() -> bool:
    """File su disco diversi dal processo: riavvio richiesto."""
    return disk_build_hash() != BUILD_HASH


def _current_index_html() -> str:
    # Niente hot-reload in release: pagina e codice atomici per
    # processo. Estrarre sopra un agente vivo non deve servire la
    # pagina nuova con dispatch vecchi; status dichiara mismatch.
    return INDEX_HTML


def make_handler(agent: LocalAgent):
    class Handler(BaseHTTPRequestHandler):
        server_version = "MuseControl/1.0"
        timeout = 60  # niente thread appesi su connessioni lente/morte

        def log_message(self, format: str, *args: Any) -> None:
            # Mai il token nel log: la request line di bootstrap
            # (/?token=...) finiva in chiaro su stderr.
            message = format % args
            message = re.sub(r"(?i)(token=)[^&\s\"']+",
                             r"\1[redacted]", message)
            sys.stderr.write(
                "%s - %s\n" % (self.address_string(), message)
            )

        def _send(
            self,
            status: int,
            body: bytes,
            content_type: str,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' blob: data:; "
                "style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                "connect-src 'self'; frame-ancestors 'none'",
            )
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            self._send(
                status,
                json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8"),
                "application/json; charset=utf-8",
            )

        def _canonical_url(self, path: str = "/") -> str:
            return canonical_url(agent.config, path)

        def _recovery_details(self, reason: str) -> dict[str, Any]:
            return recovery_details(agent.config, reason)

        def _send_recovery_json(self, status: int, message: str,
                                reason: str) -> None:
            self._send_json(status, error_payload(
                message, status, self._recovery_details(reason)))

        def _validate_host_origin(self) -> bool:
            def parse_authority(value: str):
                parsed = urllib.parse.urlsplit("//" + value)
                try:
                    port = parsed.port
                except ValueError:
                    return None, None
                if parsed.username or parsed.password or parsed.path \
                        or parsed.query or parsed.fragment:
                    return None, None
                return parsed.hostname, port

            host_header = self.headers.get("Host", "")
            hostname, port = parse_authority(host_header.strip())
            if hostname not in {"127.0.0.1", "localhost", "::1"}:
                self._send_recovery_json(403, "Host not allowed: "
                    "open the canonical loopback address", "bad_host")
                return False
            if port not in {None, agent.config.port}:
                self._send_recovery_json(403, "Host port not allowed: "
                    "open the canonical address", "bad_host_port")
                return False
            # v75: localhost/::1 navigation -> canonical 127.0.0.1
            # (where the session cookie lives); APIs keep 403.
            if (self.command == "GET" and hostname != agent.config.host
                    and agent.config.host == "127.0.0.1"):
                pp = urllib.parse.urlsplit(self.path)
                if pp.path in {"/", "/login", "/recovery", "/bootstrap"}:
                    target = self._canonical_url(pp.path + (
                        "?" + pp.query if pp.query else ""))
                    self._send(303, b"", "text/plain; charset=utf-8",
                               {"Location": target})
                    return False
            origin = self.headers.get("Origin")
            if origin:
                parsed_origin = urllib.parse.urlsplit(origin.strip())
                try:
                    origin_port = parsed_origin.port
                except ValueError:
                    origin_port = -1
                if parsed_origin.scheme != "http" \
                        or parsed_origin.username \
                        or parsed_origin.password \
                        or parsed_origin.path not in {"", "/"} \
                        or parsed_origin.query or parsed_origin.fragment \
                        or parsed_origin.hostname not in {
                            "127.0.0.1", "localhost", "::1"}:
                    self._send_recovery_json(403, "Origin not allowed: "
                        "open the canonical address", "bad_origin")
                    return False
                if origin_port != agent.config.port:
                    self._send_recovery_json(403, "Origin port not "
                        "allowed: open the canonical address",
                        "bad_origin_port")
                    return False
            return True

        @staticmethod
        def _token_matches(value: str | None) -> bool:
            return token_matches(value, str(agent.config.token))

        def _auth_state(self) -> str:
            return auth_state(self.headers,
                              str(agent.config.token))

        def _is_authenticated(self) -> bool:
            return self._auth_state() == "authenticated"

        def _read_body(self, limit: int) -> bytes | None:
            """Body con Content-Length validato, letto dopo l'auth.

            Prima: body letto prima dell'autenticazione (50 MB da
            chiunque), Content-Length negativo = read(-1) fino a EOF
            senza tetto, non numerico = eccezione non gestita.
            """
            if self.headers.get("Transfer-Encoding"):
                self._send_json(411, error_payload(
                    "Transfer-Encoding non supportato: serve "
                    "Content-Length", 411))
                return None
            lengths = self.headers.get_all("Content-Length") or []
            if len(lengths) > 1:
                self._send_json(400, error_payload(
                    "Content-Length duplicato", 400))
                return None
            try:
                length = int(lengths[0].strip()) if lengths else 0
            except (ValueError, AttributeError):
                self._send_json(400, error_payload(
                    "Content-Length non valido", 400))
                return None
            if length < 0:
                self._send_json(400, error_payload(
                    "Content-Length negativo", 400))
                return None
            if length > limit:
                self._send_json(413, error_payload(
                    "Richiesta troppo grande", 413))
                return None
            chunks: list[bytes] = []
            remaining = length
            while remaining > 0:
                chunk = self.rfile.read(min(remaining, 1 << 20))
                if not chunk:
                    self._send_json(400, error_payload(
                        "Body incompleto", 400))
                    return None
                chunks.append(chunk)
                remaining -= len(chunk)
            return b"".join(chunks)

        def _require_auth(self) -> bool:
            state = self._auth_state()
            if state == "authenticated":
                return True
            self._send_recovery_json(
                401, "Not authenticated: reconnect the browser "
                "session (see recovery_steps)", state)
            return False

        def _session_cookie_header(self) -> str:
            return session_cookie_header(str(agent.config.token))

        def _clear_cookie_header(self) -> str:
            return clear_cookie_header()

        def _send_recovery_page(self, reason: str,
                                clear_cookie: bool = False) -> None:
            headers = ({"Set-Cookie": self._clear_cookie_header()}
                       if clear_cookie else None)
            body = recovery_html(reason, self._canonical_url("/"))
            self._send(401, body.encode("utf-8"),
                       "text/html; charset=utf-8", headers)

        def _set_session_and_redirect(self) -> None:
            self._send(303, b"", "text/plain; charset=utf-8",
                       {"Location": "/",
                        "Set-Cookie": self._session_cookie_header()})

        def do_GET(self) -> None:  # noqa: N802
            if not self._validate_host_origin():
                return
            parsed = urllib.parse.urlsplit(self.path)
            query = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/api/health":
                # v75 liveness: agent down vs session lost.
                self._send_json(200, {
                    "ok": True, "app": APP_NAME,
                    "app_version": APP_VERSION,
                    "auth_required": True,
                    "canonical_url": self._canonical_url("/"),
                    "recovery_url": self._canonical_url("/recovery")})
                return
            if parsed.path in {"/", "/bootstrap", "/login", "/recovery"}:
                token_values = [v.strip() for v in
                                query.get("token", []) if v.strip()]
                # Any matching duplicated token wins (v75).
                if any(self._token_matches(v) for v in token_values):
                    self._set_session_and_redirect()
                    return
                state = self._auth_state()
                if state == "authenticated":
                    if parsed.path != "/" or token_values:
                        self._set_session_and_redirect()
                        return
                    # Renew the 30-day session on every visit.
                    self._send(200, _current_index_html().encode("utf-8"),
                               "text/html; charset=utf-8",
                               {"Set-Cookie": self._session_cookie_header()})
                    return
                reason = page_recovery_reason(
                    parsed.path, query, state, bool(token_values))
                self._send_recovery_page(
                    reason, clear_cookie=(state == "stale_session"))
                return
            if parsed.path == "/api/status":
                if not self._require_auth():
                    return
                agent.note_client_activity(
                    query.get("client_id", [""])[0],
                    query.get("tab_id", [""])[0])
                self._send_json(200, agent.status())
                return
            if parsed.path == "/api/screen-info":
                if not self._require_auth():
                    return
                agent.note_client_activity()
                try:
                    monitor = query.get("monitor", [agent.config.monitor])[0]
                    info = agent.screen_info(monitor, force_fresh=query.get("force", ["0"])[0] in {"1", "true", "yes"})
                except Exception as exc:
                    status = exc.status if isinstance(exc, AgentError) else 500
                    self._send_json(status, error_payload(str(exc), status))
                    return
                self._send_json(200, {"ok": True, "screen": info})
                return
            if parsed.path == "/api/state":
                if not self._require_auth():
                    return
                agent.note_client_activity(
                    query.get("client_id", [""])[0],
                    query.get("tab_id", [""])[0])
                self._send_json(200, {"ok": True, "state": agent.fast_state()})
                return
            if parsed.path == "/api/download":
                if not self._require_auth():
                    return
                agent.note_client_activity()
                query = urllib.parse.parse_qs(parsed.query)
                raw_path = query.get("path", [""])[0]
                try:
                    path, data = agent.download_file(raw_path)
                except Exception as exc:
                    status_code = getattr(exc, "status", 400)
                    self._send_json(
                        status_code,
                        error_payload(str(exc), status_code,
                                      getattr(exc, "details", None)))
                    return
                meta = agent._path_meta(raw_path, path)
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                # filename* RFC 5987: virgolette/newline nel nome
                # (POSIX) non iniettano header.
                self.send_header(
                    "Content-Disposition",
                    "attachment; filename*=UTF-8''"
                    + urllib.parse.quote(path.name, safe=""),
                )
                self.send_header(
                    "X-Path-Absolute",
                    urllib.parse.quote(meta["path_absolute"]))
                self.send_header("X-Resolved-From",
                                 str(meta["resolved_from"]))
                if meta.get("base_root"):
                    self.send_header(
                        "X-Base-Root",
                        urllib.parse.quote(str(meta["base_root"])))
                self.end_headers()
                self.wfile.write(data)
                return
            if parsed.path == "/api/ui-tree":
                if not self._require_auth():
                    return
                agent.note_client_activity()
                self._send_json(200, {"ok": True, "ui": agent.ui_tree(force=query.get("force",["0"])[0]=="1", budget_ms=int(query.get("budget_ms",["0"])[0] or 0) or None)})
                return
            if parsed.path == "/api/stream.mjpg":
                if not self._require_auth():
                    return
                agent.note_client_activity(
                    query.get("client_id", [""])[0],
                    query.get("tab_id", [""])[0])
                # Shared screen: stream follows server monitor even
                # if a stale tab asks for its old saved monitor.
                monitor = agent.config.monitor
                try:
                    data, info = agent.capture_frame(monitor)
                except Exception as exc:
                    status = exc.status if isinstance(exc, AgentError) else 500
                    self._send_json(status, error_payload(str(exc), status))
                    return
                self.send_response(200)
                self.send_header(
                    "Content-Type",
                    "multipart/x-mixed-replace; boundary=musecontrolframe",
                )
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Screen-Width", str(info["width"]))
                self.send_header("X-Screen-Height", str(info["height"]))
                self.end_headers()
                try:
                    self.connection.settimeout(None)
                except OSError:
                    pass
                try:
                    next_deadline = time.monotonic()
                    while True:
                        # wfile non e' bufferizzato: una write = una
                        # send. Header multipart in una sola write,
                        # poi il JPEG (zero copie extra) e il trailer.
                        self.wfile.write(
                            b"--musecontrolframe\r\n"
                            b"Content-Type: image/jpeg\r\n"
                            b"Content-Length: "
                            + str(len(data)).encode("ascii")
                            + b"\r\n\r\n")
                        self.wfile.write(data)
                        self.wfile.write(b"\r\n")
                        interval = (0.20 if info.get("capture_mode") == "fallback"
                                    else FRAME_INTERVAL_SECONDS)
                        next_deadline += interval
                        delay = next_deadline - time.monotonic()
                        if delay > 0:
                            time.sleep(delay)
                        else:
                            next_deadline = time.monotonic()
                        # Monitor può cambiare da switch_monitor: stream segue.
                        monitor = agent.config.monitor
                        data, info = agent.capture_frame(monitor)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return
                return
            self._send_recovery_json(
                404, "Not found: open the canonical address or "
                "/recovery", "not_found")

        def _method_not_allowed(self) -> None:
            self._send_json(405, error_payload(
                "Metodo non consentito", 405))

        do_HEAD = _method_not_allowed  # noqa: N815
        do_PUT = _method_not_allowed  # noqa: N815
        do_DELETE = _method_not_allowed  # noqa: N815
        do_OPTIONS = _method_not_allowed  # noqa: N815
        do_PATCH = _method_not_allowed  # noqa: N815

        def do_POST(self) -> None:  # noqa: N802
            if not self._validate_host_origin():
                return
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path == "/login":
                raw = self._read_body(16_384)
                if raw is None:
                    return
                form = urllib.parse.parse_qs(
                    raw.decode("utf-8", errors="replace"))
                candidate = submitted_token_candidate(
                    form.get("token", [""])[0] or "")
                if self._token_matches(candidate):
                    self._set_session_and_redirect()
                elif self._is_authenticated():
                    # A bad paste must not destroy a live session.
                    self._set_session_and_redirect()
                else:
                    self._send_recovery_page(
                        "bad_token",
                        clear_cookie=(
                            self._auth_state() == "stale_session"))
                return
            if parsed.path == "/api/upload":
                # Auth e header azione PRIMA di leggere fino a 50 MB.
                if not self._require_auth():
                    return
                if self.headers.get("X-Muse-Control-Action") != "1":
                    self._send_json(403, error_payload(
                        "Header azione mancante", 403))
                    return
                raw = self._read_body(50_000_000)
                if raw is None:
                    return
                agent.note_client_activity()
                query = urllib.parse.parse_qs(parsed.query)
                try:
                    result = agent.upload_file(
                        query.get("path", [""])[0], raw)
                except Exception as exc:
                    status_code = getattr(exc, "status", 400)
                    self._send_json(
                        status_code,
                        error_payload(str(exc), status_code,
                                      getattr(exc, "details", None)))
                    return
                self._send_json(200, {"ok": True, "result": result})
                return
            if parsed.path != "/api/action":
                self._send_recovery_json(
                    404, "Not found: open the canonical address or "
                    "/recovery", "not_found")
                return
            if not self._require_auth():
                return
            if self.headers.get("X-Muse-Control-Action") != "1":
                self._send_json(403, error_payload(
                    "Header azione mancante", 403))
                return
            raw = self._read_body(MAX_BODY_BYTES)
            if raw is None:
                return
            payload: dict[str, Any] = {}
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
                if not isinstance(payload, dict):
                    raise AgentError("JSON non valido")
                result = agent.perform(payload)
                self._send_json(200, result)
            except AgentError as exc:
                self._send_json(
                    exc.status,
                    error_payload(str(exc), exc.status, exc.details))
            except Exception as exc:
                traceback.print_exc()
                action_name = str(payload.get("action", "")) \
                    if isinstance(payload, dict) else ""
                self._send_json(500, error_payload(
                    f"{action_name}: {exc}" if action_name else str(exc),
                    500, {"action": action_name or None,
                          "exception": type(exc).__name__}))

    return Handler


def parse_args(argv: list[str] | None = None) -> Config:
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--host", default="127.0.0.1", help="Loopback only")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--root",
        action="append",
        default=[],
        help="Folder allowed for file actions; repeatable",
    )
    parser.add_argument("--enable-input", action="store_true")
    parser.add_argument("--enable-physical-input-start", action="store_true",
        help="Physical input ARMED at startup, no expiry, disarmable")
    parser.add_argument("--enable-scripts", action="store_true")
    parser.add_argument("--enable-write", action="store_true")
    parser.add_argument("--enable-clipboard", action="store_true")
    parser.add_argument(
        "--monitor",
        default="all",
        help="Initial view: all/mosaic (default, tutti gli schermi), "
             "1, 2 or primary",
    )
    parser.add_argument(
        "--open-browser",
        action="store_true",
        help="Open the local page in the browser automatically",
    )
    parser.add_argument(
        "--runtime-dir",
        default=str(Path(__file__).resolve().parent.parent / "runtime"),
    )
    args = parser.parse_args(argv)
    if args.host not in {"127.0.0.1", "localhost", "::1"}:
        parser.error("--host deve essere un indirizzo loopback")
    if not (1 <= args.port <= 65535):
        parser.error("--port non valida")
    try:
        monitor = LocalAgent._normalize_monitor_value(args.monitor)
    except AgentError:
        parser.error(
            "--monitor non valido: usa 1-16, primary oppure all/mosaic")
        monitor = "all"  # pragma: no cover - parser.error esce
    return Config(
        host=args.host,
        port=args.port,
        roots=[Path(root) for root in args.root],
        enable_input=args.enable_input,
        enable_physical_input_start=args.enable_physical_input_start and args.enable_input,
        enable_scripts=args.enable_scripts,
        enable_write=args.enable_write,
        enable_clipboard=args.enable_clipboard,
        monitor=monitor,
        open_browser=args.open_browser,
        runtime_dir=Path(args.runtime_dir).expanduser(),  # relativo: base root in __init__
    )


class _LoopbackServer(ThreadingHTTPServer):
    daemon_threads = True
    # Linux: SO_REUSEADDR evita TIME_WAIT al riavvio rapido (il
    # secondo bind su porta attiva fallisce comunque). Windows:
    # SO_REUSEADDR permetterebbe il co-bind con un agente vecchio,
    # quindi esclusivo esplicito.
    allow_reuse_address = sys.platform != "win32"

    def server_bind(self) -> None:
        if sys.platform == "win32":
            import socket as _socket
            exclusive = getattr(_socket, "SO_EXCLUSIVEADDRUSE", None)
            if exclusive is not None:
                self.socket.setsockopt(
                    _socket.SOL_SOCKET, exclusive, 1)
        super().server_bind()


class _LoopbackServerV6(_LoopbackServer):
    # --host ::1 era accettato da parse_args ma ThreadingHTTPServer
    # è AF_INET: il bind esplodeva all'avvio.
    import socket as _socket
    address_family = _socket.AF_INET6


def make_server(config: Config, agent: LocalAgent) -> ThreadingHTTPServer:
    server_class = _LoopbackServerV6 if config.host == "::1" \
        else _LoopbackServer
    return server_class((config.host, config.port), make_handler(agent))


def main(argv: list[str] | None = None) -> int:
    config = parse_args(argv)
    agent = LocalAgent(config)
    try:
        server = make_server(config, agent)
    except OSError as exc:
        if exc.errno in (48, 98, 10048) or "already in use" in str(exc).lower():
            # v75: START rerun reopens control, never dies on port.
            return _reopen_existing_agent(config, agent)
        raise
    host_for_url = "[::1]" if config.host == "::1" else config.host
    bootstrap = (
        f"http://{host_for_url}:{config.port}/?token="
        f"{urllib.parse.quote(agent.config.token)}"
    )
    print(f"{APP_NAME} {APP_VERSION} (build {BUILD_HASH}) running at http://{host_for_url}:{config.port}/",
          flush=True)
    print("Open this address once in your local browser:", flush=True)
    print(bootstrap, flush=True)
    print(
        "Input: "
        + ("ATTIVO" if config.enable_input else "disabilitato")
        + " | Script: "
        + ("ATTIVI" if config.enable_scripts else "disabilitati")
        + " | Scrittura: "
        + ("ATTIVA" if config.enable_write else "disabilitata"),
        flush=True,
    )
    print("Ambito: PC intero (registro e System32 protetti in scrittura)", flush=True)
    print("Drive:", flush=True)
    for root in agent.config.roots:
        print(f"  {root}", flush=True)
    if config.open_browser:
        def _open_or_print() -> None:
            if not open_local_page(bootstrap):
                print("Browser did not open: open this address:",
                      bootstrap, flush=True)
        threading.Timer(0.8, _open_or_print).start()
    agent.audit(
        "agent_start",
        {
            "port": config.port,
            "input_enabled": config.enable_input,
            "scripts_enabled": config.enable_scripts,
            "write_enabled": config.enable_write,
            "roots": [str(root) for root in agent.config.roots],
        },
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nArresto richiesto.")
    finally:
        try:
            agent.release_all_input()
        except Exception:
            pass
        try:
            agent.close_services()
        except Exception:
            pass
        agent.audit("agent_stop", {})
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
