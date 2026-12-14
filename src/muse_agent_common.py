"""Shared constants, configuration and helpers for MUSE//CONTROL.

Extracted from agent.py in v37 so LocalAgent behaviour can live in
focused mixin modules without circular imports. agent.py re-exports
these names for compatibility with existing tests and callers.
"""

from collections import OrderedDict, deque
import base64
import ctypes
import getpass
import hashlib
import heapq
import hmac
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
import urllib.parse
from dataclasses import dataclass, field
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from muse_ps_registry import record_powershell_payload

CaptureService = Region = CaptureError = list_monitors = None  # type: ignore
FrameMetrics = engine_label = None  # type: ignore
UIAClient = UIAError = Workspace = WorkspaceError = None  # type: ignore
annotate_windows = None  # type: ignore
compact_output = AudioMeter = MediaError = None  # type: ignore
parse_git_status_porcelain = path_policy = git_diagnosis = None  # type: ignore
registry_modification_reason = registry_reason_in_file = None  # type: ignore
resolve_tool_executable = None  # type: ignore
media_action = media_capabilities = None  # type: ignore
MODULE_ERRORS: dict[str, str] = {}
for _mod_name, _names in (
    ("muse_capture", ("CaptureService", "Region", "CaptureError",
                       "FrameMetrics", "engine_label", "list_monitors")),
    ("muse_uia", ("UIAClient", "UIAError", "annotate_windows")),
    ("muse_workspace", ("Workspace", "WorkspaceError", "compact_output",
                         "parse_git_status_porcelain", "path_policy", "git_diagnosis",
                         "registry_modification_reason",
                         "registry_reason_in_file",
                         "resolve_tool_executable")),
    ("muse_media", ("AudioMeter", "MediaError", "media_action",
                     "media_capabilities")),
):
    try:
        _mod = __import__(_mod_name)
        for _name in _names:
            globals()[_name] = getattr(_mod, _name)
    except Exception as _exc:  # un modulo rotto non uccide gli altri
        MODULE_ERRORS[_mod_name] = f"{type(_exc).__name__}: {_exc}"
        print(f"WARNING module {_mod_name} not loaded: {_exc}",
              file=sys.stderr)


APP_NAME = "MUSE//CONTROL"
APP_VERSION = "v80"
DEFAULT_PORT = 47831
MAX_BODY_BYTES = 1_000_000
MAX_TEXT_BYTES = 200_000
MAX_OUTPUT_CHARS = 100_000
INPUT_ACTIONS = {"click", "double_click", "type", "key"}
# v59 percorso primario invisibile: hit-test UIA/Win32 +
# pattern/PostMessage, mai SendInput/cursore utente.
DIRECT_ACTIONS = {"direct_click", "direct_drag", "direct_scroll",
                  "direct_type", "direct_key"}
STREAM_ACTIONS = {
    "mouse_move",
    "mouse_down",
    "mouse_up",
    "scroll",
    "key_down",
    "key_up",
    "release_all",
}
MUTATING_ACTIONS = INPUT_ACTIONS | STREAM_ACTIONS | DIRECT_ACTIONS | {
    "write_text",
    "replace_text",
    "run_script",
    "delete", "delete_file", "remove", "remove_file", "trash", "trash_file",
    "command", "macro", "command_catalog", "zoom_click", "semantic_click", "semantic_hover", "semantic_expand", "semantic_set_value", "semantic_focus", "background_window", "alt_tab", "virtual_workspace", "sequence", "move_foreground_to_monitor", "raise_taskbar", "open_desktop_file", "rename_desktop_file", "create_desktop_text_file", "move_window_to_monitor", "launch_app", "run_project_command", "window_action", "semantic_invoke", "cancel_command", "search_text", "read_many", "project_snapshot", "apply_patch", "clipboard", "app_catalog", "open_app_path", "start_job", "job_status", "cancel_job", "capture_region", "media_action", "audio_level", "capabilities", "switch_monitor", "list_monitors", "dismiss_shell", "context_menu", "set_physical_input", "request_physical_input", "decide_physical_input", "semantic_context_menu",
}
DELETE_MIN_INTERVAL_SECONDS = 10.0
DELETE_BURST_LIMIT = 10
DELETE_BURST_WINDOW_SECONDS = 1.0
DELETE_ACTIONS = {
    "delete", "delete_file", "remove", "remove_file", "trash", "trash_file",
}
FRAME_MAX_WIDTH = 1600
FRAME_JPEG_QUALITY = 72
FRAME_INTERVAL_SECONDS = 0.04
# Azioni che NON devono restare in coda dietro un comando lungo
# (run_script/progetto/sequenza): lock dedicati o nessun lock.
BYPASS_ACTION_LOCK_ACTIONS = {
    "cancel_command", "cancel_job", "audit_status", "audit_cancel",
    "audit_report", "audit_catalog", "selftest_status", "release_all", "dismiss_shell",
    "switch_monitor", "context_menu", "job_status", "list_jobs", "heartbeat",
    "raise_taskbar", "set_physical_input", "request_physical_input", "decide_physical_input",
    "status", "list_monitors", "audio_level",
}
SHELL_LOCK_ACTIONS = {"dismiss_shell", "switch_monitor",
                      "context_menu", "raise_taskbar"}
READ_ONLY_ACTIONS = {
    "status", "ui_tree", "screenshot", "list_dir", "read_text",
    "git_status", "search_text", "read_many", "project_snapshot",
    "app_catalog", "job_status", "list_jobs", "capabilities", "list_monitors",
    "audio_level", "heartbeat", "capture_region", "ui_tree",
    "screenshot", "semantic_select_field", "list_windows", "selftest_status",
    "audit_start", "audit_status", "audit_cancel", "audit_report",
    "audit_catalog", "command_catalog", "read_snapshot", "zoom", "lens",
}
SAFETY_ACTIONS = {"cancel_command", "cancel_job", "release_all",
                  "heartbeat", "set_physical_input", "decide_physical_input"}
#: Azioni dichiarate a pagina/client (supported_actions in status e
#: capabilities): la pagina attiva semantic_hover solo se dichiarato,
#: altrimenti usa il fallback mouse_move+dwell.
SUPPORTED_ACTIONS = sorted(
    MUTATING_ACTIONS | READ_ONLY_ACTIONS | INPUT_ACTIONS
    | STREAM_ACTIONS | DELETE_ACTIONS | {
        "heartbeat", "status", "ui_tree", "screenshot", "list_dir",
        "read_text", "write_text", "replace_text", "git_status",
        "run_script", "click"})
STALE_INPUT_SECONDS = 30.0
APP_CATALOG_TTL_SECONDS = 300.0
SCRIPT_LIKE_SUFFIXES = {
    ".bat", ".cmd", ".url", ".msc", ".appref-ms", ".ps1", ".psm1",
    ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".hta", ".scr",
    ".com", ".pif", ".jar", ".msi", ".msp", ".cpl", ".inf", ".scf",
    ".sh", ".py", ".pyw",
}
#: Apertura = merge nel registro: bloccata sempre, non solo gate script.
REGISTRY_FILE_SUFFIXES = {".reg"}
#: Shell/interpreti: aprirli dal catalogo/Desktop con solo gate input
#: aggirava il gate script (da lì si esegue qualunque codice).
SHELL_INTERPRETER_BASENAMES = {
    "cmd.exe", "powershell.exe", "pwsh.exe", "wscript.exe",
    "cscript.exe", "mshta.exe", "rundll32.exe", "bash.exe", "wsl.exe",
    "python.exe", "pythonw.exe", "node.exe", "perl.exe", "ruby.exe",
    "php.exe", "conhost.exe",
}
REGISTRY_TOOL_BASENAMES = {
    "regedit.exe", "regedt32.exe", "reg.exe", "regini.exe",
    "regsvr32.exe",
}
LAUNCHABLE_SUFFIXES = (".lnk", ".exe", ".bat", ".cmd", ".url", ".msc",
                       ".appref-ms")


# --- Win32 INPUT (SendInput) -------------------------------------------------
# A livello modulo, non ricreate a ogni chiamata: così i builder sono
# testabili anche fuori Windows. CRITICO (batteria v31): una
# ctypes.Union si inizializza per KEYWORD del membro voluto.
# InputUnion(MouseInput(...)) assegna al PRIMO campo dichiarato (ki:
# KeyboardInput) e solleva "incompatible types, MouseInput instance
# instead of KeyboardInput" — il mouse non partiva mai. Qui ogni
# costruzione usa mi=/ki= espliciti; i test v32 vietano la forma
# posizionale in tutto il codice.
class _WinKeyboardInput(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class _WinMouseInput(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class _WinHardwareInput(ctypes.Structure):
    _fields_ = [("uMsg", ctypes.c_ulong),
                ("wParamL", ctypes.c_ushort),
                ("wParamH", ctypes.c_ushort)]


class _WinInputUnion(ctypes.Union):
    # MOUSEINPUT è il membro più grande: senza, sizeof(INPUT) è 32
    # invece di 40 su Windows 64-bit e SendInput rifiuta tutto.
    _fields_ = [("ki", _WinKeyboardInput), ("mi", _WinMouseInput),
                ("hi", _WinHardwareInput)]


class _WinInput(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("union", _WinInputUnion)]


#: VK che richiedono KEYEVENTF_EXTENDEDKEY: senza, frecce/Home/End/
#: PgUp/PgDn/Insert/Delete arrivano come tasti del tastierino
#: numerico e molte app (Start incluso) li ignorano.
EXTENDED_VKS = frozenset({
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,  # PgUp..Down
    0x2C, 0x2D, 0x2E,  # PrintScreen, Insert, Delete
    0x5B, 0x5C, 0x5D,  # Win L/R, Apps
    0x6F, 0x90,  # NumpadDivide, NumLock
    0xA3, 0xA5,  # RControl, RAlt
})
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004


def _win_mouse_input(dx: int, dy: int, data: int, flags: int) -> _WinInput:
    return _WinInput(
        type=0,
        union=_WinInputUnion(mi=_WinMouseInput(
            dx=int(dx), dy=int(dy), mouseData=int(data) & 0xFFFFFFFF,
            dwFlags=int(flags), time=0, dwExtraInfo=None)))


def _win_key_input(vk: int, scan: int, flags: int) -> _WinInput:
    if int(vk) in EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    return _WinInput(
        type=1,
        union=_WinInputUnion(ki=_WinKeyboardInput(
            wVk=int(vk), wScan=int(scan), dwFlags=int(flags), time=0,
            dwExtraInfo=None)))


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    roots: list[Path] = field(default_factory=list)
    enable_input: bool = False
    # START.bat enables it: physical input ARMED from the start,
    # with no expiry, until the user disarms it or closes the agent.
    enable_physical_input_start: bool = False
    enable_scripts: bool = False
    enable_write: bool = False
    enable_clipboard: bool = False
    # v77-A: vista di default = mosaico tutti gli schermi.
    monitor: str = "all"
    open_browser: bool = False
    runtime_dir: Path = Path(__file__).resolve().parent.parent / "runtime"
    token: str = ""

    @property
    def audit_path(self) -> Path:
        return self.runtime_dir / "audit.jsonl"



def launch_working_directory(path: Any, target_path: Any = None,
                             working_directory: Any = None) -> str | None:
    """Working directory for launching an app (OBS locale bug).

    Priority: the shortcut's own WorkingDirectory when present and
    usable, then the folder containing the shortcut target, then the
    folder containing the launched file itself. Launching with the
    server's cwd made apps that load data relative to their install
    folder (OBS Studio locale/data) start broken.
    """
    import ntpath

    def _parent(value: Any) -> str | None:
        text = os.path.expandvars(str(value or "").strip().strip('"'))
        if not text:
            return None
        if re.match(r"^[A-Za-z]:[\\/]", text) or text.startswith("\\\\") \
                or "\\" in text:
            parent = ntpath.dirname(text.rstrip("\\/"))
            return parent or None
        parent = str(Path(text).parent)
        return parent if parent not in ("", ".") else None

    shortcut_dir = os.path.expandvars(
        str(working_directory or "").strip().strip('"'))
    if shortcut_dir:
        if Path(shortcut_dir).is_dir():
            return shortcut_dir
        # A Windows path cannot be probed from a non-Windows host;
        # trust it there. On Windows a stale shortcut directory
        # would fail the launch, so fall through to the target.
        if platform.system() != "Windows" and (
                re.match(r"^[A-Za-z]:[\\/]", shortcut_dir)
                or shortcut_dir.startswith("\\\\")):
            return shortcut_dir
    return _parent(target_path) or _parent(path)


def normalize_process_name(value: Any) -> str:
    """Identita' processo canonica: basename, casefold, niente .exe.

    Unica implementazione per Porta qui/background/shell/UIA: il
    confronto ``code != Code.exe`` rendeva Porta qui deterministi-
    camente impossibile quando la lista annotata normalizzava e il
    server rileggeva il nome grezzo da Windows.
    """
    text = str(value or "").strip().strip('"').strip("'")
    text = text.replace("\\", "/").rsplit("/", 1)[-1].strip().casefold()
    if text.endswith(".exe"):
        text = text[:-4]
    return text[:100]


def parse_window_key(value: Any) -> int:
    """``hwnd:123`` e ``123`` sono la stessa identita' finestra."""
    text = str(value or "").strip().casefold()
    if text.startswith("hwnd:"):
        text = text[5:]
    try:
        return int(text) if text else 0
    except ValueError:
        return 0


def canonical_window_key(handle: Any) -> str:
    try:
        value = int(handle or 0)
    except (TypeError, ValueError):
        value = 0
    return f"hwnd:{value}" if value else ""


def _clean_powershell_error(text: str) -> str:
    """Strip CLIXML/progress noise from PowerShell stderr."""
    cleaned = []
    for line in text.replace("_x000D__x000A_", "\n").splitlines():
        line = line.strip()
        if not line or line.startswith("#< CLIXML") or "<Objs" in line:
            continue
        if line.startswith("<") and "S=\"Error\"" in line:
            # Keep only human text between > and </S>
            start = line.find(">")
            end = line.rfind("</S>")
            if start >= 0 and end > start:
                line = line[start + 1:end].strip()
        if line and "Preparazione dei moduli" not in line:
            cleaned.append(line)
    text = "\n".join(cleaned)
    if len(text) > 12000:
        text = (text[:6000] + f"\n…[omessi {len(text)-12000} caratteri centrali; log completo nei dettagli]…\n" + text[-6000:])
    return text or "errore PowerShell non dettagliato"

_PS_SCRIPT_CACHE: dict[str, Path] = {}


def _powershell_script_file(script: str, name: str = "agent") -> Path:
    """Cache a PowerShell script in temp; never -EncodedCommand.

    EncodedCommand doubles+ script size (UTF-16LE base64): big scripts
    exceed the Windows command-line limit (WinError 206). A hash-named
    .ps1 keeps every invocation tiny, however the script grows.
    """
    record_powershell_payload(script, name, "muse_agent_common")
    digest = hashlib.sha256(script.encode("utf-8")).hexdigest()[:16]
    cached = _PS_SCRIPT_CACHE.get(digest)
    if cached is not None and cached.is_file():
        return cached
    folder = Path(tempfile.gettempdir()) / "muse-control"
    if folder.is_symlink():
        folder.unlink()
    folder.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^A-Za-z0-9_-]+", "-", str(name))[:40] or "agent"
    target = folder / f"{safe_name}-{digest}.ps1"
    if target.is_symlink() or not target.is_file() or \
            target.read_text(encoding="utf-8-sig", errors="replace") != script:
        # Temp esclusivo: il .tmp prevedibile pre-piantar come symlink
        # faceva scrivere lo script sulla destinazione del link.
        fd, temp_name = tempfile.mkstemp(
            prefix=safe_name + "-", suffix=".tmp", dir=str(folder))
        temporary = Path(temp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8-sig") as handle:
                handle.write(script)
            temporary.replace(target)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
    _PS_SCRIPT_CACHE[digest] = target
    return target



def powershell_executable() -> str | None:
    """Absolute PowerShell path, never bare-name PATH luck (WinError 2).

    Field failure: run PowerShell died WinError 2 when powershell.exe
    was not resolvable from the agent's PATH/cwd. Prefer Windows
    PowerShell 5.1 at its fixed System32 home (UIA payloads target
    it), then pwsh 7 install homes, then PATH lookups.
    """
    candidates = []
    if os.environ.get("MUSE_PWSH"):
        candidates.append(Path(os.environ["MUSE_PWSH"]))
    system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
    if system_root:
        candidates.append(Path(system_root) / "System32" /
                          "WindowsPowerShell" / "v1.0" / "powershell.exe")
        candidates.append(Path(system_root) / "SysWOW64" /
                          "WindowsPowerShell" / "v1.0" / "powershell.exe")
    for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            candidates.append(Path(base) / "PowerShell" / "7" / "pwsh.exe")
            candidates.append(Path(base) / "Microsoft" / "WindowsApps" / "pwsh.exe")
    candidates += [Path(r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"),
                   Path(r"C:\Program Files\PowerShell\7\pwsh.exe")]
    for cand in candidates:
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            continue
    for name in ("powershell.exe", "pwsh.exe", "pwsh", "powershell"):
        found = shutil.which(name)
        if found:
            return found
    return None


def powershell_command_prefix() -> list[str]:
    exe = powershell_executable()
    if not exe:
        raise AgentError(
            "PowerShell not found: no powershell.exe in System32/"
            "WindowsPowerShell and no pwsh in Program Files or PATH "
            "(WinError 2 avoided, nothing executed)", 500,
            details={"kind": "powershell_missing",
                     "searched": ["System32/WindowsPowerShell/v1.0",
                                  "Program Files/PowerShell/7", "PATH"]})
    return [exe, "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass"]

def _powershell_file_command(script: str, name: str = "agent") -> list[str]:
    # Record/materialize payload first: dump/gate must see every
    # payload even on a machine with no PowerShell installed.
    script_file = _powershell_script_file(script, name)
    return [*powershell_command_prefix(), "-File", str(script_file)]


class AgentError(Exception):
    def __init__(self, message: str, status: int = 400,
                 details: dict[str, Any] | None = None):
        super().__init__(message)
        self.status = status
        self.details = details


def error_payload(message: str, status: int = 400,
                  details: dict[str, Any] | None = None) -> dict[str, Any]:
    """Uniform error schema; `error` string kept for page compatibility."""
    code = {400: "bad_request", 401: "unauthorized", 403: "forbidden",
            404: "not_found", 413: "too_large", 500: "internal"}.get(
                status, "error")
    payload: dict[str, Any] = {
        "ok": False, "error": message,
        "error_detail": {"code": code, "message": message,
                         "status": status}}
    if details:
        payload["error_detail"]["details"] = details
        payload["details"] = details
    return payload


_AUDIT_SENSITIVE_KEYS = {
    "text", "token", "old_text", "new_text", "old", "new", "clipboard",
    "password", "secret", "content", "data", "image_base64", "image_data_url",
    "preview_image_base64", "authorization", "cookie", "query",
}


def sanitize_audit_value(value: Any, key: str = "",
                         _depth: int = 0,
                         _budget: list[int] | None = None) -> Any:
    """Sanitizzazione ricorsiva audit: mai testo/clipboard/write grezzi.

    Attraversa dict/liste annidati (steps di sequence, changes di
    apply_patch, args): i campi sensibili diventano lunghezza dichiarata,
    le altre stringhe sono troncate. Struttura e percorsi restano.
    Profondità e nodi totali cappati: un payload JSON annidato a
    ventaglio (100 figli x livello) non deve far esplodere audit e
    memoria prima ancora dell'azione.
    """
    if _budget is None:
        _budget = [2_000]
    _budget[0] -= 1
    if _budget[0] <= 0 or _depth > 20:
        return {"redacted": True, "reason": "audit_budget"}
    lowered = str(key or "").lower()
    if lowered in _AUDIT_SENSITIVE_KEYS or "token" in lowered \
            or "password" in lowered or "secret" in lowered:
        length = len(value) if isinstance(value, (str, bytes, list, dict)) \
            else None
        return {"redacted": True, "length": length}
    if isinstance(value, dict):
        return {str(k)[:200]: sanitize_audit_value(
                    v, str(k), _depth + 1, _budget)
                for k, v in list(value.items())[:100]}
    if isinstance(value, (list, tuple)):
        return [sanitize_audit_value(item, "", _depth + 1, _budget)
                for item in list(value)[:100]]
    if isinstance(value, str):
        # Un token incollato in un percorso/argomento non finisce in audit.
        cleaned = re.sub(r"(?i)(token=)[^&\s]+", r"\1[redacted]", value)
        return cleaned if len(cleaned) <= 8000 \
            else cleaned[:4000] + f"…[omessi {len(cleaned)-8000} caratteri]…" + cleaned[-4000:]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:8000]


def child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Env per processi figli: MAI il token agente.

    Script/job/comandi progetto ereditavano os.environ intero: uno
    script poteva stampare MUSE_CONTROL_AGENT_TOKEN e riusarlo contro
    l'agente anche dopo la fine del job.
    """
    env = {key: value for key, value in os.environ.items()
           if key != "MUSE_CONTROL_AGENT_TOKEN"}
    env.setdefault("PYTHONUTF8", "1")
    env["PYTHONIOENCODING"] = "utf-8"
    for key, value in (extra or {}).items():
        if key != "MUSE_CONTROL_AGENT_TOKEN":
            env[key] = value
    return env


PROTECTED_WRITE_PARTS = (
    ("windows", "system32"), ("windows", "syswow64"),
    ("windows", "winsxs"), ("windows", "systemapps"),
    ("windows", "servicing"), ("windows", "boot"),
    ("windows", "inf"), ("windows", "drivers"),
)
REGISTRY_PATTERNS = (
    r"\bregedit\b", r"\breg\s+(add|delete|import|restore|save)\b",
    r"\breg\.exe\b", r"set-itemproperty[^\n]*(hklm|hkcu|registry::)",
    r"new-itemproperty[^\n]*(hklm|hkcu|registry::)",
    r"remove-itemproperty[^\n]*(hklm|hkcu|registry::)",
    r"\bwinreg\.(setvalueex|setvalue|deletekeyex|deletekey|deletevalue|createkeyex|createkey)\b",
    r"microsoft\.win32\.registry", r"\bregini\b", r"\bregsvr32\b",
)


def is_protected_write_path(path: Path) -> bool:
    parts = tuple(part.lower() for part in path.parts)
    return any(parts[i:i + len(needle)] == needle
               for needle in PROTECTED_WRITE_PARTS
               for i in range(len(parts) - len(needle) + 1))


def registry_touch_detected(text: str) -> str | None:
    """Unica policy registro: quella di muse_workspace.

    La copia locale dei pattern era divergente (niente EncodedCommand
    decodificato, niente Remove-Item su hive, reg copy/load assenti):
    lo stesso script passava da agent e veniva bloccato da workspace.
    I pattern locali restano solo fallback se il modulo manca.
    """
    if registry_modification_reason is not None:
        reason = registry_modification_reason(text or "")
        return reason or None
    lowered = (text or "").lower()
    for pattern in REGISTRY_PATTERNS:
        if re.search(pattern, lowered):
            return pattern
    return None


def whole_pc_roots() -> list[Path]:
    """No default work folder: every existing drive (Windows) or /."""
    if platform.system() == "Windows":
        roots = [Path(f"{letter}:\\") for letter in
                 "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                 if Path(f"{letter}:\\").exists()]
        return roots or [Path("C:\\")]
    return [Path("/")]


_PYTHON_TEST_RUNNER = r"""
import json, pathlib, subprocess, sys
root = pathlib.Path.cwd()
files = sorted((root / "tests").glob("test_*.py")) if (root / "tests").is_dir() else sorted(root.glob("test_*.py"))
CHILD = r'''
import asyncio, importlib.util, inspect, json, pathlib, sys, tempfile, traceback, unittest
root = pathlib.Path.cwd(); sys.path.insert(0, str(root)); sys.path.insert(0, str(root / "src"))
file = pathlib.Path(sys.argv[1])
passed = failed = skipped = 0; failures = []; labels = []
spec = importlib.util.spec_from_file_location(file.stem, file)
mod = importlib.util.module_from_spec(spec); sys.modules[file.stem] = mod
try:
    spec.loader.exec_module(mod)
except BaseException:
    print(json.dumps({"passed":0,"failed":1,"skipped":0,"failure_labels":[file.name+" import"],"failures":["FAIL "+file.name+" import\n"+traceback.format_exc()]})); sys.exit(1)
# unittest classes via loader/TextTestRunner: setUp/addCleanup/setUpClass veri
loader = unittest.TestLoader(); suite = unittest.TestSuite()
for name in sorted(dir(mod)):
    obj = getattr(mod, name)
    if getattr(obj, "__module__", None) != mod.__name__:
        continue
    if inspect.isclass(obj) and issubclass(obj, unittest.TestCase):
        suite.addTests(loader.loadTestsFromTestCase(obj))
import io
stream = io.StringIO()
result = unittest.TextTestRunner(stream=stream, verbosity=1).run(suite)
passed += result.testsRun - len(result.failures) - len(result.errors) - len(result.skipped)
failed += len(result.failures) + len(result.errors); skipped += len(result.skipped)
for test, tb in result.failures + result.errors:
    labels.append(file.name + " " + str(test)); failures.append("FAIL " + file.name + " " + str(test) + "\n" + tb)
# funzioni test_* adapter tmp/tmp_path
for name in sorted(dir(mod)):
    obj = getattr(mod, name)
    if getattr(obj, "__module__", None) != mod.__name__ or not name.startswith("test_") or not callable(obj) or inspect.isclass(obj):
        continue
    label = file.name + " " + name
    try:
        params = [q for q in inspect.signature(obj).parameters.values() if q.kind in (q.POSITIONAL_ONLY, q.POSITIONAL_OR_KEYWORD) and q.default is q.empty]
        args = []; tmpdir = None
        for param in params:
            if param.name in ("tmp", "tmp_path"):
                if tmpdir is None: tmpdir = tempfile.TemporaryDirectory()
                args.append(pathlib.Path(tmpdir.name))
            else: raise TypeError("fixture non supportata: " + param.name)
        try:
            value = obj(*args)
            if inspect.isawaitable(value): asyncio.run(value)
        finally:
            if tmpdir is not None: tmpdir.cleanup()
        passed += 1; print("ok", label)
    except unittest.SkipTest as exc:
        skipped += 1; print("skip", label, exc)
    except BaseException:
        failed += 1; labels.append(label); failures.append("FAIL " + label + "\n" + traceback.format_exc())
print(json.dumps({"passed":passed,"failed":failed,"skipped":skipped,"failure_labels":labels,"failures":failures}))
sys.exit(1 if failed else 0)
'''
passed = failed = skipped = 0; labels = []
for file in files:
    proc = subprocess.run([sys.executable, "-c", CHILD, str(file)], capture_output=True, text=True, cwd=str(root))
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    data = None
    for line in reversed(lines):
        try: data = json.loads(line); break
        except Exception: continue
    if data is None:
        failed += 1; labels.append(file.name + " runner"); print(proc.stdout); print(proc.stderr, file=sys.stderr); continue
    passed += data["passed"]; failed += data["failed"]; skipped += data["skipped"]; labels += data["failure_labels"]
    for failure in data["failures"]: print(failure, file=sys.stderr)
ran = passed + failed + skipped
print("runner: per-file-subprocess unittest-loader")
for label in labels: print("failure_label:", label)
print(f"python_tests: {passed} passed, {failed} failed, {skipped} skipped, {ran} ran", flush=True)
sys.exit(5 if ran == 0 else (1 if failed else 0))
"""

def clamp_window_rect_to_monitor(rect: Any, bounds: Any) -> dict[str, Any]:
    """Clamp a window rect fully inside a monitor (pure, testable).

    v76: windows focused/launched on Monitor 1 could stay mostly or
    entirely outside the visible monitor. Size is capped to the
    monitor minus margin; position is clamped, preserving position
    when already visible instead of always centering.
    """
    def _get(obj, key, default=0):
        if isinstance(obj, dict):
            return obj.get(key, default)
        return getattr(obj, key, default)
    left = int(_get(bounds, "left", 0)); top = int(_get(bounds, "top", 0))
    width = max(1, int(_get(bounds, "width", 1920)))
    height = max(1, int(_get(bounds, "height", 1080)))
    x = int(_get(rect, "x", _get(rect, "left", left)))
    y = int(_get(rect, "y", _get(rect, "top", top)))
    win_w = int(_get(rect, "width", 0) or
                (int(_get(rect, "right", x)) - x))
    win_h = int(_get(rect, "height", 0) or
                (int(_get(rect, "bottom", y)) - y))
    win_w = max(320, min(win_w or 960, max(320, width - 40)))
    win_h = max(240, min(win_h or 640, max(240, height - 40)))
    # If the window is mostly outside, center it; otherwise clamp.
    visible_w = max(0, min(x + win_w, left + width) - max(x, left))
    visible_h = max(0, min(y + win_h, top + height) - max(y, top))
    visible_fraction = (visible_w * visible_h) / max(1, win_w * win_h)
    if visible_fraction < 0.5:
        x = left + max(0, (width - win_w) // 2)
        y = top + max(0, (height - win_h) // 2)
    else:
        x = min(max(x, left), left + max(0, width - win_w))
        y = min(max(y, top), top + max(0, height - win_h))
    return {"x": x, "y": y, "width": win_w, "height": win_h,
            "visible_fraction_before": round(visible_fraction, 3),
            "inside_monitor": True, "monitor_bounds": {
                "left": left, "top": top, "width": width,
                "height": height}}


__all__ = ['CaptureService', 'Region', 'CaptureError', 'list_monitors', 'FrameMetrics', 'engine_label', 'UIAClient', 'UIAError', 'Workspace', 'WorkspaceError', 'annotate_windows', 'compact_output', 'AudioMeter', 'MediaError', 'parse_git_status_porcelain', 'path_policy', 'git_diagnosis', 'registry_modification_reason', 'registry_reason_in_file', 'resolve_tool_executable', 'media_action', 'media_capabilities', 'MODULE_ERRORS', 'APP_NAME', 'APP_VERSION', 'DEFAULT_PORT', 'MAX_BODY_BYTES', 'MAX_TEXT_BYTES', 'MAX_OUTPUT_CHARS', 'INPUT_ACTIONS', 'STREAM_ACTIONS', 'DIRECT_ACTIONS', 'MUTATING_ACTIONS', 'DELETE_MIN_INTERVAL_SECONDS', 'DELETE_BURST_LIMIT', 'DELETE_BURST_WINDOW_SECONDS', 'DELETE_ACTIONS', 'FRAME_MAX_WIDTH', 'FRAME_JPEG_QUALITY', 'FRAME_INTERVAL_SECONDS', 'BYPASS_ACTION_LOCK_ACTIONS', 'SHELL_LOCK_ACTIONS', 'READ_ONLY_ACTIONS', 'SAFETY_ACTIONS', 'SUPPORTED_ACTIONS', 'STALE_INPUT_SECONDS', 'APP_CATALOG_TTL_SECONDS', 'SCRIPT_LIKE_SUFFIXES', 'REGISTRY_FILE_SUFFIXES', 'SHELL_INTERPRETER_BASENAMES', 'REGISTRY_TOOL_BASENAMES', 'LAUNCHABLE_SUFFIXES', '_WinKeyboardInput', '_WinMouseInput', '_WinHardwareInput', '_WinInputUnion', '_WinInput', 'EXTENDED_VKS', 'KEYEVENTF_EXTENDEDKEY', 'KEYEVENTF_KEYUP', 'KEYEVENTF_UNICODE', '_win_mouse_input', '_win_key_input', 'Config', '_clean_powershell_error', '_PS_SCRIPT_CACHE', '_powershell_script_file', '_powershell_file_command', 'powershell_executable', 'powershell_command_prefix', 'AgentError', 'error_payload', '_AUDIT_SENSITIVE_KEYS', 'sanitize_audit_value', 'child_env', 'PROTECTED_WRITE_PARTS', 'REGISTRY_PATTERNS', 'is_protected_write_path', 'registry_touch_detected', 'whole_pc_roots', '_PYTHON_TEST_RUNNER', 'launch_working_directory', 'normalize_process_name', 'parse_window_key', 'canonical_window_key', 'clamp_window_rect_to_monitor']


def x11_window_class(window_id: int) -> str:
    """WM_CLASS via libX11 (Linux/Xvfb): processo dichiarato per
    finestre senza _NET_WM_PID (Tk demo). Vuoto se non leggibile."""
    if not window_id:
        return ""
    try:
        import ctypes as _ctypes
        x11 = _ctypes.CDLL("libX11.so.6")
        x11.XOpenDisplay.argtypes = [_ctypes.c_char_p]
        x11.XOpenDisplay.restype = _ctypes.c_void_p
        x11.XInternAtom.argtypes = [_ctypes.c_void_p, _ctypes.c_char_p,
                                    _ctypes.c_bool]
        x11.XInternAtom.restype = _ctypes.c_ulong
        x11.XGetWindowProperty.argtypes = [
            _ctypes.c_void_p, _ctypes.c_ulong, _ctypes.c_ulong,
            _ctypes.c_long, _ctypes.c_long, _ctypes.c_bool,
            _ctypes.c_ulong, _ctypes.POINTER(_ctypes.c_ulong),
            _ctypes.POINTER(_ctypes.c_int),
            _ctypes.POINTER(_ctypes.c_ulong),
            _ctypes.POINTER(_ctypes.c_ulong),
            _ctypes.POINTER(_ctypes.c_void_p)]
        x11.XGetWindowProperty.restype = _ctypes.c_int
        x11.XCloseDisplay.argtypes = [_ctypes.c_void_p]
        display = x11.XOpenDisplay(None)
        if not display:
            return ""
        try:
            atom = x11.XInternAtom(display, b"WM_CLASS", False)
            actual = _ctypes.c_ulong(); fmt = _ctypes.c_int()
            count = _ctypes.c_ulong(); after = _ctypes.c_ulong()
            data = _ctypes.c_void_p()
            status = x11.XGetWindowProperty(
                display, int(window_id), atom, 0, 256, False, 0,
                _ctypes.byref(actual), _ctypes.byref(fmt),
                _ctypes.byref(count), _ctypes.byref(after),
                _ctypes.byref(data))
            if status != 0 or not data.value or not count.value:
                return ""
            raw = _ctypes.string_at(data.value, int(count.value))
            parts = [part.decode("utf-8", "replace")
                     for part in raw.split(b"\x00") if part]
            return parts[-1] if parts else ""
        finally:
            x11.XCloseDisplay(display)
    except Exception:
        return ""


def x11_top_window(window_id: int) -> int:
    """Antenato top-level di una finestra X11 (focus su widget figlio
    = finestra contenitore). window_id stesso se non determinabile."""
    if not window_id:
        return 0
    try:
        import ctypes as _ctypes
        x11 = _ctypes.CDLL("libX11.so.6")
        x11.XOpenDisplay.argtypes = [_ctypes.c_char_p]
        x11.XOpenDisplay.restype = _ctypes.c_void_p
        x11.XQueryTree.argtypes = [
            _ctypes.c_void_p, _ctypes.c_ulong,
            _ctypes.POINTER(_ctypes.c_ulong),
            _ctypes.POINTER(_ctypes.c_ulong),
            _ctypes.POINTER(_ctypes.c_void_p),
            _ctypes.POINTER(_ctypes.c_uint)]
        x11.XQueryTree.restype = _ctypes.c_int
        x11.XCloseDisplay.argtypes = [_ctypes.c_void_p]
        display = x11.XOpenDisplay(None)
        if not display:
            return int(window_id)
        try:
            current = int(window_id)
            for _ in range(32):
                root = _ctypes.c_ulong(); parent = _ctypes.c_ulong()
                children = _ctypes.c_void_p(); count = _ctypes.c_uint()
                if not x11.XQueryTree(
                        display, current, _ctypes.byref(root),
                        _ctypes.byref(parent), _ctypes.byref(children),
                        _ctypes.byref(count)):
                    break
                if not parent.value or parent.value == root.value:
                    break
                current = int(parent.value)
            return current
        finally:
            x11.XCloseDisplay(display)
    except Exception:
        return int(window_id)
