#!/usr/bin/env python3
"""Workspace semantico veloce per MUSE//CONTROL (modulo autonomo).

Pensato per essere importato dal coordinatore (``agent.py``) senza toccarlo:
lavoro su PC intero, nessuna cartella predefinita. Le ``roots`` sono solo la
base per i percorsi relativi (vuote = tutti i drive esistenti); lettura,
ricerca e snapshot sono consentiti ovunque. Scrittura, eliminazione e
spostamento sono bloccati nelle cartelle di sistema critiche (``C:\\Windows``
con System32/SysWOW64/WinSxS, Boot, EFI, Recovery, System Volume
Information, $Recycle.Bin) e i job che modificano il registro di sistema
sono rifiutati: vedi ``path_policy`` e ``registry_modification_reason``,
la policy condivisa da riusare in agent.py. Output JSON compatti con limiti
espliciti e motivo di troncamento.

API principale::

    ws = Workspace(enable_write=True, enable_jobs=True)  # tutti i drive
    ws.search("def main", path=r"C:\\cartella-scelta")  # ricerca streaming
    ws.snapshot(r"D:\\progetto")                     # albero+git+recenti
    ws.read_many(["progetto/a.py", "progetto/b.py"]) # testo+sha256
    ws.apply_patch([{path, old, new}, ...])          # atomico, rollback
    ws.start_job([sys.executable, "-m", "pytest", "-q"], cwd="progetto")
    ws.job_status(job_id, stdout_offset=n)           # output incrementale
    ws.cancel_job(job_id); ws.prune_jobs(); ws.prune_backups(dry_run=True)

Garanzie:
- lettura ovunque; scrittura/eliminazione bloccate in sistema critico
  (controllo sul percorso risolto: un symlink verso System32 non passa);
- job che modificano il registro di sistema rifiutati se rilevabili;
- nessuna shell: i job ricevono argv, mai una stringa da interpretare;
- tetti duri non superabili dal chiamante (file, risultati, byte, tempo);
- patch validata per intero prima di scrivere; in caso di errore a metà
  scrittura gli originali vengono ripristinati dalla memoria;
- output dei job in buffer circolare con offset monotoni: il polling
  incrementale non rilegge mai tutto e dichiara i caratteri persi.
"""
from __future__ import annotations

import base64
import difflib
import heapq
import fnmatch
import hashlib
import html as html_module
import json
import math
import os
import platform
import re
import shutil
import signal
import stat as stat_module
import subprocess
import sys
import tempfile
import threading
import uuid
import time
from collections import Counter, deque
from pathlib import Path
from typing import Any, Iterable, Sequence

__all__ = [
    "Workspace", "JobManager", "WorkspaceError", "compact_output",
    "decode_text_bytes",
    "hash_bytes", "hash_file", "DEFAULT_IGNORE_DIRS", "error_dict",
    "parse_git_status_porcelain",
    "clean_git_stderr", "path_policy", "registry_modification_reason",
    "registry_reason_in_file", "registry_policy",
    "resolve_tool_executable",
    "all_drive_roots", "WRITE_BLOCKED_SYSTEM_DIRS",
    "selftest_status", "selftest_report_candidates",
    "run_selftest_quick",
]

# --- Tetti duri (il chiamante può chiedere meno, mai di più) ----------------
MAX_SEARCH_RESULTS = 500
MAX_SEARCH_FILES = 50_000
MAX_SEARCH_SECONDS = 8.0  # v73 hard cap: field regex search ran 22s
MAX_SEARCH_FILE_BYTES = 2_000_000
MAX_SNAPSHOT_ENTRIES = 1_000
MAX_SNAPSHOT_FILES = 50_000
MAX_SNAPSHOT_SECONDS = 15.0
# Default di scansione (il chiamante può alzarli fino ai tetti duri sopra):
# sul PC reale snapshot/ricerca a 50.000 file costavano secondi e output
# troncati a valle; meglio fermarsi prima e dichiarare limiti e omessi.
DEFAULT_SEARCH_FILES = 20_000
DEFAULT_SEARCH_SECONDS = 5.0
DEFAULT_SNAPSHOT_FILES = 12_000
DEFAULT_SNAPSHOT_SECONDS = 4.0
MAX_READ_FILES = 20
MAX_READ_CHARS = 200_000
MAX_PATCH_CHANGES = 50
MAX_PATCH_FILE_BYTES = 1_000_000
MAX_PATCH_TOTAL_BYTES = 2_000_000
MAX_JOBS_CONCURRENT = 4
MAX_JOBS_RETAINED = 50
MAX_JOB_OUTPUT_CHARS = 262_144
MAX_JOB_SECONDS = 1_800.0
MAX_ARGV_ITEMS = 64
MAX_ARGV_ITEM_CHARS = 4_096

DEFAULT_IGNORE_DIRS = frozenset({
    ".git", ".hg", ".svn", "node_modules", "venv", ".venv", "__pycache__",
    "build", "dist", "target", ".next", ".nuxt", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", ".tox", ".idea", ".vs", "bin", "obj",
    "coverage", ".turbo", ".parcel-cache", "vendor",
    # prune aggressivo: cache, output di build e dipendenze generate
    ".cache", ".gradle", ".terraform", "Pods", "DerivedData",
    "site-packages", ".eggs", "htmlcov", ".nyc_output", "bower_components",
    ".angular", ".svelte-kit", ".output", ".vercel", ".netlify", "out",
    "Release", "Debug", "x64", "x86", ".ipynb_checkpoints", ".history",
    "tmp", "temp", ".tmp", "__snapshots__", ".serverless", ".aws-sam",
    "WinSxS", "System Volume Information", "$Recycle.Bin", "Recovery",
})
# Cartelle nascoste potate di default (dichiarate in skipped_dir_names),
# tranne quelle che contengono configurazione/CI leggibile utile.
_HIDDEN_DIR_ALLOW = frozenset({
    ".github", ".vscode", ".gitlab", ".circleci", ".config", ".devcontainer",
})

_BINARY_SUFFIXES = frozenset({
    ".exe", ".dll", ".so", ".dylib", ".bin", ".dat", ".zip", ".gz", ".xz",
    ".7z", ".rar", ".tar", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico",
    ".bmp", ".mp3", ".mp4", ".mov", ".avi", ".mkv", ".wav", ".flac", ".ogg",
    ".pdf", ".woff", ".woff2", ".ttf", ".otf", ".eot", ".pyc", ".pyo",
    ".class", ".jar", ".o", ".obj", ".a", ".lib", ".db", ".sqlite",
    ".sqlite3", ".psd", ".ai", ".blend", ".fbx", ".glb", ".gltf",
})

_KEY_FILES = (
    "README.md", "README.txt", "pyproject.toml", "package.json",
    "Cargo.toml", "go.mod", "requirements.txt", "Makefile", "Dockerfile",
    "docker-compose.yml", "composer.json", "Gemfile", "pom.xml",
    "build.gradle", "CMakeLists.txt", ".gitignore", "AGENTS.md",
)


class WorkspaceError(Exception):
    """Errore con codice stabile e status HTTP suggerito per il coordinatore."""

    def __init__(self, message: str, code: str = "workspace_error",
                 status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status

    def to_dict(self) -> dict[str, Any]:
        """Schema uniforme con agent.error_payload:
        ``{ok:false, error:"messaggio", error_detail:{code,message,status}}``
        (``error`` resta stringa per compatibilità pagina)."""
        return error_dict(self)


def error_dict(exc: BaseException) -> dict[str, Any]:
    """Unico schema errore del modulo, coerente con agent.py."""
    code = getattr(exc, "code", None) or "workspace_error"
    status = int(getattr(exc, "status", 400) or 400)
    message = str(exc)
    return {"ok": False, "error": message,
            "error_detail": {"code": code, "message": message,
                             "status": status}}


_GIT_USAGE = re.compile(
    r"^(usage:|\s+or: git |\s+-{1,2}[a-z]|Diff output format options|"
    r"\s+--\S+\s)", re.IGNORECASE)


def clean_git_stderr(text: str, max_chars: int = 600) -> str:
    """Toglie il dump ``usage:`` di git: resta solo la riga d'errore vera."""
    kept = [line.strip() for line in (text or "").splitlines()
            if line.strip() and not _GIT_USAGE.match(line)]
    cleaned = " ".join(kept)
    return cleaned[:max_chars]


# --- Path policy condivisa: PC intero, sistema critico protetto -------------
WRITE_BLOCKED_SYSTEM_DIRS = (
    "Windows", "Windows/System32", "Windows/SysWOW64", "Windows/WinSxS",
    "Boot", "EFI", "Recovery", "System Volume Information", "$Recycle.Bin",
)
_WRITE_OPS = frozenset({"write", "delete", "move", "create", "rename"})
_WINDOWS_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", "CLOCK$",
})


def all_drive_roots() -> list[Path]:
    """Tutti i drive esistenti (Windows) o la radice POSIX."""
    if os.name == "nt":
        return [Path(f"{letter}:\\") for letter in
                "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                if Path(f"{letter}:\\").exists()]
    return [Path("/")]


def _normalize_policy_path(raw: str | Path) -> str:
    text = str(raw).replace("\\", "/")
    unc = text.startswith("//")
    text = re.sub(r"/+", "/", text)
    if unc and not text.startswith("//"):
        text = "/" + text
    return text.rstrip("/") or "/"


def _canonicalize_policy_path(raw: str | Path) -> tuple[str, str]:
    """(percorso canonico, motivo rifiuto) per la policy di scrittura.

    Forme Windows che aggirano un controllo testuale ingenuo vengono
    canonizzate o rifiutate, mai lasciate passare come "altro percorso":
    - namespace device ``\\\\?\\C:\\...``, ``\\\\.\\C:\\...``, ``\\??\\...``:
      canonizzato alla forma drive; altre forme device rifiutate;
    - UNC admin ``\\\\host\\C$\\Windows``: canonizzato a ``C:/Windows``;
    - ADS (``file.txt:stream``, ``C:\\Windows\\x:y``): rifiutato in
      scrittura (il flusso alternativo non è il file dichiarato);
    - componenti con punto/spazio finale (``Windows. ``, ``System32...``):
      Windows li tronca, quindi rifiutati invece di indovinare;
    - drive-relative ``C:Windows`` e root-relative ``\\Windows``:
      dipendono da cwd/drive corrente, rifiutati come ambigui;
    - componenti ``.``/``..`` risolte lessicalmente.
    La lettura non passa di qui: resta consentita ovunque.
    """
    text = str(raw).strip()
    if "\x00" in text:
        return text, "Percorso con carattere NUL rifiutato"
    unified = text.replace("\\", "/")
    # Namespace device / extended-length
    device = re.match(r"^//[?.]/+(.*)$", unified)
    if device or unified.startswith("/??/"):
        rest = device.group(1) if device else unified[4:]
        if re.match(r"^[a-zA-Z]:/", rest):
            unified = rest
        elif rest.lower().startswith("unc/"):
            unified = "//" + rest[4:]
        else:
            return unified, ("Forma device Windows non canonizzabile "
                             "rifiutata in scrittura")
    # UNC: //host/share/... ; share admin X$ -> drive X:
    unc = re.match(r"^//([^/]+)/([^/]+)(/.*)?$", unified)
    if unc and not re.match(r"^[a-zA-Z]:", unified):
        host, share, rest = unc.group(1), unc.group(2), unc.group(3) or ""
        admin = re.fullmatch(r"([a-zA-Z])\$", share)
        if admin:
            unified = f"{admin.group(1)}:{rest or '/'}"
        elif share.lower() in ("admin$", "ipc$"):
            return unified, ("Share amministrativa UNC rifiutata "
                             "in scrittura")
        elif host.lower().rstrip(".") in (
                "localhost", "127.0.0.1", "::1", "[::1]") or \
                host.lower().startswith("127."):
            # //localhost/<share> può mappare una cartella locale
            # arbitraria (anche di sistema) con un nome share innocuo:
            # la destinazione vera non è deducibile dal percorso.
            return unified, ("UNC verso loopback rifiutata in scrittura: "
                             "la share può mappare una cartella locale "
                             "di sistema; usa il percorso drive")
        else:
            # UNC ordinario remoto: resta UNC, la policy drive non si
            # applica ma ADS/trailing sotto vengono comunque controllati.
            pass
    if re.match(r"^[a-zA-Z]:(?![/])", unified):
        return unified, ("Percorso drive-relative ambiguo (C:...) "
                         "rifiutato in scrittura: usa C:\\...")
    if unified.startswith("/") and not unified.startswith("//") \
            and os.name == "nt":
        return unified, ("Percorso root-relative ambiguo (\\...) "
                         "rifiutato in scrittura: indica il drive")
    # ADS e trailing dot/space per componente (dopo il drive/UNC).
    body = re.sub(r"^[a-zA-Z]:", "", unified)
    body = re.sub(r"^//[^/]+/[^/]+", "", body)
    for component in body.split("/"):
        if not component:
            continue
        if ":" in component:
            return unified, ("Alternate Data Stream (nome:flusso) "
                             "rifiutato in scrittura")
        if component not in (".", "..") and component != component.rstrip(". "):
            return unified, ("Componente con punto/spazio finale "
                             f"({component!r}) rifiutata in scrittura: "
                             "Windows la troncherebbe")
        # Nomi device riservati Windows (anche con estensione:
        # NUL.txt è il device NUL, CON/COM1 bloccano o deviano la
        # scrittura) e caratteri che Windows rifiuta/riinterpreta.
        stem = component.split(".", 1)[0].strip().upper()
        if stem in _WINDOWS_RESERVED_NAMES or \
                re.fullmatch(r"(COM|LPT)[1-9¹²³]", stem):
            return unified, ("Nome device riservato Windows "
                             f"({component!r}) rifiutato in scrittura")
        if any(char in component for char in '<>"|?*') or \
                any(ord(char) < 32 for char in component):
            return unified, ("Componente con caratteri non validi "
                             f"({component!r}) rifiutata in scrittura")
    # Risoluzione lessicale di . e ..
    prefix_match = re.match(r"^([a-zA-Z]:|//[^/]+/[^/]+)?(/.*)?$", unified)
    prefix = (prefix_match.group(1) or "") if prefix_match else ""
    rest = (prefix_match.group(2) or "") if prefix_match else unified
    parts: list[str] = []
    for component in rest.split("/"):
        if component in ("", "."):
            continue
        if component == "..":
            if parts:
                parts.pop()
            continue
        parts.append(component)
    canonical = prefix + "/" + "/".join(parts) if prefix else \
        ("/" + "/".join(parts) if unified.startswith("/") else
         "/".join(parts))
    return canonical.rstrip("/") or "/", ""


def path_policy(raw_path: str | Path, operation: str = "read") -> dict[str, Any]:
    """Policy unica lettura/scrittura, indipendente dal sistema ospite.

    Lettura sempre consentita. Scrittura/eliminazione/spostamento bloccati
    in ``%SystemRoot%`` (default ``C:/Windows``: System32, SysWOW64, WinSxS
    e tutto il resto) e, su qualunque drive, in Boot/EFI/Recovery/System
    Volume Information/$Recycle.Bin, più i file di boot in radice
    (pagefile.sys, hiberfil.sys, swapfile.sys, bootmgr). Program Files non
    è bloccata dalla policy: decidono le ACL di Windows. Su POSIX sono
    protetti anche /etc, /usr, /bin, /sbin, /boot, /sys, /proc, /dev.

    Il percorso viene canonizzato prima del confronto (device namespace,
    UNC admin, ``..``) e le forme ambigue/non canonizzabili (ADS,
    trailing dot/space, drive-relative) sono rifiutate in scrittura:
    vedi ``_canonicalize_policy_path``. È una policy euristica sul
    percorso dichiarato/risolto, non una sandbox: hard link, junction
    create dopo il controllo e ACL restano responsabilità di Windows.
    """
    op = operation.lower()
    normalized = _normalize_policy_path(raw_path)
    result: dict[str, Any] = {"allowed": True, "operation": op,
                              "path": normalized, "reason": "",
                              "canonical_path": normalized,
                              "policy_kind": "heuristic_path_policy",
                              "policy_complete": False}
    if op not in _WRITE_OPS:
        return result
    canonical, reject_reason = _canonicalize_policy_path(raw_path)
    result["canonical_path"] = _normalize_policy_path(canonical)
    if reject_reason:
        result.update(allowed=False, reason=reject_reason)
        return result
    lowered = result["canonical_path"].lower()
    system_root_raw = (os.environ.get("SystemRoot")
                       or os.environ.get("WINDIR") or "C:/Windows")
    system_root, _ = _canonicalize_policy_path(system_root_raw)
    system_root = _normalize_policy_path(system_root).lower()
    blocked_prefixes = [system_root]
    drive_match = re.match(r"^([a-z]:)(/.*)?$", lowered)
    if drive_match:
        drive = drive_match.group(1)
        blocked_prefixes += [f"{drive}/{name.lower()}" for name in
                             ("Boot", "EFI", "Recovery",
                              "System Volume Information", "$Recycle.Bin")]
        blocked_prefixes.append(f"{drive}/windows")
        if re.fullmatch(r"[a-z]:/(pagefile|hiberfil|swapfile)\.sys|"
                        r"[a-z]:/bootmgr(\.efi)?", lowered):
            result.update(allowed=False,
                          reason="File di sistema critico in radice drive")
            return result
    if os.name != "nt" and not drive_match:
        blocked_prefixes += ["/etc", "/usr", "/bin", "/sbin", "/boot",
                             "/sys", "/proc", "/dev"]
    for prefix in blocked_prefixes:
        if lowered == prefix or lowered.startswith(prefix + "/"):
            result.update(
                allowed=False,
                reason=f"Scrittura/eliminazione bloccata in cartella di "
                       f"sistema critica ({prefix}); lettura consentita")
            return result
    return result


_REGISTRY_PATTERNS = (
    (re.compile(r"\b(regedit|regedt32|regini|regsvr32)(\.exe)?\b", re.I),
     "regedit/regini/regsvr32"),
    (re.compile(r"[\"']?\breg(\.exe)?[\"']?\s+"
                r"(add|delete|import|copy|restore|load|unload)\b", re.I),
     "reg add/delete/import"),
    # Forma lista argv: subprocess.run(['reg', 'add', ...]) non ha
    # "reg add" contiguo e sfuggiva allo scan.
    (re.compile(r"[\"']reg(\.exe)?[\"']\s*,\s*[\"']"
                r"(add|delete|import|copy|restore|load|unload)[\"']",
                re.I),
     "reg add/delete/import (lista argv)"),
    (re.compile(r"\b(Set|New|Remove|Clear|Rename)-ItemProperty\b[^\n]*"
                r"(HKLM|HKCU|HKCR|HKU|HKCC|HKEY_|Registry::)", re.I),
     "Set-ItemProperty su hive registro"),
    (re.compile(r"\b(Set|New|Remove|Clear|Rename|Copy|Move)-Item\b[^\n]*"
                r"(HKLM:|HKCU:|HKCR:|HKU:|HKCC:|HKEY_|Registry::)", re.I),
     "modifica chiave registro PowerShell"),
    (re.compile(r"Microsoft\.Win32\.Registry|RegistryKey|"
                r"\bRegistry\.(CurrentUser|LocalMachine|ClassesRoot|"
                r"Users|CurrentConfig)\b|"
                r"\b(CreateSubKey|DeleteSubKey|DeleteSubKeyTree)\s*\(",
                re.I),
     "API registro .NET"),
    (re.compile(r"\bwinreg\.(SetValue|SetValueEx|DeleteKey|DeleteKeyEx|"
                r"DeleteValue|CreateKey|CreateKeyEx)", re.I),
     "winreg in scrittura"),
    (re.compile(r"\breg\s+import\b|\.reg\b[^\n]*\b(import|merge)\b|"
                r"\b(Start-Process|Invoke-Item|ii)\b[^\n]*\.reg\b",
                re.I), "import file .reg"),
)


def registry_modification_reason(text: str) -> str:
    """Motivo se il testo/argv modifica il registro, altrimenti ''.

    Euristica dichiarata, non una garanzia: rileva regedit, reg
    add/delete/import/copy/restore/load/unload, cmdlet PowerShell su
    hive, API .NET e winreg in scrittura, anche dentro un
    ``-EncodedCommand`` PowerShell (decodificato prima del controllo).
    Letture (reg query/export, Get-ItemProperty) restano consentite.
    Offuscamenti arbitrari (concatenazioni, variabili, binari compilati)
    possono sfuggire: vedi ``registry_policy``.
    """
    candidates = [text or ""]
    # -EncodedCommand e le sue abbreviazioni PowerShell (-enc, -ec,
    # -e) con separatore spazio, ':' o '=' e virgolette opzionali:
    # la forma lunga con spazio non è l'unica che PowerShell accetta.
    for match in re.finditer(
            r"-(?:EncodedCommand|enc|ec|e)\b\s*[:=]?\s*[\"']?"
            r"([A-Za-z0-9+/=]{16,})", text or "", re.I):
        try:
            decoded = base64.b64decode(match.group(1), validate=False)
            candidates.append(decoded.decode("utf-16-le", errors="replace"))
            candidates.append(decoded.decode("utf-8", errors="replace"))
        except (ValueError, UnicodeDecodeError):
            continue
    for candidate in candidates:
        for pattern, label in _REGISTRY_PATTERNS:
            if pattern.search(candidate):
                return (f"Modifica del registro di sistema bloccata "
                        f"({label})")
    return ""


def registry_reason_in_file(path: str | Path,
                            max_bytes: int = 16_000_000) -> str:
    """Scan registro su TUTTO il file, in streaming con overlap.

    Il vecchio scan dei primi 262.144 byte si aggirava con un padding
    di commenti: il codice malevolo stava oltre il cap e non veniva
    mai letto. Qui la memoria resta cappata (chunk + overlap per i
    pattern a cavallo) e un file oltre ``max_bytes`` viene rifiutato
    come non scansionabile invece di passare in silenzio.
    """
    overlap = ""
    total = 0
    with open(path, "rb") as handle:
        if not stat_module.S_ISREG(os.fstat(handle.fileno()).st_mode):
            return "file non regolare non scansionabile"
        while True:
            chunk = handle.read(262_144)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                return (f"script oltre {max_bytes} byte: scansione "
                        "registro incompleta, rifiutato")
            text = overlap + chunk.decode("utf-8", errors="replace")
            reason = registry_modification_reason(text)
            if reason:
                return reason
            overlap = text[-8_192:]
    return ""


def registry_policy() -> dict[str, Any]:
    """Dichiarazione onesta del blocco registro: euristico, unificato.

    Un'unica tabella di pattern (``_REGISTRY_PATTERNS``) alimenta sia il
    controllo argv sia la scansione degli script referenziati.
    """
    return {
        "registry_write_blocked": True,
        "registry_detection": "heuristic",
        "registry_detection_complete": False,
        "registry_detection_note": (
            "Pattern testuali su argv e script referenziati "
            "(EncodedCommand decodificato): offuscamenti, binari "
            "compilati e API indirette possono sfuggire. Non è una "
            "sandbox; le ACL/UAC di Windows restano l'ultima difesa."),
        "registry_read_allowed": True,
    }


def hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def selftest_report_candidates(
        report_dir: str | Path | None = None) -> list[Path]:
    """Cartelle report self-test in ordine, stesse di
    tools/selftest_windows.py (override, LOCALAPPDATA, TEMP,
    tempdir, progetto)."""
    candidates: list[Path] = []
    if report_dir:
        candidates.append(Path(report_dir).expanduser())
    override = os.environ.get("MUSE_SELFTEST_REPORT_DIR")
    if override:
        candidates.append(Path(override).expanduser())
    for base in (os.environ.get("LOCALAPPDATA"), os.environ.get("TEMP"),
                 tempfile.gettempdir()):
        if base:
            candidates.append(
                Path(base) / "MUSE-CONTROL-selftest" / "latest")
    candidates.append(
        Path(__file__).resolve().parents[1]
        / "selftest-report" / "latest")
    unique: list[Path] = []
    for path in candidates:
        if path not in unique:
            unique.append(path)
    return unique


def selftest_status(report_dir: str | Path | None = None, *,
                    stale_after_seconds: float = 180.0,
                    expected_app_version: str = ""
                    ) -> dict[str, Any]:
    """Stato self-test leggibile dal backend, mai un'assenza muta.

    Legge ``report.json`` dalla prima cartella candidata che lo
    contiene e restituisce stato terminale/in corso, conteggi step,
    step corrente, eta' heartbeat e percorsi report. Se il report
    non esiste o e' illeggibile lo dichiara con le cartelle cercate.
    """
    candidates = selftest_report_candidates(report_dir)
    searched = [str(path) for path in candidates]
    chosen: Path | None = None
    for path in candidates:
        if (path / "report.json").is_file():
            chosen = path
            break
    if chosen is None:
        return {
            "available": False, "status": "absent", "ok": None,
            "terminal": False, "running": False, "stale": False,
            "heartbeat_stale": False, "version_stale": False,
            "app_version": None,
            "expected_app_version": expected_app_version or None,
            "report_dir": None, "report_json": None,
            "report_html": None, "report_txt": None,
            "searched_dirs": searched, "steps_total": 0,
            "steps_passed": 0, "steps_failed": 0,
            "current_step": None,
            "summary": "Self-test: no report found in "
                       + "; ".join(searched)}
    report_json = chosen / "report.json"
    try:
        state = json.loads(report_json.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            raise ValueError("report.json non e' un oggetto")
    except (OSError, ValueError) as exc:
        return {
            "available": False, "status": "unreadable", "ok": None,
            "terminal": False, "running": False, "stale": False,
            "heartbeat_stale": False, "version_stale": False,
            "app_version": None,
            "expected_app_version": expected_app_version or None,
            "report_dir": str(chosen),
            "report_json": str(report_json),
            "report_html": str(chosen / "report.html")
                if (chosen / "report.html").is_file() else None,
            "report_txt": str(chosen / "report.txt")
                if (chosen / "report.txt").is_file() else None,
            "searched_dirs": searched, "error": repr(exc),
            "steps_total": 0, "steps_passed": 0, "steps_failed": 0,
            "current_step": None,
            "summary": f"Self-test: unreadable report in {chosen}: {exc}"}
    steps = state.get("steps") if isinstance(
        state.get("steps"), list) else []
    passed = sum(1 for item in steps
                 if isinstance(item, dict) and item.get("exit") == 0)
    failed = sum(1 for item in steps
                 if isinstance(item, dict) and item.get("exit") != 0)
    status = str(state.get("status") or "unknown")
    running = status == "running"
    heartbeat = state.get("heartbeat_at") or state.get("updated_epoch")
    age = None
    if isinstance(heartbeat, (int, float)) and \
            not isinstance(heartbeat, bool):
        age = max(0.0, round(time.time() - float(heartbeat), 1))
    else:
        try:
            age = max(0.0, round(
                time.time() - report_json.stat().st_mtime, 1))
        except OSError:
            age = None
    heartbeat_stale = bool(running and age is not None
                           and age > float(stale_after_seconds))
    report_version = str(state.get("app_version") or "")
    version_stale = bool(expected_app_version and report_version
                         and report_version != expected_app_version)
    # Report terminale di altra versione: stale per la versione
    # corrente anche se PASS recente (v50 in pagina v51/v52).
    stale = heartbeat_stale or version_stale
    terminal = status in {"pass", "fail", "crash", "interrupted"}
    current_step = state.get("current_step")
    summary = (
        f"Self-test {status}: {passed} OK, {failed} FAIL, "
        f"{len(steps)} steps recorded"
        + (f", current step: {current_step}" if running
           and current_step else "")
        + (f", heartbeat stopped for {age:g} s (stale)"
           if heartbeat_stale else "")
        + (f", report {report_version} stale for "
           f"{expected_app_version}" if version_stale else "")
        + f" · report {chosen / 'report.html'}")
    return {
        "available": True, "status": status,
        "ok": state.get("ok"), "terminal": terminal,
        "running": running, "stale": stale,
        "heartbeat_stale": heartbeat_stale,
        "version_stale": version_stale,
        "expected_app_version": expected_app_version or None,
        "mode": state.get("mode"), "source": state.get("source"),
        "scope": state.get("scope"),
        "safety": state.get("safety"),
        "app_version": state.get("app_version"),
        "started_at": state.get("started_at"),
        "finished_at": state.get("finished_at"),
        "updated_at": state.get("updated_at"),
        "heartbeat_age_seconds": age,
        "current_step": current_step,
        "last_step": state.get("last_step"),
        "steps_total": len(steps), "steps_passed": passed,
        "steps_failed": failed,
        "failed_steps": [str(item.get("name")) for item in steps
                         if isinstance(item, dict)
                         and item.get("exit") != 0][:20],
        "report_dir": str(chosen),
        "report_json": str(report_json),
        "report_html": str(chosen / "report.html")
            if (chosen / "report.html").is_file() else None,
        "report_txt": str(chosen / "report.txt")
            if (chosen / "report.txt").is_file() else None,
        "searched_dirs": searched,
        "error": state.get("error"),
        "summary": summary}


_SELFTEST_QUICK_LOCK = threading.Lock()
SELFTEST_QUICK_SCOPE = (
    "quick backend server-side: piattaforma/Python, moduli e "
    "contratto, policy percorsi/registro, cartella app e report "
    "scrivibile. NON sostituisce il self-test Windows "
    "tools/SELFTEST.bat (DXGI/WASAPI/UIA restano verificati "
    "dall'audit tecnico e dal self-test Windows).")


def _selftest_quick_render_html(state: dict[str, Any]) -> str:
    rows = "".join(
        f"<tr><td>{'OK' if item.get('exit') == 0 else 'FAIL'}</td>"
        f"<td>{html_module.escape(str(item.get('name', '')))}</td>"
        f"<td>{html_module.escape(str(item.get('detail', '')))} "
        f"{html_module.escape(str(item.get('error', '')))}</td></tr>"
        for item in state.get("steps", [])
        if isinstance(item, dict))
    return (
        "<!doctype html><meta charset=utf-8>"
        "<title>MUSE//CONTROL self-test quick</title>"
        f"<h1>Self-test quick "
        f"{html_module.escape(str(state.get('status', '')))}</h1>"
        f"<p>{html_module.escape(str(state.get('summary', '')))}</p>"
        f"<p>{html_module.escape(str(state.get('scope', '')))}</p>"
        f"<p>Versione "
        f"{html_module.escape(str(state.get('app_version', '')))} · "
        f"fonte {html_module.escape(str(state.get('source', '')))} · "
        f"avvio {html_module.escape(str(state.get('started_at', '')))}"
        f" · finito "
        f"{html_module.escape(str(state.get('finished_at') or '-'))} · "
        f"report "
        f"{html_module.escape(str(state.get('report_dir', '')))}</p>"
        f"<table>{rows}</table>")


def _selftest_quick_render_txt(state: dict[str, Any]) -> str:
    lines = [
        f"MUSE//CONTROL self-test quick {state.get('status')}",
        str(state.get("summary") or ""),
        str(state.get("scope") or ""),
        f"versione={state.get('app_version')} "
        f"fonte={state.get('source')} root={state.get('root')}",
        f"started_at={state.get('started_at')} "
        f"finished_at={state.get('finished_at')} "
        f"updated_at={state.get('updated_at')}",
        f"steps={state.get('steps_passed')}/"
        f"{state.get('steps_total')} OK, "
        f"{state.get('steps_failed')} FAIL",
        f"report_dir={state.get('report_dir')}",
        f"mode={state.get('mode')} safety={state.get('safety')}",
    ]
    for item in state.get("steps", []):
        if isinstance(item, dict):
            lines.append(
                f"[{'OK' if item.get('exit') == 0 else 'FAIL'}] "
                f"{item.get('name')} {item.get('detail', '')} "
                f"{item.get('error', '')}".rstrip())
    return "\n".join(lines) + "\n"


def _selftest_quick_refresh(state: dict[str, Any]) -> None:
    steps = [item for item in state.get("steps", [])
             if isinstance(item, dict)]
    passed = sum(1 for item in steps if item.get("exit") == 0)
    failed = sum(1 for item in steps if item.get("exit") != 0)
    status = str(state.get("status") or "running")
    state["steps_total"] = len(steps)
    state["steps_passed"] = passed
    state["steps_failed"] = failed
    state["failed_steps"] = [str(item.get("name")) for item in steps
                             if item.get("exit") != 0][:20]
    state["terminal"] = status in {"pass", "fail", "crash",
                                   "interrupted"}
    state["running"] = status == "running"
    state["summary"] = (
        f"Self-test quick {status}: {passed} OK, {failed} FAIL, "
        f"{len(steps)} steps recorded · report "
        f"{state.get('report_dir')}")


def _selftest_quick_write(out: Path, state: dict[str, Any]) -> None:
    """Scrittura atomica SOLO nella cartella report dichiarata."""
    state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    state["heartbeat_at"] = time.time()
    _selftest_quick_refresh(state)
    payloads = (
        ("report.json", json.dumps(state, indent=2,
                                   ensure_ascii=False, default=str)),
        ("report.html", _selftest_quick_render_html(state)),
        ("report.txt", _selftest_quick_render_txt(state)),
    )
    for name, payload in payloads:
        tmp = out / (name + ".tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, out / name)


def run_selftest_quick(report_dir: str | Path | None = None, *,
                       app_version: str = "",
                       app_root: str | Path | None = None,
                       source: str = "server") -> dict[str, Any]:
    """Report self-test quick verificabile, generato server-side.

    Nessun input fisico/semantico, nessuna chat, nessuna app aperta:
    solo verifiche in-process e scrittura atomica di
    report.json/html/txt nella cartella report dichiarata (argomento
    esplicito, oppure prima candidata scrivibile di
    ``selftest_report_candidates``). Lo stato finale e' terminale e
    rileggibile da ``selftest_status``; il ritorno e' quello stato
    piu' ``generated``/file/side-effects dichiarati.
    """
    root = Path(app_root).expanduser() if app_root else \
        Path(__file__).resolve().parents[1]
    candidates = selftest_report_candidates(report_dir)
    if report_dir:
        candidates = candidates[:1]
    with _SELFTEST_QUICK_LOCK:
        out: Path | None = None
        state: dict[str, Any] = {}
        last_error: Exception | None = None
        for candidate in candidates:
            state = {
                "status": "running", "ok": None, "mode": "quick",
                "source": str(source or "server"),
                "scope": SELFTEST_QUICK_SCOPE,
                "app_version": str(app_version or ""),
                "root": str(root), "python_executable": sys.executable,
                "python": sys.version, "platform": platform.platform(),
                "system": platform.system(), "pid": os.getpid(),
                "report_dir": str(candidate),
                "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "finished_at": None, "error": None, "steps": [],
                "current_step": None, "last_step": None,
                "terminal": False, "running": True,
                "report_html": str(candidate / "report.html"),
                "report_json": str(candidate / "report.json"),
                "report_txt": str(candidate / "report.txt"),
                "safety": {
                    "input": False, "physical_input": False,
                    "semantic_input": False, "chat_input": False,
                    "apps_opened": False,
                    "writes": "solo cartella report dichiarata "
                              "(report.json/html/txt)",
                    "write_files": ["report.json", "report.html",
                                    "report.txt"],
                    "screenshot_on_disk": False},
            }
            try:
                candidate.mkdir(parents=True, exist_ok=True)
                # Stub immediato: il report esiste anche se uno step
                # esplode; una candidata non scrivibile passa alla
                # successiva SOLO senza report_dir esplicito.
                _selftest_quick_write(candidate, state)
                out = candidate
                break
            except OSError as exc:
                last_error = exc
                continue
        if out is None:
            raise WorkspaceError(
                "nessuna cartella report self-test scrivibile tra: "
                + "; ".join(str(path) for path in candidates)
                + (f" ({last_error})" if last_error else ""),
                "selftest_report_unwritable", 500)

        def step(name: str, ok: bool, detail: str = "",
                 error: str = "") -> None:
            started = time.monotonic()
            state["current_step"] = name
            state["steps"].append({
                "name": name, "required": True,
                "exit": 0 if ok else 1, "detail": detail,
                "error": error,
                "seconds": round(time.monotonic() - started, 3)})
            state["last_step"] = name
            state["current_step"] = None
            _selftest_quick_write(out, state)

        windows = platform.system() == "Windows"
        step("piattaforma-dichiarata", True,
             f"sistema={platform.system()} "
             f"python={sys.version.split()[0]}"
             + ("" if windows else
                " (non Windows: DXGI/WASAPI/UIA non verificati "
                "dal quick, dichiarati fuori scope)"))
        step("python", sys.version_info >= (3, 10),
             f"python {sys.version.split()[0]} "
             f"({sys.executable})",
             "" if sys.version_info >= (3, 10)
             else "serve Python >= 3.10")
        try:
            import muse_contract
            actions = set(getattr(muse_contract, "ACTION_CONTRACTS",
                                  {}) or {})
            contract_ok = {"selftest_status", "audit_start",
                           "audit_status"} <= actions
            step("moduli-contratto", contract_ok,
                 f"azioni contratto={len(actions)} "
                 f"contract_version="
                 f"{getattr(muse_contract, 'CONTRACT_VERSION', '?')}",
                 "" if contract_ok else
                 "azioni selftest/audit assenti dal contratto")
        except Exception as exc:
            step("moduli-contratto", False, "", repr(exc))
        system_blocked = not path_policy(
            r"C:\Windows\System32\muse-selftest-probe.txt",
            "write")["allowed"]
        registry_blocked = bool(registry_modification_reason(
            "reg add HKCU\\Software\\MuseSelftestProbe /f"))
        step("policy-percorsi-registro",
             system_blocked and registry_blocked,
             f"scrittura System32 bloccata={system_blocked} "
             f"registro bloccato={registry_blocked} (dry-run)")
        markers = [name for name in ("src/agent.py",
                                     "src/muse_agent_audit.py",
                                     "src/muse_workspace.py")
                   if (root / name).is_file()]
        step("cartella-app", root.is_dir() and bool(markers),
             f"app_root={root} marker={','.join(markers) or 'nessuno'}",
             "" if root.is_dir() and markers else
             "cartella app/marker backend non trovati")
        step("report-scrivibile", True,
             f"report_dir={out} file=report.json,report.html,"
             "report.txt (scrittura atomica, stub gia' presente)")
        ok = all(item.get("exit") == 0 for item in state["steps"])
        state["status"] = "pass" if ok else "fail"
        state["ok"] = ok
        state["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        state["current_step"] = None
        _selftest_quick_write(out, state)
        result = selftest_status(
            out, expected_app_version=app_version)
        result.update({
            "generated": True, "generated_by": str(source or "server"),
            "mode": "quick", "source": str(source or "server"),
            "scope": SELFTEST_QUICK_SCOPE,
            "generated_files": [str(out / name) for name in
                                ("report.json", "report.html",
                                 "report.txt")],
            "side_effects": {
                "physical_input": False, "semantic_input": False,
                "chat_input": False, "apps_opened": False,
                "file_writes": True,
                "write_scope": "solo cartella report dichiarata",
                "report_dir": str(out),
                "write_files": ["report.json", "report.html",
                                "report.txt"]},
        })
        return result


def hash_file(path: str | Path, chunk_bytes: int = 1 << 20,
              max_bytes: int | None = None) -> str:
    """sha256 streaming; con ``max_bytes`` un file cresciuto oltre il
    tetto (race con lo stat precedente) solleva invece di leggere
    senza limite oltre deadline/budget dichiarati."""
    digest = hashlib.sha256()
    total = 0
    with open(path, "rb") as handle:
        if not stat_module.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(f"non è un file regolare: {path}")
        for chunk in iter(lambda: handle.read(chunk_bytes), b""):
            total += len(chunk)
            if max_bytes is not None and total > max_bytes:
                raise OSError(
                    f"file oltre il tetto hash di {max_bytes} byte")
            digest.update(chunk)
    return digest.hexdigest()


def decode_text_bytes(
        data: bytes, *, allow_lossy_utf8: bool = False,
        truncated: bool = False) -> tuple[str, str, bool] | None:
    """Byte -> (testo, encoding, lossy) o None se binario vero.

    desktop.ini Windows e' UTF-16LE con BOM FF FE (o senza BOM:
    NUL a posizioni dispari) e veniva rifiutato come binario dal
    controllo NUL. Qui: BOM UTF-16LE/BE e UTF-8, euristica NUL per
    UTF-16 senza BOM (NUL dominanti su una parita', quasi assenti
    sull'altra, decode strict, testo stampabile), altrimenti UTF-8.
    Un binario con NUL sparsi o controlli decodificati resta None.
    ``truncated`` = prefisso cappato: l'ultimo byte/code-unit
    incompleto viene scartato, non dichiarato binario.
    UTF-8 invalido: UnicodeDecodeError, o replace+lossy se chiesto.
    """
    if not data:
        return "", "utf-8", False
    encoding = None
    payload = data
    if data.startswith(b"\xff\xfe"):
        encoding, payload = "utf-16-le", data[2:]
    elif data.startswith(b"\xfe\xff"):
        encoding, payload = "utf-16-be", data[2:]
    elif data.startswith(b"\xef\xbb\xbf"):
        encoding, payload = "utf-8-sig", data[3:]
    elif b"\x00" in data[:8_192]:
        sample = data[:8_192]
        pairs = len(sample) // 2
        if pairs < 2:
            return None
        even_nul = sample[0::2].count(0)
        odd_nul = sample[1::2].count(0)
        if odd_nul >= pairs * 0.5 and even_nul <= pairs * 0.05:
            encoding = "utf-16-le"
        elif even_nul >= pairs * 0.5 and odd_nul <= pairs * 0.05:
            encoding = "utf-16-be"
        else:
            return None
    if encoding in ("utf-16-le", "utf-16-be"):
        dropped = bool(truncated and len(payload) % 2)
        raw = payload[:len(payload) - (len(payload) % 2)] \
            if truncated else payload
        if len(raw) % 2:
            return None
        try:
            text = raw.decode(encoding, errors="strict")
        except UnicodeDecodeError:
            if not truncated or not raw:
                return None
            try:
                # Surrogato alto pendente a fine prefisso cappato.
                text = raw[:-2].decode(encoding, errors="strict")
                dropped = True
            except UnicodeDecodeError:
                return None
        if "\x00" in text:
            return None
        controls = sum(1 for char in text
                       if ord(char) < 32 and char not in "\t\r\n")
        if controls > max(2, len(text) * 0.02):
            return None
        return text, encoding, dropped
    codec = "utf-8-sig" if encoding == "utf-8-sig" else "utf-8"
    try:
        return payload.decode("utf-8", errors="strict"), codec, False
    except UnicodeDecodeError:
        if truncated:
            cut = payload
            for _ in range(3):
                cut = cut[:-1]
                try:
                    return cut.decode("utf-8", errors="strict"), codec, True
                except UnicodeDecodeError:
                    continue
        if not allow_lossy_utf8:
            raise
        return (payload.decode("utf-8", errors="replace"), codec, True)


def newline_style(text: str) -> dict[str, Any]:
    crlf = text.count("\r\n"); rest = text.replace("\r\n", "")
    lf = rest.count("\n"); cr = rest.count("\r")
    kinds = [name for name, n in (("crlf", crlf), ("lf", lf), ("cr", cr)) if n]
    style = kinds[0] if len(kinds) == 1 else "mixed" if kinds else "none"
    return {"newline_style": style, "newline_crlf": crlf,
            "newline_lf": lf, "newline_cr": cr}


def _clamp(value: float, low: float, high: float) -> float:
    """Clamp che non esplode su NaN/inf/bool/stringhe dai payload:
    NaN e non-numerici -> low, +inf -> high, -inf -> low."""
    if isinstance(value, bool):
        return low
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return low
    if math.isnan(number):
        return low
    return max(low, min(high, number))


_ERROR_LINE = re.compile(
    r"(error|errore|exception|traceback|fail|fatal|warning|warn|"
    r"assert|panic|denied|not found|no such)", re.IGNORECASE)


def compact_output(text: str, max_chars: int = 12_000) -> dict[str, Any]:
    """Riduce un output lungo tenendo testa, righe d'errore e coda.

    Il cap è un tetto vero: ``len(text)`` del risultato non supera mai
    ``max_chars`` (marcatori inclusi). ``omitted_chars`` conta i
    caratteri originali non mostrati, marcatori esclusi.
    """
    if isinstance(max_chars, bool) or not isinstance(
            max_chars, (int, float)) or not math.isfinite(float(max_chars)):
        max_chars = 12_000
    max_chars = int(_clamp(int(max_chars), 200, 200_000))
    text = text if isinstance(text, str) else str(text)
    if len(text) <= max_chars:
        return {"text": text, "truncated": False, "complete": True,
                "original_chars": len(text), "total_chars": len(text),
                "shown_chars": len(text), "omitted_chars": 0,
                "cap_chars": max_chars, "truncated_reason": ""}
    marker = "\n[... omessi {n} caratteri ...]\n"
    # Riserva per due marcatori con il conteggio più lungo possibile.
    reserve = 2 * len(marker.format(n=len(text)))
    budget = max(0, max_chars - reserve)
    head_n = budget // 4
    tail_n = budget // 2
    mid_budget = budget - head_n - tail_n
    head, tail = text[:head_n], text[-tail_n:] if tail_n else ""
    middle = text[head_n:len(text) - tail_n if tail_n else len(text)]
    picked: list[str] = []
    seen: set[str] = set()
    used = 0
    for line in middle.splitlines():
        if used >= mid_budget:
            break
        if _ERROR_LINE.search(line) and line not in seen:
            seen.add(line)
            piece = line[:max(0, min(300, mid_budget - used - 1))]
            if not piece:
                break
            picked.append(piece)
            used += len(piece) + 1
    mid_text = "\n".join(picked)
    kept = head_n + tail_n + len(mid_text)
    omitted = max(0, len(text) - kept)
    parts = [head, marker.format(n=omitted)]
    if mid_text:
        parts += [mid_text, marker.format(n=omitted)]
    parts.append(tail)
    shown = "".join(parts)
    if len(shown) > max_chars:  # difensivo: il cap non si supera mai
        shown = shown[:max_chars]
    return {"text": shown, "truncated": True, "complete": False,
            "original_chars": len(text), "total_chars": len(text),
            "shown_chars": len(shown),
            "omitted_chars": omitted, "cap_chars": max_chars,
            "truncated_reason": f"limite {max_chars} caratteri"}


class _StreamBuffer:
    """Buffer circolare testuale con offset assoluti monotoni.

    Chunk in deque: appendere una riga non ricopia tutto il buffer
    (262k caratteri) come faceva ``(text + chunk)[-cap:]`` a ogni
    append di un job loquace; il join avviene solo in lettura.
    """

    __slots__ = ("_chunks", "_retained", "total", "_cap", "_lock")

    def __init__(self, cap: int) -> None:
        self._chunks: deque[str] = deque()
        self._retained = 0
        self.total = 0
        self._cap = max(1, int(cap))
        self._lock = threading.Lock()

    def append(self, chunk: str) -> None:
        if not chunk:
            return
        with self._lock:
            self.total += len(chunk)
            if len(chunk) >= self._cap:
                self._chunks.clear()
                self._chunks.append(chunk[-self._cap:])
                self._retained = self._cap
                return
            self._chunks.append(chunk)
            self._retained += len(chunk)
            while self._retained > self._cap:
                excess = self._retained - self._cap
                first = self._chunks[0]
                if len(first) <= excess:
                    self._chunks.popleft()
                    self._retained -= len(first)
                else:
                    self._chunks[0] = first[excess:]
                    self._retained -= excess

    def _joined(self) -> str:
        return "".join(self._chunks)

    def read_from(self, offset: int) -> dict[str, Any]:
        offset = max(0, int(offset))
        with self._lock:
            base = self.total - self._retained
            start = max(offset, base)
            return {
                "text": self._joined()[start - base:],
                "next_offset": self.total,
                "dropped_chars": max(0, base - offset),
            }

    def tail(self, chars: int) -> str:
        chars = max(0, min(int(chars), self._cap))
        with self._lock:
            return self._joined()[-chars:] if chars > 0 else ""


class _Job:
    __slots__ = ("job_id", "argv", "cwd", "process", "stdout", "stderr",
                 "started_at", "finished_at", "returncode", "timed_out",
                 "cancelled", "timeout", "label", "pump_threads",
                 "output_drained")

    def __init__(self, job_id: str, argv: list[str], cwd: str,
                 process: subprocess.Popen, timeout: float,
                 label: str) -> None:
        self.job_id = job_id
        self.argv = argv
        self.cwd = cwd
        self.process = process
        self.stdout = _StreamBuffer(MAX_JOB_OUTPUT_CHARS)
        self.stderr = _StreamBuffer(MAX_JOB_OUTPUT_CHARS)
        self.started_at = time.time()
        self.finished_at: float | None = None
        self.returncode: int | None = None
        self.timed_out = False
        self.cancelled = False
        self.timeout = timeout
        self.label = label
        self.pump_threads: list[threading.Thread] = []
        self.output_drained = False

    @property
    def running(self) -> bool:
        return self.returncode is None


def _kill_tree(process: subprocess.Popen) -> None:
    """Termina il processo e i figli (gruppo POSIX / taskkill Windows)."""
    if process.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True, timeout=15, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
        if process.poll() is None:
            process.kill()
        return
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        process.terminate()

    def escalate() -> None:
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                process.kill()

    threading.Thread(target=escalate, daemon=True).start()


def resolve_tool_executable(name: str,
                            cwd: str | Path | None = None) -> str | None:
    """Eseguibile da PATH ripulito, mai dalla cartella di lavoro.

    Su Windows CreateProcess cerca prima nella cwd del processo figlio:
    un repo con ``git.exe``/``npm.cmd`` dentro eseguirebbe quello al
    posto dello strumento vero anche per azioni di sola lettura
    (snapshot/git_status). Qui il nome nudo viene risolto in percorso
    assoluto saltando voci PATH vuote/relative e la cwd stessa.
    """
    text = str(name or "").strip()
    if not text:
        return None
    if os.sep in text or "/" in text:
        candidate = Path(text).expanduser()
        return str(candidate) if candidate.is_file() else None
    cwd_resolved = None
    if cwd is not None:
        try:
            cwd_resolved = Path(cwd).resolve()
        except OSError:
            cwd_resolved = None
    clean_dirs = []
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry or entry == ".":
            continue
        folder = Path(entry).expanduser()
        if not folder.is_absolute():
            continue
        try:
            if cwd_resolved is not None and \
                    folder.resolve() == cwd_resolved:
                continue
        except OSError:
            continue
        clean_dirs.append(str(folder))
    return shutil.which(text, path=os.pathsep.join(clean_dirs))


class JobManager:
    """Job in background: argv senza shell, output incrementale, prune.

    ``allowed_executables`` (opzionale) è una allowlist di nomi basename
    (es. ``{"python", "pytest", "npm", "git"}``): se presente, tutto il
    resto viene rifiutato prima dell'avvio.
    """

    def __init__(self, max_concurrent: int = MAX_JOBS_CONCURRENT,
                 max_retained: int = MAX_JOBS_RETAINED,
                 allowed_executables: Iterable[str] | None = None) -> None:
        self.max_concurrent = int(_clamp(max_concurrent, 1, MAX_JOBS_CONCURRENT))
        self.max_retained = int(_clamp(max_retained, 1, MAX_JOBS_RETAINED))
        self.allowed = (
            {name.lower() for name in allowed_executables}
            if allowed_executables is not None else None)
        self._jobs: dict[str, _Job] = {}
        self._counter = 0
        self._boot_id = uuid.uuid4().hex[:8]
        self._starting = 0  # slot riservati: Popen è fuori dal lock
        self._lock = threading.Lock()

    # -- avvio -------------------------------------------------------------
    def start(self, argv: Sequence[str], cwd: str | Path,
              timeout: float = 300.0, label: str = "",
              env_extra: dict[str, str] | None = None) -> dict[str, Any]:
        cwd_path = Path(cwd)
        clean = self._validate_argv(argv, cwd=cwd_path)
        if not cwd_path.is_dir():
            raise WorkspaceError(f"Cartella job inesistente: {cwd}",
                                 "job_cwd_missing", 404)
        timeout = float(_clamp(timeout, 1.0, MAX_JOB_SECONDS))
        with self._lock:
            self._prune_locked(ttl_seconds=3600)
            running = sum(1 for job in self._jobs.values() if job.running) \
                + self._starting
            if running >= self.max_concurrent:
                raise WorkspaceError(
                    f"Troppi job attivi ({running}/{self.max_concurrent})",
                    "job_limit", 429)
            # Riserva lo slot prima di rilasciare il lock: due start
            # concorrenti non devono entrambi passare il controllo e
            # superare max_concurrent durante il Popen.
            self._starting += 1
            self._counter += 1
            job_id = f"job-{self._boot_id}-{self._counter}"
        env = {key: value for key, value in os.environ.items()
               if key != "MUSE_CONTROL_AGENT_TOKEN"}
        env.setdefault("PYTHONUNBUFFERED", "1")
        env.setdefault("NO_COLOR", "1")
        for key, value in (env_extra or {}).items():
            if key == "MUSE_CONTROL_AGENT_TOKEN":
                continue  # il token non rientra dai figli, mai
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                env[key] = str(value)[:4_096]
        popen_kwargs: dict[str, Any] = {}
        if os.name == "nt":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True
        try:
            process = subprocess.Popen(
                clean, cwd=str(cwd_path), env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL, **popen_kwargs)
        except OSError as exc:
            with self._lock:
                self._starting -= 1
            raise WorkspaceError(f"Avvio job fallito: {exc}",
                                 "job_start_failed", 500) from exc
        job = _Job(job_id, clean, str(cwd_path), process, timeout,
                   label or Path(clean[0]).name)
        with self._lock:
            self._jobs[job_id] = job
            self._starting -= 1
        for stream, buffer in ((process.stdout, job.stdout),
                               (process.stderr, job.stderr)):
            thread = threading.Thread(
                target=self._pump, args=(job, stream, buffer), daemon=True)
            job.pump_threads.append(thread)
            thread.start()
        threading.Thread(target=self._watch, args=(job,), daemon=True).start()
        return {"job_id": job_id, "label": job.label, "running": True,
                "terminal_state": "running",
                "process_terminated": False, "pid": process.pid,
                "elapsed_seconds": 0.0,
                "progress": {"running": True, "elapsed_seconds": 0.0,
                             "timeout_seconds": timeout,
                             "progress_percent": 0.0},
                "timeout_seconds": timeout}

    def _validate_argv(self, argv: Sequence[str],
                       cwd: str | Path | None = None) -> list[str]:
        if isinstance(argv, (str, bytes)) or not argv:
            raise WorkspaceError("argv deve essere una lista non vuota "
                                 "(niente shell)", "job_argv_invalid")
        if len(argv) > MAX_ARGV_ITEMS:
            raise WorkspaceError(f"argv oltre {MAX_ARGV_ITEMS} elementi",
                                 "job_argv_invalid")
        clean = []
        for item in argv:
            text = str(item)
            if "\x00" in text or len(text) > MAX_ARGV_ITEM_CHARS:
                raise WorkspaceError("Elemento argv non valido",
                                     "job_argv_invalid")
            clean.append(text)
        exe = clean[0]
        base = Path(exe.replace("\\", "/")).name.lower()
        for suffix in (".exe", ".cmd", ".bat", ".com"):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
                break
        if self.allowed is not None and base not in self.allowed:
            raise WorkspaceError(f"Eseguibile non consentito: {base}",
                                 "job_executable_denied", 403)
        if os.sep not in exe and "/" not in exe and "\\" not in exe:
            # Nome nudo -> percorso assoluto da PATH ripulito: mai
            # l'eseguibile omonimo piantato nella cwd del job.
            resolved = resolve_tool_executable(exe, cwd=cwd)
            if resolved is None:
                raise WorkspaceError(f"Eseguibile non trovato: {exe}",
                                     "job_executable_missing", 404)
            clean[0] = resolved
        return clean

    @staticmethod
    def _pump(job: _Job, stream: Any, buffer: _StreamBuffer) -> None:
        try:
            while True:
                chunk = stream.read1(65_536) if hasattr(stream, "read1") \
                    else stream.read(65_536)
                if not chunk:
                    break
                buffer.append(chunk.decode("utf-8", errors="replace"))
        except (OSError, ValueError):
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def _watch(self, job: _Job) -> None:
        try:
            returncode = job.process.wait(timeout=job.timeout)
        except subprocess.TimeoutExpired:
            job.timed_out = True
            _kill_tree(job.process)
            try:
                returncode = job.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                job.process.kill()
                returncode = job.process.wait()
        for thread in job.pump_threads:
            thread.join(timeout=5)
        job.output_drained = all(
            not thread.is_alive() for thread in job.pump_threads)
        job.finished_at = time.time()
        job.returncode = returncode

    # -- stato / controllo ---------------------------------------------------
    def _get(self, job_id: str) -> _Job:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise WorkspaceError(f"Job non trovato: {job_id}",
                                 "job_not_found", 404)
        return job

    def status(self, job_id: str, stdout_offset: int = 0,
               stderr_offset: int = 0, tail_chars: int = 0) -> dict[str, Any]:
        """Output nuovo dagli offset dati; ``tail_chars`` aggiunge la coda."""
        job = self._get(job_id)
        stdout_offset = int(_clamp(stdout_offset, 0, 10**15))
        stderr_offset = int(_clamp(stderr_offset, 0, 10**15))
        tail_chars = int(_clamp(tail_chars, 0, MAX_JOB_OUTPUT_CHARS))
        out = job.stdout.read_from(stdout_offset)
        err = job.stderr.read_from(stderr_offset)
        elapsed_seconds = round(
            (job.finished_at or time.time()) - job.started_at, 3)
        if job.running:
            terminal_state = "running"
        elif job.cancelled:
            terminal_state = "cancelled"
        elif job.timed_out:
            terminal_state = "timed_out"
        else:
            terminal_state = "completed" if job.returncode == 0 \
                else "failed"
        result: dict[str, Any] = {
            "job_id": job.job_id, "label": job.label,
            "running": job.running, "returncode": job.returncode,
            "timed_out": job.timed_out, "cancelled": job.cancelled,
            "terminal_state": terminal_state,
            "process_terminated": not job.running,
            "pid": job.process.pid,
            "timeout_seconds": job.timeout,
            "elapsed_seconds": elapsed_seconds,
            "progress": {
                "running": job.running,
                "terminal_state": terminal_state,
                "elapsed_seconds": elapsed_seconds,
                "timeout_seconds": job.timeout,
                "progress_percent": min(100.0, round(
                    100.0 * elapsed_seconds / job.timeout, 1))
                    if job.timeout else None},
            "elapsed_ms": int(((job.finished_at or time.time())
                               - job.started_at) * 1000),
            "stdout": out["text"], "stdout_next_offset": out["next_offset"],
            "stderr": err["text"], "stderr_next_offset": err["next_offset"],
            "dropped_chars": out["dropped_chars"] + err["dropped_chars"],
            "truncated": bool(out["dropped_chars"]
                              or err["dropped_chars"]),
            "truncated_reason": (
                "output job oltre il buffer circolare: caratteri "
                "più vecchi persi e dichiarati in dropped_chars"
                if out["dropped_chars"] or err["dropped_chars"] else ""),
            # Completo = finito E niente output perso: prima era True
            # anche a job in esecuzione (solo "niente dropped").
            "output_drained": bool(job.output_drained),
            "complete": bool(not job.running and job.output_drained
                             and not out["dropped_chars"]
                             and not err["dropped_chars"]),
            "cap_chars_per_stream": MAX_JOB_OUTPUT_CHARS,
        }
        if tail_chars > 0:
            result["stdout_tail"] = job.stdout.tail(tail_chars)
            result["stderr_tail"] = job.stderr.tail(tail_chars)
        return result

    def wait(self, job_id: str, timeout: float | None = None) -> dict[str, Any]:
        job = self._get(job_id)
        wait_seconds = (float(_clamp(timeout, 0.0, MAX_JOB_SECONDS + 60))
                        if timeout is not None else job.timeout + 15)
        deadline = time.monotonic() + wait_seconds
        while job.running and time.monotonic() < deadline:
            time.sleep(0.02)
        return self.status(job_id)

    def cancel(self, job_id: str) -> dict[str, Any]:
        # v43 idempotente: sconosciuto/finito = already_gone, mai 404.
        # v48: cancelled True solo a terminazione verificata entro
        # 5 s (l'escalation POSIX SIGTERM->SIGKILL e' a 3 s); se il
        # processo resta vivo, stato esplicito non verificato.
        try:
            job = self._get(job_id)
        except Exception:
            return {"job_id": job_id, "cancelled": False,
                    "cancel_requested": True,
                    "already_gone": True, "running": False,
                    "terminal_state": "not_found",
                    "process_terminated": True, "verified": True,
                    "success": True,
                    "summary": f"Job {job_id} gia assente"}
        if not job.running:
            return {"job_id": job_id, "cancelled": False,
                    "cancel_requested": True,
                    "already_gone": True, "running": False,
                    "terminal_state": "already_finished",
                    "process_terminated": True, "verified": True,
                    "success": True,
                    "summary": f"Job {job_id} gia terminato",
                    "returncode": job.returncode,
                    "exit_code": job.returncode}
        job.cancelled = True
        _kill_tree(job.process)
        deadline = time.monotonic() + 5.0
        while job.process.poll() is None and \
                time.monotonic() < deadline:
            time.sleep(0.02)
        terminated = job.process.poll() is not None
        if not terminated:
            try:
                job.process.kill()
            except OSError:
                pass
            deadline = time.monotonic() + 2.0
            while job.process.poll() is None and \
                    time.monotonic() < deadline:
                time.sleep(0.02)
            terminated = job.process.poll() is not None
        return {"job_id": job_id, "cancelled": terminated,
                "cancel_requested": True,
                "running": not terminated,
                "terminal_state": "cancelled" if terminated
                    else "cancel_requested_unverified",
                "process_terminated": terminated,
                "process_tree_killed": terminated,
                "verified": terminated,
                "success": terminated, "complete": terminated,
                "returncode": job.process.returncode,
                "exit_code": job.process.returncode,
                "pid": job.process.pid,
                "summary": f"Job {job_id} annullato: albero terminato "
                           "e verificato" if terminated else
                           f"Job {job_id}: annullamento richiesto ma "
                           "processo NON verificato terminato"}

    def list_jobs(self) -> dict[str, Any]:
        with self._lock:
            jobs = list(self._jobs.values())
        return {"total": len(jobs), "shown": len(jobs), "omitted": 0,
                "truncated": False, "truncated_reason": "",
                "complete": True, "jobs": [{
            "job_id": job.job_id, "label": job.label,
            "running": job.running, "returncode": job.returncode,
            "timed_out": job.timed_out, "cancelled": job.cancelled,
            "terminal_state": "running" if job.running else
                "cancelled" if job.cancelled else
                "timed_out" if job.timed_out else
                "completed" if job.returncode == 0 else "failed",
            "timeout_seconds": job.timeout,
            "elapsed_ms": int(((job.finished_at or time.time())
                               - job.started_at) * 1000),
        } for job in jobs]}

    def prune(self, ttl_seconds: float = 3600.0) -> dict[str, Any]:
        with self._lock:
            removed = self._prune_locked(ttl_seconds)
            retained = len(self._jobs)
        return {"pruned_jobs": removed, "retained_jobs": retained}

    def _prune_locked(self, ttl_seconds: float) -> int:
        now = time.time()
        finished = [job for job in self._jobs.values() if not job.running]
        removed = 0
        for job in finished:
            if job.finished_at and now - job.finished_at > ttl_seconds:
                del self._jobs[job.job_id]
                removed += 1
        excess = len(self._jobs) - self.max_retained
        if excess > 0:
            finished = sorted(
                (j for j in self._jobs.values() if not j.running),
                key=lambda j: j.finished_at or 0)
            for job in finished[:excess]:
                del self._jobs[job.job_id]
                removed += 1
        return removed



_GIT_STATUS_LABELS = {
    "M": "modificato", "A": "aggiunto", "D": "eliminato",
    "R": "rinominato", "C": "copiato", "U": "conflitto",
    "?": "non tracciato", "!": "ignorato", "T": "tipo cambiato",
}


def parse_git_status_porcelain(text: str) -> dict[str, Any]:
    """Porcelain v1 (-z o newline) -> stato strutturato, mai grezzo.

    ``changed`` resta la lista compatta di percorsi (compatibilità),
    ``entries`` porta status index/worktree per file, con conteggi
    staged/unstaged/untracked/conflicted e totali/cap coerenti.
    """
    raw_entries: list[tuple[str, str, str | None]] = []
    branch_line = ""
    if "\x00" in text:
        fields = text.split("\x00")
        index = 0
        while index < len(fields):
            field = fields[index]
            index += 1
            if not field:
                continue
            if field.startswith("## "):
                branch_line = field[3:]
                continue
            status, path = field[:2], field[3:]
            original = None
            if status[:1] in "RC" or status[1:2] in "RC":
                # In -z il percorso originale è il campo successivo.
                if index < len(fields):
                    original = fields[index]
                    index += 1
            raw_entries.append((status, path, original))
    else:
        for line in text.splitlines():
            if line.startswith("## "):
                branch_line = line[3:]
            elif len(line) >= 3:
                status, path = line[:2], line[3:]
                original = None
                if " -> " in path:
                    original, path = path.split(" -> ", 1)
                raw_entries.append((status, path.strip('"'), original))
    branch = upstream = ""
    ahead = behind = None
    if branch_line:
        head = branch_line.split(" [", 1)[0]
        if "..." in head:
            branch, upstream = head.split("...", 1)
        elif head.startswith("No commits yet on "):
            branch = head[len("No commits yet on "):]
        elif head.startswith("HEAD (no branch)"):
            branch = ""
        else:
            branch = head
        match = re.search(r"ahead (\d+)", branch_line)
        ahead = int(match.group(1)) if match else (0 if upstream else None)
        match = re.search(r"behind (\d+)", branch_line)
        behind = int(match.group(1)) if match else (0 if upstream else None)
    entries: list[dict[str, Any]] = []
    counts: Counter[str] = Counter()
    staged = unstaged = untracked = conflicted = 0
    for status, path, original in raw_entries:
        index_status = status[:1] or " "
        worktree_status = status[1:2] or " "
        counts[status.strip() or "?"] += 1
        is_untracked = status == "??"
        is_conflict = "U" in status or status in {"AA", "DD"}
        if is_untracked:
            untracked += 1
        elif is_conflict:
            pass  # conflitto contato una volta, non staged+unstaged
        else:
            if index_status not in " ?":
                staged += 1
            if worktree_status not in " ?":
                unstaged += 1
        if is_conflict:
            conflicted += 1
        label_code = ("?" if is_untracked else
                      index_status if index_status not in " " else
                      worktree_status)
        entries.append({
            "path": path, "original_path": original,
            "status": status, "index_status": index_status,
            "worktree_status": worktree_status,
            "label": _GIT_STATUS_LABELS.get(label_code, label_code),
            "staged": bool(not is_untracked and not is_conflict
                           and index_status not in " ?"),
            "unstaged": bool(not is_untracked and not is_conflict
                             and worktree_status not in " ?"),
            "untracked": is_untracked, "conflicted": is_conflict,
        })
    total = len(entries)
    cap = 50
    shown_entries = entries[:cap]
    summary_bits = []
    if staged:
        summary_bits.append(f"{staged} in stage")
    if unstaged:
        summary_bits.append(f"{unstaged} modificati non in stage")
    if untracked:
        summary_bits.append(f"{untracked} non tracciati")
    if conflicted:
        summary_bits.append(f"{conflicted} in conflitto")
    if "[gone]" in branch_line:
        summary_bits.append("upstream sparito")
    return {
        "is_repository": True, "error_code": None,
        "diagnosis": None, "remediation": None, "error": None,
        "success": True, "exit_code": 0, "project_configured": True,
        "detached": branch_line.startswith("HEAD (no branch)"),
        "unborn": branch_line.startswith("No commits yet on "),
        "upstream_gone": "[gone]" in branch_line,
        "branch": branch, "upstream": upstream or None,
        "ahead": ahead, "behind": behind,
        "clean": total == 0 and "[gone]" not in branch_line,
        "summary": (f"Branch {branch or '(detached)'}: " +
                    (", ".join(summary_bits) if summary_bits
                     else "albero pulito")),
        "dirty_files": total,
        "changed_total": total, "total": total,
        "changed_shown": len(shown_entries), "shown": len(shown_entries),
        "changed_omitted": total - len(shown_entries),
        "omitted": total - len(shown_entries),
        "changed_cap": cap, "cap": cap,
        "changed_truncated": total > cap,
        "truncated": total > cap,
        "truncated_reason": (f"limite {cap} file cambiati mostrati"
                             if total > cap else ""),
        "complete": total <= cap,
        "status_counts": dict(counts),
        "counts": {"staged": staged, "unstaged": unstaged,
                   "untracked": untracked, "conflicted": conflicted,
                   "total": total},
        "staged": staged, "unstaged": unstaged,
        "untracked": untracked, "conflicted": conflicted,
        "entries": shown_entries,
        "changed": [entry["path"] for entry in shown_entries],
    }


def git_diagnosis(stderr: str, returncode: int | None,
                  path: str = "") -> dict[str, Any]:
    """Classificatore unico errori git EN+IT: mai non-repo inventato.

    Git Windows localizzato puo' ignorare LANGUAGE=C: varianti
    italiane incluse. is_repository False solo per non-repo certo;
    None (non determinato) per ogni altro errore.
    """
    text = str(stderr or "").lower()
    def hit(*needles: str) -> bool:
        return any(needle in text for needle in needles)
    if hit("not a git repository", "non è un repository git",
           "non e' un repository git", "non è un repository",
           "nessun repository git", "not a git repo"):
        return {"error_code": "not_a_repository",
                "diagnosis": "Cartella non è un repository Git",
                "remediation": None, "is_repository": False}
    if hit("permission denied", "access is denied", "accesso negato",
           "permesso negato", "autorizzazione negata") and not hit(
            "dubious ownership", "unsafe repository",
            "proprietà dubbia", "repository non sicuro"):
        return {"error_code": "permission",
                "diagnosis": "Permessi insufficienti per leggere il repository",
                "remediation": None, "is_repository": None}
    if hit("detected dubious ownership", "dubious ownership",
           "unsafe repository",
           "proprietà dubbia", "proprieta' dubbia",
           "repository non sicuro", "owned by someone else",
           "di proprietà di un altro", "di proprieta' di un altro"):
        return {"error_code": "dubious_ownership",
                "diagnosis": "Git rifiuta il repo per proprietà dubbia (safe.directory)",
                "remediation": ("Verifica il proprietario, poi eventualmente: "
                                f"git config --global --add safe.directory \"{path or '<repo>'}\" "
                                "(mai eseguito automaticamente)"),
                "is_repository": None}
    if hit("index.lock", "another git process",
           "un altro processo git", "unable to create '", "lock file"):
        return {"error_code": "index_locked",
                "diagnosis": "Indice Git bloccato (index.lock o altro processo Git attivo)",
                "remediation": ("Attendi la fine dell'altro processo Git; "
                                "rimuovi .git/index.lock solo se certo che "
                                "nessun Git è attivo (mai automatico)"),
                "is_repository": True}
    if hit("this operation must be run in a work tree",
           "bare repository", "repository bare",
           "operazione deve essere eseguita in un work tree",
           "albero di lavoro"):
        return {"error_code": "bare_repository",
                "diagnosis": "Repository bare: nessuna working tree per status/diff",
                "remediation": "Usa un clone con working tree o git -C <bare> log/show",
                "is_repository": True}
    if hit("permission denied", "access is denied", "accesso negato",
           "permesso negato", "autorizzazione negata",
           "operation not permitted", "operazione non consentita"):
        return {"error_code": "permission",
                "diagnosis": "Permessi insufficienti per leggere il repository",
                "remediation": None, "is_repository": None}
    if hit("not a directory", "non è una directory",
           "non e' una directory", "no such file or directory",
           "file o directory non esistente",
           "impossibile trovare il percorso", "cannot change to",
           "impossibile accedere"):
        return {"error_code": "path_missing",
                "diagnosis": "Percorso Git inesistente o non è una directory",
                "remediation": "Verifica il percorso indicato",
                "is_repository": None}
    if hit("bad object", "unknown revision", "oggetto non valido",
           "revisione sconosciuta", "bad revision",
           "ambiguous argument", "argomento ambiguo",
           "does not have any commits", "nessun commit",
           "your current branch", "ramo corrente"):
        return {"error_code": "bad_revision",
                "diagnosis": "Revisione/oggetto Git non valido o repo senza commit",
                "remediation": None, "is_repository": True}
    if hit("bad config", "bad numeric config", "index file corrupt",
           "loose object", "corrupt", "danneggiat",
           "configurazione non valida", "bad file", "empty file",
           "file vuoto", "loose object", "oggetto sciolto",
           "invalid object", "oggetto non valido",
           "unable to read", "impossibile leggere",
           "not a valid object", "head non valido", "bad head"):
        return {"error_code": "corrupt_or_config",
                "diagnosis": "Configurazione o repository Git danneggiato",
                "remediation": ("Verifica .git/config e integrità con "
                                "git fsck (mai riparato automaticamente)"),
                "is_repository": None}
    if hit("detached head", "head scollegato", "stato head scollegato"):
        return {"error_code": "detached_head",
                "diagnosis": "HEAD scollegato (detached HEAD)",
                "remediation": None, "is_repository": True}
    return {"error_code": "unknown",
            "diagnosis": f"Git fallito (codice {returncode}): stato non determinato",
            "remediation": None, "is_repository": None}


class Workspace:
    """Operazioni coding su PC intero, output compatti e veloci.

    ``roots`` è solo la base dei percorsi relativi: vuota/None = tutti i
    drive esistenti, nessuna cartella predefinita. I percorsi assoluti
    fuori dalle roots sono consentiti; la protezione è ``path_policy``.
    """

    def __init__(self, roots: Sequence[str | Path] | None = None, *,
                 enable_write: bool = False, enable_jobs: bool = False,
                 ignore_dirs: Iterable[str] | None = None,
                 allowed_executables: Iterable[str] | None = None) -> None:
        self.roots = [Path(root).expanduser().resolve() for root in roots] \
            if roots else all_drive_roots()
        self.enable_write = enable_write
        self.enable_jobs = enable_jobs
        self.ignore_dirs = frozenset(ignore_dirs) if ignore_dirs is not None \
            else DEFAULT_IGNORE_DIRS
        self.jobs = JobManager(allowed_executables=allowed_executables)

    # -- percorsi ------------------------------------------------------------
    @property
    def relative_base(self) -> str:
        """Base dichiarata dei percorsi relativi: la prima root/drive."""
        return (str(self.roots[0]) if self.roots else str(Path.home()))

    def resolve(self, raw_path: str | Path = ".") -> Path:
        """Risolve (relativo = ``relative_base``) senza confinare: PC intero.

        I symlink sono risolti qui, così il controllo di scrittura in
        ``_require_write_allowed`` vede la destinazione vera. Formati
        ambigui rifiutati invece di indovinati: drive-relative
        ``C:foo`` (dipende dalla cwd del drive), root-relative
        ``\\foo`` su Windows (dipende dal drive corrente), variabili
        d'ambiente non definite (``%FOO%``/``$FOO`` resterebbero
        letterali). Le variabili definite vengono espanse.
        """
        text = str(raw_path).strip()
        if not text:
            raise WorkspaceError(
                "Percorso mancante: nessuna cartella predefinita, "
                "scegli una cartella (es. C:\\)", "path_missing", 404)
        if "\x00" in text:
            raise WorkspaceError("Percorso con carattere NUL",
                                 "path_invalid")
        if re.match(r"^[a-zA-Z]:(?![\\/])", text):
            raise WorkspaceError(
                f"Percorso drive-relative ambiguo rifiutato: {text} "
                "(usa la forma assoluta C:\\...)", "path_ambiguous")
        if os.name == "nt" and re.match(r"^\\(?![\\?])", text):
            raise WorkspaceError(
                f"Percorso root-relative ambiguo rifiutato: {text} "
                "(indica il drive, es. C:\\...)", "path_ambiguous")
        # %VAR% espansa a mano (expandvars POSIX non la conosce);
        # $VAR/${VAR} via expandvars. Non definite: rifiuto, mai
        # percorso letterale con %...% dentro.
        def _expand_percent(match: re.Match) -> str:
            name = match.group(1)
            if name not in os.environ:
                raise WorkspaceError(
                    f"Variabile d'ambiente non definita nel percorso: "
                    f"%{name}%", "path_ambiguous")
            return os.environ[name]
        expanded = re.sub(r"%([A-Za-z_][A-Za-z0-9_]*)%",
                          _expand_percent, text)
        # $VAR solo a inizio percorso/componente: un $ dentro un nome
        # (es. $Recycle.Bin, file$1.txt) è un nome, non una variabile.
        def _expand_dollar(match: re.Match) -> str:
            name = match.group(2) or match.group(3)
            if name not in os.environ:
                raise WorkspaceError(
                    f"Variabile d'ambiente non definita nel percorso: "
                    f"${name}", "path_ambiguous")
            return match.group(1) + os.environ[name]
        expanded = re.sub(
            r"(^|[\\/])\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|"
            r"([A-Za-z_][A-Za-z0-9_]*))(?=[\\/]|$)",
            _expand_dollar, expanded)
        candidate = Path(expanded).expanduser()
        if not candidate.is_absolute():
            # Su POSIX un percorso Windows assoluto (C:\...) non è
            # assoluto per Path: resta relativo alla base, e la policy
            # lo riconosce comunque dal testo grezzo in scrittura.
            base = self.roots[0] if self.roots else Path.home()
            candidate = base / candidate
        return candidate.resolve()

    def _require_write_allowed(self, raw_path: str | Path,
                               resolved: Path,
                               operation: str = "write") -> None:
        for candidate in (raw_path, resolved):
            policy = path_policy(candidate, operation)
            if not policy["allowed"]:
                raise WorkspaceError(policy["reason"],
                                     "system_path_write_blocked", 403)

    def rel(self, path: Path) -> str:
        for root in self.roots:
            try:
                return path.relative_to(root).as_posix() or "."
            except ValueError:
                continue
        return str(path)

    def _require_write(self) -> None:
        if not self.enable_write:
            raise WorkspaceError("Scrittura disabilitata in questo workspace",
                                 "write_disabled", 403)

    # -- scansione condivisa ---------------------------------------------------
    def _walk(self, root: Path, deadline: float, max_files: int,
              state: dict[str, Any], stat_files: bool = True):
        """Genera (path, is_dir, size, mtime, depth) potando ignore/symlink.

        ``state`` accumula contatori onesti anche per ciò che NON viene
        visitato: cartelle potate, symlink saltati, cartelle illeggibili
        e voci sparite/illeggibili durante la scansione. Niente sort per
        cartella e, con ``stat_files=False``, niente stat per file.
        """
        state.update({"files": 0, "dirs": 0, "skipped_dirs": 0,
                      "skipped_dir_names": [], "seen": 0,
                      "skipped_symlinks": 0, "skipped_junctions": 0,
                      "unreadable_dirs": 0,
                      "vanished_entries": 0, "unreadable_entries": 0,
                      "truncated": False, "reason": ""})
        ignore_folded = {name.casefold() for name in self.ignore_dirs}
        hidden_allow = {name.casefold() for name in _HIDDEN_DIR_ALLOW}
        stack: list[tuple[Path, int]] = [(root, 0)]
        while stack:
            current, depth = stack.pop()
            subdirs: list[tuple[Path, int]] = []
            try:
                scanner = os.scandir(current)
            except FileNotFoundError:
                state["vanished_entries"] += 1
                continue
            except OSError:
                state["unreadable_dirs"] += 1
                continue
            # Iteratore, non list(scandir): una cartella con 200.000
            # voci (WinSxS) non viene materializzata tutta prima del
            # primo controllo di deadline/cap.
            with scanner:
                for entry in scanner:
                    state["seen"] += 1
                    if (state["seen"] & 0x1F) == 0 \
                            and time.monotonic() > deadline:
                        state["truncated"] = True
                        state["reason"] = "limite tempo"
                        return
                    try:
                        # Junction Windows: is_symlink() è False, ma
                        # seguirla esce dalla root (loop, System32,
                        # prune che cancella fuori policy).
                        is_junction = getattr(entry, "is_junction", None)
                        if callable(is_junction) and is_junction():
                            state["skipped_junctions"] += 1
                            state["skipped_symlinks"] += 1
                            continue
                        if entry.is_symlink():
                            state["skipped_symlinks"] += 1
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            name = entry.name
                            folded = name.casefold()
                            if (folded in ignore_folded
                                    or folded.endswith(".egg-info")
                                    or (name.startswith(".")
                                        and folded not in hidden_allow)):
                                state["skipped_dirs"] += 1
                                names = state["skipped_dir_names"]
                                if name not in names and len(names) < 12:
                                    names.append(name)
                                continue
                            state["dirs"] += 1
                            subdirs.append((Path(entry.path), depth + 1))
                            yield Path(entry.path), True, 0, 0.0, depth + 1
                        elif entry.is_file(follow_symlinks=False):
                            if state["files"] >= max_files:
                                state["truncated"] = True
                                state["reason"] = f"limite {max_files} file"
                                return
                            state["files"] += 1
                            if stat_files:
                                stat = entry.stat(follow_symlinks=False)
                                yield (Path(entry.path), False, stat.st_size,
                                       stat.st_mtime, depth + 1)
                            else:
                                yield Path(entry.path), False, -1, 0.0, depth + 1
                        else:
                            state["unreadable_entries"] += 1
                    except FileNotFoundError:
                        state["vanished_entries"] += 1
                        continue
                    except OSError:
                        state["unreadable_entries"] += 1
                        continue
            stack.extend(reversed(subdirs))

    @staticmethod
    def _walk_counters(state: dict[str, Any]) -> dict[str, Any]:
        return {
            "skipped_symlinks": state.get("skipped_symlinks", 0),
            "skipped_junctions": state.get("skipped_junctions", 0),
            "unreadable_dirs": state.get("unreadable_dirs", 0),
            "vanished_entries": state.get("vanished_entries", 0),
            "unreadable_entries": state.get("unreadable_entries", 0),
        }

    @staticmethod
    def _rel_fast(root: Path, path: Path) -> str:
        """Relativo per slicing di stringa: niente relative_to per file."""
        root_text = str(root).rstrip("/\\")
        text = str(path)
        if text == root_text:
            return "."
        if text.startswith(root_text + "/") or \
                text.startswith(root_text + "\\"):
            return text[len(root_text) + 1:].replace("\\", "/")
        return text

    # -- ricerca ---------------------------------------------------------------
    def search(self, query: str, path: str | Path = ".", *,
               regex: bool = False, case_sensitive: bool = False,
               include: Sequence[str] = (), exclude: Sequence[str] = (),
               max_results: int = 200, max_files: int = DEFAULT_SEARCH_FILES,
               max_seconds: float = DEFAULT_SEARCH_SECONDS,
               max_file_bytes: int = MAX_SEARCH_FILE_BYTES,
               max_matches_per_file: int = 20,
               preview_chars: int = 240) -> dict[str, Any]:
        """Ricerca testo+nome file in streaming, su byte (niente decode pieno).

        ``include``/``exclude`` sono glob sul percorso relativo o sul nome
        (es. ``*.py``, ``tests/*``). Ogni risultato è compatto:
        ``{path relativo alla root cercata, line/row (1-based, None per
        nome file), kind, preview}``. Il cap è un tetto vero: ``shown``
        non lo supera mai; se la scansione si ferma per un limite il
        totale reale è sconosciuto e ``total_matches`` è None (mai il
        numero mostrato spacciato per totale).
        """
        if not isinstance(query, str) or not query or len(query) > 500:
            raise WorkspaceError("Query vuota o troppo lunga", "query_invalid")
        # Glob cappati: una lista enorme di pattern moltiplicava il
        # costo per-file (fnmatch x pattern x file) senza tetto.
        include = tuple(str(pat)[:200] for pat in list(include)[:20])
        exclude = tuple(str(pat)[:200] for pat in list(exclude)[:20])
        if regex and re.search(
                r"\((?:[^()\\]|\\.)*[+*](?:[^()\\]|\\.)*\)\s*[+*]"
                r"|\(\.\*\)\s*[+*]|\(\.\+\)\s*[+*]", query):
            # Quantificatore annidato (a+)+ : backtracking catastrofico
            # su una riga lunga, la deadline di walk non può interrompere
            # re.search. Rifiuto dichiarato invece di hang.
            raise WorkspaceError(
                "Regex con quantificatori annidati rifiutata "
                "(rischio backtracking catastrofico)", "query_invalid")
        root = self.resolve(path)
        if not root.is_dir():
            raise WorkspaceError("La cartella di ricerca non esiste",
                                 "path_missing", 404)
        max_results = int(_clamp(max_results, 1, MAX_SEARCH_RESULTS))
        max_files = int(_clamp(max_files, 1, MAX_SEARCH_FILES))
        seconds = float(_clamp(max_seconds, 0.1, MAX_SEARCH_SECONDS))
        deadline = time.monotonic() + seconds
        max_file_bytes = int(_clamp(max_file_bytes, 1_024,
                                    MAX_SEARCH_FILE_BYTES))
        if regex:
            # Streaming regex: never whole-file backtracking surface.
            max_file_bytes = min(max_file_bytes, 512_000)
        per_file = int(_clamp(max_matches_per_file, 1, 200))
        preview_chars = int(_clamp(preview_chars, 40, 1_000))
        flags = 0 if case_sensitive else re.IGNORECASE
        if regex:
            # ^/$ devono valere a inizio/fine riga anche nel reject
            # veloce sull'intero contenuto: senza MULTILINE una query
            # "^TODO" non matchava mai fuori dalla prima riga.
            flags |= re.MULTILINE
        try:
            pattern = re.compile(
                query.encode() if regex else re.escape(query.encode()), flags)
            # Gemello testuale per i file UTF-16 (desktop.ini): sui
            # byte UTF-16 il pattern UTF-8 non matcherebbe mai.
            pattern_text = re.compile(
                query if regex else re.escape(query), flags)
        except re.error as exc:
            raise WorkspaceError(f"Regex non valida: {exc}",
                                 "query_invalid") from exc
        needle_name = query if case_sensitive else query.lower()
        matches: list[dict[str, Any]] = []
        scanned = skipped = capped_files = 0
        skipped_by_reason: Counter[str] = Counter()

        def _skip(reason: str) -> None:
            nonlocal skipped
            skipped += 1
            skipped_by_reason[reason] += 1
        cap_reached = False
        started = time.monotonic()
        state: dict[str, Any] = {}
        for file_path, is_dir, size, _mtime, _depth in self._walk(
                root, deadline, max_files, state, stat_files=False):
            if is_dir:
                continue
            relative = self._rel_fast(root, file_path)
            if time.monotonic() > deadline:
                state["truncated"] = True
                state["reason"] = "limite tempo"
                break
            relative_folded = relative.casefold()
            name_folded = file_path.name.casefold()
            if include and not any(
                    fnmatch.fnmatchcase(relative_folded, pat.casefold())
                    or fnmatch.fnmatchcase(name_folded, pat.casefold())
                    for pat in include):
                _skip("include_glob")
                continue
            if exclude and any(
                    fnmatch.fnmatchcase(relative_folded, pat.casefold())
                    or fnmatch.fnmatchcase(name_folded, pat.casefold())
                    for pat in exclude):
                _skip("exclude_glob")
                continue
            name_hit = (needle_name in file_path.name if case_sensitive
                        else needle_name in file_path.name.lower()) \
                if not regex else bool(pattern.search(
                    file_path.name.encode("utf-8", "surrogateescape")))
            if name_hit:
                if len(matches) >= max_results:
                    cap_reached = True
                    break
                matches.append({"path": relative,
                                "path_absolute": str(file_path),
                                "line": None, "row": None,
                                "kind": "filename",
                                "preview": file_path.name[:preview_chars]})
            if file_path.suffix.lower() in _BINARY_SUFFIXES:
                _skip("binary_suffix")
                continue
            try:
                with open(file_path, "rb") as handle:
                    info = os.fstat(handle.fileno())
                    if not stat_module.S_ISREG(info.st_mode):
                        _skip("not_regular")
                        continue
                    if info.st_size > max_file_bytes:
                        # Niente lettura da 2 MB per scoprire che il
                        # file è da 10 GB: lo stat sull'handle aperto
                        # è gratis e coerente col file letto.
                        _skip("too_large")
                        continue
                    data = handle.read(max_file_bytes + 1)
            except FileNotFoundError:
                _skip("vanished")
                continue
            except OSError:
                _skip("unreadable")
                continue
            scanned += 1
            if len(data) > max_file_bytes:
                _skip("too_large")
                continue
            # UTF-16 (desktop.ini BOM o NUL euristici) e' testo, non
            # binario: decodifica e cerca sul testo. NUL che non
            # formano UTF-16 stampabile = binario vero, saltato.
            decoded = None
            if data[:2] in (b"\xff\xfe", b"\xfe\xff") \
                    or b"\x00" in data[:8_192]:
                decoded = decode_text_bytes(data)
                if decoded is None:
                    _skip("binary_content")
                    continue
            if decoded is not None:
                text, encoding, lossy_decode = decoded
                if not regex and not pattern_text.search(text):
                    continue
                lines = [(line, encoding)
                         for line in text.split("\n")]
                line_pattern = pattern_text
            else:
                if not regex and not pattern.search(data):
                    continue  # reject veloce: niente split in righe
                lines = [(line.decode("utf-8", errors="replace"), None)
                         for line in data.split(b"\n")]
                line_pattern = pattern_text
            found_here = 0
            for number, (line, encoding) in enumerate(lines, 1):
                if (number & 0x3F) == 0 and time.monotonic() > deadline:
                    state["truncated"] = True
                    state["reason"] = "limite tempo"
                    cap_reached = True
                    break
                if regex and len(line) > 10_000:
                    _skip("regex_long_line")
                    continue
                if line_pattern.search(line):
                    if len(matches) >= max_results:
                        cap_reached = True
                        break
                    if found_here >= per_file:
                        capped_files += 1
                        break
                    found_here += 1
                    match = {"path": relative,
                             "path_absolute": str(file_path),
                             "line": number, "row": number,
                             "kind": "content",
                             "preview": line.strip()[:preview_chars]}
                    if encoding:
                        match["encoding"] = encoding
                    matches.append(match)
            if cap_reached:
                break
        reasons: list[str] = []
        if state.get("truncated"):
            reasons.append(str(state.get("reason") or "limite scansione"))
        if cap_reached:
            reasons.append(f"limite {max_results} risultati")
        if capped_files:
            reasons.append(
                f"limite {per_file} risultati per file "
                f"({capped_files} file)")
        truncated = bool(reasons)
        shown = len(matches)
        # complete = scansione arrivata in fondo senza limiti;
        # content_complete = il contenuto di TUTTI i file visti è stato
        # davvero cercato (niente binari/grandi/illeggibili/potati).
        # Con node_modules potata complete può essere True ma
        # content_complete è False: dichiarati entrambi, mai confusi.
        walk_counters = self._walk_counters(state)
        content_complete = (
            not truncated and skipped == 0
            and state.get("skipped_dirs", 0) == 0
            and not any(walk_counters.values()))
        return {
            "query": query, "root": str(root), "root_relative": self.rel(root),
            "paths_relative_to": str(root),
            "relative_base": str(root),
            "scan_complete": not truncated,
            "content_complete": content_complete,
            # Totale vero solo a scansione completa; altrimenti None.
            "total_matches": None if truncated else shown,
            "total": None if truncated else shown,
            "shown_matches": shown, "shown": shown,
            "cap": max_results, "cap_matches": max_results,
            "omitted_matches": None if truncated else 0,
            "matches": matches, "results": matches,
            "scanned_files": scanned, "skipped_files": skipped,
            "skipped_by_reason": dict(skipped_by_reason),
            **walk_counters,
            "seen_files": state.get("files", 0),
            "skipped_dirs": state.get("skipped_dirs", 0),
            "skipped_dir_names": state.get("skipped_dir_names", []),
            "capped_files": capped_files,
            "complete": not truncated,
            "truncated": truncated,
            "truncated_reason": "; ".join(reasons),
            "truncation_reasons": reasons,
            "limits": {"max_results": max_results, "max_files": max_files,
                       "max_seconds": seconds,
                       "max_file_bytes": max_file_bytes,
                       "max_matches_per_file": per_file},
            # Contratto v45: omitted int|null (null=sconosciuti se
            # troncata), dettaglio in omitted_detail dict int|null.
            "omitted": None if truncated else 0,
            "omitted_detail": {
                "matches_beyond_limit": None if truncated else 0,
                "files_unscanned": None if truncated else 0},
            "omitted_count": None if truncated else 0,
            "omitted_text": ("sconosciuti (ricerca troncata)"
                             if truncated else "0"),
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }

    # -- snapshot ---------------------------------------------------------------
    def snapshot(self, path: str | Path = ".", *, depth: int = 3,
                 max_entries: int = 160, recent_limit: int = 15,
                 include_git: bool = True, include_hashes: bool = False,
                 hash_max_files: int = 200,
                 max_seconds: float = DEFAULT_SNAPSHOT_SECONDS,
                 max_files: int = DEFAULT_SNAPSHOT_FILES) -> dict[str, Any]:
        """Una sola azione per capire un progetto: albero, statistiche, git.

        ``include_hashes`` aggiunge sha256 dei file piccoli (base per patch
        con ``expected_sha256``), con tetto su numero e byte totali.
        """
        root = self.resolve(path)
        if not root.is_dir():
            raise WorkspaceError("La cartella progetto non esiste",
                                 "path_missing", 404)
        depth = int(_clamp(depth, 1, 10))
        max_entries = int(_clamp(max_entries, 1, MAX_SNAPSHOT_ENTRIES))
        recent_limit = int(_clamp(recent_limit, 0, 100))
        seconds = float(_clamp(max_seconds, 0.1, MAX_SNAPSHOT_SECONDS))
        max_files = int(_clamp(max_files, 1, MAX_SNAPSHOT_FILES))
        deadline = time.monotonic() + seconds
        started = time.monotonic()
        tree: list[str] = []
        tree_omitted = 0
        # heap limitati: niente liste di 50.000 tuple da ordinare alla fine
        recent: list[tuple[float, str, int]] = []
        largest: list[tuple[int, str]] = []
        extensions: Counter[str] = Counter()
        total_bytes = 0
        hashes: dict[str, str] = {}
        hash_omitted = 0
        hash_omitted_by_reason: Counter[str] = Counter()
        hash_max_files = int(_clamp(hash_max_files, 0, 5_000))
        hash_budget = 20_000_000
        state: dict[str, Any] = {}
        for entry_path, is_dir, size, mtime, entry_depth in \
                self._walk(root, deadline, max_files, state):
            relative = self._rel_fast(root, entry_path)
            if entry_depth <= depth:
                if len(tree) < max_entries:
                    tree.append(relative + ("/" if is_dir else ""))
                else:
                    tree_omitted += 1
            if is_dir:
                continue
            total_bytes += size
            suffix = entry_path.suffix.lower() or "(senza estensione)"
            if len(suffix) > 32:
                suffix = "(estensione lunga)"
            if suffix in extensions or len(extensions) < 200:
                extensions[suffix] += 1
            else:
                # Counter illimitato: nomi con suffissi tutti diversi
                # facevano crescere la mappa senza tetto.
                extensions["(altre)"] += 1
            if recent_limit:
                item = (mtime, relative, size)
                if len(recent) < recent_limit:
                    heapq.heappush(recent, item)
                elif item > recent[0]:
                    heapq.heapreplace(recent, item)
            big = (size, relative)
            if len(largest) < 5:
                heapq.heappush(largest, big)
            elif big > largest[0]:
                heapq.heapreplace(largest, big)
            if include_hashes:
                if len(hashes) >= hash_max_files:
                    hash_omitted += 1
                    hash_omitted_by_reason["cap"] += 1
                elif size > 1_000_000:
                    hash_omitted += 1
                    hash_omitted_by_reason["too_large"] += 1
                elif hash_budget < size:
                    hash_omitted += 1
                    hash_omitted_by_reason["budget_bytes"] += 1
                else:
                    try:
                        if time.monotonic() > deadline:
                            raise OSError("deadline snapshot")
                        hashes[relative] = hash_file(
                            entry_path,
                            max_bytes=min(1_000_000, hash_budget))
                        hash_budget -= size
                    except FileNotFoundError:
                        hash_omitted += 1
                        hash_omitted_by_reason["vanished"] += 1
                    except OSError:
                        hash_omitted += 1
                        hash_omitted_by_reason["unreadable"] += 1
        recent.sort(reverse=True)
        largest.sort(reverse=True)
        key_files = [name for name in _KEY_FILES
                     if (root / name).is_file()]
        reasons = []
        if state.get("truncated"):
            reasons.append(str(state.get("reason") or "limite scansione"))
        if tree_omitted:
            reasons.append(f"limite {max_entries} voci albero")
        truncated = bool(reasons)
        reason = "; ".join(reasons)
        # Contratto v45: results alias tree, shown/total/omitted
        # coerenti. Cap albero a scansione completa: omessi noti
        # (int, total=shown+omitted). Scansione troncata: totale e
        # omessi sconosciuti (entrambi None, dichiarato).
        tree_sorted = sorted(tree)
        scan_truncated = bool(state.get("truncated"))
        omitted_value = None if scan_truncated else tree_omitted
        result: dict[str, Any] = {
            "path": str(root), "path_absolute": str(root),
            "path_relative": self.rel(root),
            "paths_relative_to": str(root),
            "relative_base": str(root),
            "scan_complete": not state.get("truncated"),
            **self._walk_counters(state),
            # tree_total = voci entro depth viste nella scansione;
            # se la scansione è troncata è un minimo, non il totale vero.
            "tree_total": (None if state.get("truncated")
                           else len(tree) + tree_omitted),
            "tree_shown": len(tree),
            "tree_total_shown": len(tree),
            "tree_omitted": tree_omitted,
            "tree_cap": max_entries,
            "tree": tree_sorted, "results": tree_sorted,
            "shown": len(tree_sorted),
            "total": (None if scan_truncated
                      else len(tree_sorted) + tree_omitted),
            # files/dirs/total_bytes sono i VISTI nella scansione; i
            # *_total sono None se la scansione è troncata (mai un
            # parziale spacciato per totale).
            "files": state.get("files", 0), "dirs": state.get("dirs", 0),
            "files_total": (None if state.get("truncated")
                            else state.get("files", 0)),
            "dirs_total": (None if state.get("truncated")
                           else state.get("dirs", 0)),
            "skipped_dirs": state.get("skipped_dirs", 0),
            "skipped_dir_names": state.get("skipped_dir_names", []),
            "total_bytes": total_bytes,
            "total_bytes_total": (None if state.get("truncated")
                                  else total_bytes),
            "extensions": dict(extensions.most_common(10)),
            "extensions_total": (None if state.get("truncated")
                                 else len(extensions)),
            "extensions_complete": not state.get("truncated"),
            "extensions_shown": min(10, len(extensions)),
            "extensions_omitted": max(0, len(extensions) - 10),
            "recent_total": (None if state.get("truncated")
                             else state.get("files", 0)),
            "recent_note": f"primi {recent_limit} file per modifica recente",
            "recent_shown": min(recent_limit, len(recent)),
            "recent_cap": recent_limit,
            "key_files": key_files,
            "key_files_absolute": [str(root / name)
                                   for name in key_files],
            "recent_files": [{"path": rel,
                              "path_absolute": str(root / rel),
                              "size": size, "mtime": int(mtime)}
                             for mtime, rel, size in recent[:recent_limit]],
            "largest_files": [{"path": rel,
                               "path_absolute": str(root / rel),
                               "size": size}
                              for size, rel in largest[:5]],
            "largest_total": (None if state.get("truncated")
                              else state.get("files", 0)),
            "largest_note": "primi 5 file per dimensione (non un limite di scansione)",
            "largest_shown": len(largest[:5]), "largest_cap": 5,
            "complete": not truncated,
            "truncated": truncated,
            "truncated_reason": reason,
            "truncation_reasons": reasons,
            "limits": {"depth": depth, "max_entries": max_entries,
                       "max_files": max_files, "max_seconds": seconds,
                       "recent_limit": recent_limit},
            "omitted": omitted_value,
            "omitted_detail": {
                "tree_entries": tree_omitted,
                "files_unscanned": None if scan_truncated else 0},
            "omitted_count": omitted_value,
            "omitted_text": ("sconosciuti (scansione troncata)"
                             if scan_truncated
                             else str(tree_omitted)),
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }
        if include_hashes:
            result["hashes"] = hashes
            result["hashes_shown"] = len(hashes)
            result["hashes_omitted"] = hash_omitted
            result["hashes_total"] = (None if state.get("truncated")
                                      else len(hashes) + hash_omitted)
            result["hashes_cap"] = hash_max_files
            result["hashes_omitted_by_reason"] = dict(
                hash_omitted_by_reason)
            result["hashes_complete"] = (
                hash_omitted == 0 and not state.get("truncated"))
            # Esattamente al cap senza omessi NON è troncato.
            result["hashes_truncated"] = hash_omitted > 0
        if include_git:
            # Il git non deve sforare in silenzio il budget dichiarato:
            # timeout residuo (minimo 1 s dichiarato in git_timeout).
            remaining = deadline - time.monotonic()
            git_timeout = max(1.0, min(5.0, remaining))
            result["git"] = self._git_compact(root, timeout=git_timeout)
            result["git_timeout_seconds"] = git_timeout
        return result

    # -- git sicuro e cappato ------------------------------------------------
    @staticmethod
    def _git_env() -> dict[str, str]:
        """Env git ripulito: niente GIT_DIR/config iniettati dall'esterno,
        niente token agente, niente prompt interattivi."""
        env = {key: value for key, value in os.environ.items()
               if not key.startswith("GIT_")
               and key != "MUSE_CONTROL_AGENT_TOKEN"}
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_PAGER"] = "cat"
        env["LANGUAGE"] = "C"
        return env

    def _run_git(self, root: Path, args: list[str], *,
                 timeout: float = 5.0,
                 max_bytes: int = 8_000_000) -> dict[str, Any]:
        """git con output cappato in streaming e config neutralizzate.

        Un repo ostile può dichiarare in .git/config un fsmonitor,
        pager, external diff o textconv da eseguire: un'azione di sola
        lettura (snapshot/git_status) non deve eseguire codice del
        repo. Gli override -c e --no-ext-diff/--no-textconv (in
        git_diff) chiudono quelle vie; l'eseguibile è risolto fuori
        dalla cwd (niente git.exe piantato nel progetto). L'output è
        letto a chunk con tetto: capture_output senza limite su un
        repo con 500.000 file cambiati era memoria senza tetto.
        """
        git_exe = resolve_tool_executable("git", cwd=root)
        if git_exe is None:
            raise FileNotFoundError("git non trovato nel PATH")
        argv = [git_exe, "--no-optional-locks",
                "-c", "core.fsmonitor=false",
                "-c", "core.pager=cat",
                "-c", "diff.external=",
                "-c", "submodule.recurse=false",
                "-c", "status.submoduleSummary=false",
                "-C", str(root), *args]
        process = subprocess.Popen(
            argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL, env=self._git_env())
        captured: dict[str, Any] = {}

        def collect(name: str, stream: Any, cap: int) -> None:
            chunks: list[bytes] = []
            retained = 0
            total = 0
            try:
                while True:
                    chunk = stream.read1(65_536) \
                        if hasattr(stream, "read1") else stream.read(65_536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if retained < cap:
                        piece = chunk[:cap - retained]
                        chunks.append(piece)
                        retained += len(piece)
                    if total > cap and name == "stdout":
                        # Oltre il tetto: ferma git, dichiara troncato.
                        try:
                            process.kill()
                        except OSError:
                            pass
            except (OSError, ValueError):
                pass
            finally:
                captured[name] = b"".join(chunks)
                captured[name + "_total"] = total
                try:
                    stream.close()
                except Exception:
                    pass

        threads = [
            threading.Thread(target=collect,
                             args=("stdout", process.stdout, max_bytes),
                             daemon=True),
            threading.Thread(target=collect,
                             args=("stderr", process.stderr, 65_536),
                             daemon=True),
        ]
        for thread in threads:
            thread.start()
        try:
            returncode = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            returncode = process.wait(timeout=5)
            for thread in threads:
                thread.join(timeout=2)
            raise
        for thread in threads:
            thread.join(timeout=2)
        stdout_bytes = captured.get("stdout", b"")
        return {
            "stdout": stdout_bytes.decode("utf-8", errors="replace"),
            "stderr": captured.get("stderr", b"").decode(
                "utf-8", errors="replace"),
            "returncode": returncode,
            "output_truncated": captured.get("stdout_total", 0) > max_bytes,
            "output_total_bytes": captured.get("stdout_total", 0),
            "output_cap_bytes": max_bytes,
        }

    def _git_compact(self, root: Path,
                     timeout: float = 5.0) -> dict[str, Any]:
        """Stato git strutturato: mai stdout grezzo come unico contenuto.

        ``error`` è sempre presente (None se ok); ``git_complete`` è
        False se git manca/non risponde/errore vero, True se lo stato è
        stato determinato (anche "non è un repository": quello è un
        esito, non un errore). Un errore git diverso da not-a-repo
        (es. dubious ownership) non viene travestito da non-repository.
        """
        base: dict[str, Any] = {
            "branch": "", "upstream": None, "ahead": None, "behind": None,
            "clean": None, "summary": "", "dirty_files": None,
            "changed_total": None, "total": None, "changed_shown": 0,
            "shown": 0, "changed_omitted": None, "omitted": None,
            "changed_cap": 50, "cap": 50, "changed_truncated": False,
            "truncated": False, "truncated_reason": "", "complete": False,
            "git_complete": False, "error": None,
            "error_code": None, "diagnosis": None, "remediation": None,
            "success": False, "exit_code": None, "returncode": None,
            "header": "Git status · stato non determinato",
            "project_configured": False, "status_determined": False,
            "entries_complete": False,
            "status_counts": {}, "counts": {}, "entries": [], "changed": [],
        }
        if resolve_tool_executable("git", cwd=root) is None:
            return {**base, "is_repository": None,
                    "error_code": "git_missing",
                    "diagnosis": "git non trovato nel PATH",
                    "remediation": "Installa Git o aggiungilo al PATH",
                    "error": "git non trovato nel PATH",
                    "summary": "git non trovato nel PATH",
                    "exit_code": 127, "returncode": 127,
                    "header": "Git status · exit 127 · git non trovato"}
        try:
            completed = self._run_git(
                root, ["status", "--porcelain=v1", "-z", "--branch",
                       "--ignore-submodules=dirty"],
                timeout=float(_clamp(timeout, 0.5, 30.0)))
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {**base, "is_repository": None,
                    "error_code": "timeout" if isinstance(
                        exc, subprocess.TimeoutExpired) else "unknown",
                    "diagnosis": f"git non risponde: {exc}",
                    "remediation": None,
                    "error": f"git non risponde: {exc}",
                    "summary": f"git non risponde: {exc}"}
        if completed["output_truncated"]:
            return {**base, "is_repository": None,
                    "error_code": "output_truncated",
                    "diagnosis": "output git status oltre il tetto: stato non determinato",
                    "remediation": None,
                    "truncated": True,
                    "truncated_reason": (
                        "output git status oltre "
                        f"{completed['output_cap_bytes']} byte: "
                        "stato non determinato"),
                    "error": "git status: output oltre il tetto",
                    "summary": "git status: troppi file cambiati, "
                               "stato non determinato"}
        if completed["returncode"] != 0:
            detail = clean_git_stderr(completed["stderr"])
            diag = git_diagnosis(completed["stderr"],
                                 completed["returncode"], str(root))
            if diag["error_code"] == "not_a_repository":
                return {**base, **diag, "complete": True,
                        "git_complete": True,
                        "message": diag["diagnosis"],
                        "summary": diag["diagnosis"],
                        "detail": detail,
                        "exit_code": completed["returncode"],
                        "returncode": completed["returncode"],
                        "header": f"Git status · exit {completed['returncode']} · non è un repository"}
            return {**base, **diag,
                    "error": f"git status fallito: {detail}",
                    "summary": diag["diagnosis"],
                    "detail": detail,
                    "exit_code": completed["returncode"],
                    "returncode": completed["returncode"],
                    "header": f"Git status · exit {completed['returncode']} · errore"}
        result = parse_git_status_porcelain(completed["stdout"])
        result.setdefault("error_code", None)
        result.setdefault("diagnosis", None)
        result.setdefault("remediation", None)
        result.setdefault("error", None)
        result["success"] = True
        result["exit_code"] = completed["returncode"]
        result["project_configured"] = True
        result["status_determined"] = True
        result["entries_complete"] = not bool(result.get("truncated"))
        result["returncode"] = completed["returncode"]
        result["header"] = (f"Git status · exit {completed['returncode']} · "
                            f"{result.get('summary') or 'repository'}")
        result["error"] = None
        result["git_complete"] = bool(result.get("complete"))
        repo_root = self._git_repo_root(root)
        result["repo_root"] = str(repo_root) if repo_root else None
        if repo_root:
            for entry in result.get("entries", []):
                entry["path_absolute"] = str(repo_root / entry["path"])
        return result

    # -- git -------------------------------------------------------------------
    def _git_repo_root_result(self, root: Path):
        if resolve_tool_executable("git", cwd=root) is None:
            return None, {"error_code": "git_missing",
                          "diagnosis": "git non trovato nel PATH",
                          "remediation": "Installa Git o aggiungilo al PATH",
                          "is_repository": None}
        try:
            completed = self._run_git(
                root, ["rev-parse", "--show-toplevel"],
                timeout=3, max_bytes=65_536)
        except subprocess.TimeoutExpired:
            return None, {"error_code": "timeout",
                          "diagnosis": "git rev-parse oltre timeout",
                          "remediation": None, "is_repository": None}
        except OSError as exc:
            return None, {"error_code": "unknown",
                          "diagnosis": f"git non risponde: {exc}",
                          "remediation": None, "is_repository": None}
        if completed["output_truncated"]:
            return None, {"error_code": "unknown",
                          "diagnosis": "git rev-parse output troncato",
                          "remediation": None, "is_repository": None}
        if completed["returncode"] != 0:
            return None, git_diagnosis(
                completed["stderr"], completed["returncode"], str(root))
        top = completed["stdout"].strip()
        return (Path(top) if top else None), None

    def _git_repo_root(self, root: Path) -> Path | None:
        """Radice repo o None: evita `git diff` fuori repo (dump usage)."""
        if resolve_tool_executable("git", cwd=root) is None:
            return None
        try:
            completed = self._run_git(
                root, ["rev-parse", "--show-toplevel"],
                timeout=3, max_bytes=65_536)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if completed["returncode"] != 0 or completed["output_truncated"]:
            return None
        top = completed["stdout"].strip()
        return Path(top) if top else None

    def git_status(self, path: str | Path = ".") -> dict[str, Any]:
        root = self.resolve(path)
        if not root.is_dir():
            raise WorkspaceError("La cartella non esiste", "path_missing", 404)
        result = self._git_compact(root)
        result["path"] = str(root)
        result["path_absolute"] = str(root)
        result["relative_base"] = result.get("repo_root") or str(root)
        return result

    def git_diff(self, path: str | Path = ".", *, staged: bool = False,
                 full: bool = False, max_chars: int = 12_000) -> dict[str, Any]:
        """Diff con argomenti corretti; fuori repo niente usage, solo stato.

        Default ``--stat`` compatto; ``full=True`` diff unificato cappato
        da ``compact_output`` con caratteri omessi dichiarati. I file non
        tracciati non compaiono in un diff: vengono contati a parte.
        """
        root = self.resolve(path)
        if not root.is_dir():
            raise WorkspaceError("La cartella non esiste", "path_missing", 404)
        if resolve_tool_executable("git", cwd=root) is None:
            return {"path": str(root), "path_absolute": str(root),
                    "is_repository": None, "git_complete": False,
                    "error_code": "git_missing",
                    "diagnosis": "git non trovato nel PATH",
                    "remediation": "Installa Git o aggiungilo al PATH",
                    "error": "git non trovato nel PATH", "diff": "",
                    "returncode": 127, "exit_code": 127,
                    "success": False,
                    "summary": "git non trovato nel PATH",
                    "header": "Git diff · exit 127 · git non trovato",
                    "truncated": False, "truncated_reason": "",
                    "complete": False, "omitted_chars": 0,
                    "untracked_total": None, "untracked": [],
                    "untracked_shown": [], "untracked_shown_count": 0,
                    "untracked_omitted": None, "untracked_cap": 20}
        repo, repo_error = self._git_repo_root_result(root)
        if repo is None:
            diag = repo_error or git_diagnosis("", None, str(root))
            not_repo = diag["error_code"] == "not_a_repository"
            return {"path": str(root), "path_absolute": str(root),
                    **diag, "git_complete": not_repo,
                    "error": None if not_repo else diag["diagnosis"],
                    "message": diag["diagnosis"],
                    "summary": diag["diagnosis"],
                    "header": f"Git diff · {diag['diagnosis']}",
                    "exit_code": 128 if not_repo else None,
                    "returncode": 128 if not_repo else None,
                    "success": False,
                    "diff": "", "truncated": False, "truncated_reason": "",
                    "complete": not_repo, "omitted_chars": 0,
                    "total_chars": 0, "shown_chars": 0,
                    "staged_total": None,
                    "untracked_total": 0 if not_repo else None,
                    "untracked": [],
                    "untracked_shown": [], "untracked_shown_count": 0,
                    "untracked_omitted": 0 if not_repo else None,
                    "untracked_cap": 20}
        diff_args = ["diff", "--no-color", "--no-ext-diff",
                     "--no-textconv"]
        if staged:
            diff_args.append("--cached")
        diff_args += ["--unified=3"] if full else ["--stat"]
        diff_args.append("--")
        try:
            completed = self._run_git(root, diff_args, timeout=10,
                                      max_bytes=4_000_000)
            untracked = self._run_git(
                root, ["ls-files", "--others", "--exclude-standard", "-z"],
                timeout=5, max_bytes=2_000_000)
            staged_run = self._run_git(
                root, ["diff", "--cached", "--name-only", "-z", "--"],
                timeout=5, max_bytes=2_000_000)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {"path": str(root), "path_absolute": str(root),
                    "repo_root": str(repo), "is_repository": True,
                    "git_complete": False, "complete": False,
                    "error_code": "timeout" if isinstance(
                        exc, subprocess.TimeoutExpired) else "unknown",
                    "diagnosis": f"git non risponde: {exc}",
                    "remediation": None,
                    "error": f"git non risponde: {exc}",
                    "summary": f"git non risponde: {exc}",
                    "diff": "", "truncated": False,
                    "truncated_reason": "", "omitted_chars": None,
                    "staged_total": None, "staged_error": str(exc),
                    "untracked_total": None, "untracked": [],
                    "untracked_shown": [], "untracked_shown_count": 0,
                    "untracked_omitted": None, "untracked_cap": 20}
        compact = compact_output(completed["stdout"], max_chars)
        others = [line for line in untracked["stdout"].split("\x00")
                  if line.strip()] \
            if untracked["returncode"] == 0 \
            and not untracked["output_truncated"] else []
        untracked_cap = 20
        reasons = []
        if compact["truncated"]:
            reasons.append(compact["truncated_reason"])
        if len(others) > untracked_cap:
            reasons.append(f"limite {untracked_cap} file non tracciati")
        if completed["output_truncated"]:
            reasons.append(
                "output git diff oltre "
                f"{completed['output_cap_bytes']} byte")
        git_error = None
        if completed["returncode"] != 0 and \
                not completed["output_truncated"]:
            git_error = ("git diff fallito: "
                         + clean_git_stderr(completed["stderr"]))
        untracked_error = None
        if untracked["output_truncated"]:
            untracked_error = "git ls-files: output oltre il tetto"
        elif untracked["returncode"] != 0:
            untracked_error = ("git ls-files fallito: "
                               + clean_git_stderr(untracked["stderr"]))
        return {
            "path": str(root), "path_absolute": str(root),
            "repo_root": str(repo), "relative_base": str(repo),
            "is_repository": True, "staged": staged, "full": full,
            "git_complete": git_error is None and untracked_error is None
            and not reasons,
            "error": git_error or untracked_error,
            "returncode": completed["returncode"],
            "exit_code": completed["returncode"],
            "success": completed["returncode"] == 0 and not git_error,
            "header": f"Git diff · exit {completed['returncode']}",
            "summary": f"Git diff · exit {completed['returncode']}",
            "output_truncated": completed["output_truncated"],
            "diff": compact["text"],
            "truncated": bool(reasons),
            "truncated_reason": "; ".join(reasons),
            "truncation_reasons": reasons,
            "complete": not reasons,
            "omitted_chars": (None if completed["output_truncated"]
                              else compact["omitted_chars"]),
            "original_chars": (None if completed["output_truncated"]
                               else compact["original_chars"]),
            "total_chars": (None if completed["output_truncated"]
                            else compact["total_chars"]),
            "shown_chars": compact["shown_chars"],
            "cap_chars": compact["cap_chars"],
            "staged_total": (None if staged_run["returncode"] != 0
                             or staged_run["output_truncated"] else
                             len([p for p in staged_run["stdout"].split("\x00") if p.strip()])),
            "staged_error": (
                "git diff --cached fallito/troncato"
                if staged_run["returncode"] != 0
                or staged_run["output_truncated"] else None),
            "error_code": (git_diagnosis(
                completed["stderr"], completed["returncode"],
                str(root))["error_code"] if git_error else None),
            "diagnosis": (git_diagnosis(
                completed["stderr"], completed["returncode"],
                str(root))["diagnosis"] if git_error else None),
            "remediation": (git_diagnosis(
                completed["stderr"], completed["returncode"],
                str(root))["remediation"] if git_error else None),
            "staged_note": ("diff mostrato unstaged; staged_total "
                            "conta i file in stage" if not staged else ""),
            "untracked_total": (None if untracked_error else len(others)),
            "untracked": others[:untracked_cap],
            # Legacy: lista mostrata; il conteggio ha il suo campo.
            "untracked_shown": others[:untracked_cap],
            "untracked_shown_count": min(len(others), untracked_cap),
            "untracked_omitted": (None if untracked_error
                                  else max(0, len(others) - untracked_cap)),
            "untracked_cap": untracked_cap,
            "stderr": clean_git_stderr(completed["stderr"]),
        }

    # -- lettura batch -----------------------------------------------------------
    def read_many(self, paths: Sequence[str | Path], *,
                  max_chars_per_file: int = 50_000,
                  max_total_chars: int = MAX_READ_CHARS,
                  base_path: str | Path = "") -> dict[str, Any]:
        """Legge fino a 20 file con sha256; errori per-file, mai blocco totale."""
        per_file = int(_clamp(max_chars_per_file, 100, MAX_READ_CHARS))
        budget = int(_clamp(max_total_chars, 100, MAX_READ_CHARS))
        requested = list(paths)
        files: list[dict[str, Any]] = []
        any_file_truncated = False
        seen_canonical: set[str] = set()
        duplicates_removed = 0
        base_dir = None
        base_path_error = ""
        if str(base_path or "").strip():
            try:
                candidate = self.resolve(base_path)
                if candidate.is_dir():
                    base_dir = candidate
                elif candidate.is_file():
                    base_dir = candidate.parent
                else:
                    # Mai parent silenzioso: base inesistente dichiarata.
                    base_path_error = (
                        f"base_path inesistente: {base_path}")
            except Exception as exc:
                base_path_error = f"base_path non valido: {exc}"
        omitted_cap = 0
        for raw in requested:
            try:
                raw_path = Path(str(raw)).expanduser()
                if base_path_error and not raw_path.is_absolute():
                    raise WorkspaceError(base_path_error,
                                         "base_path_missing", 404)
                if base_dir is not None and not raw_path.is_absolute():
                    file_path = self.resolve(str(base_dir / raw_path))
                else:
                    file_path = self.resolve(raw)
                canonical = os.path.normcase(str(file_path))
                if canonical in seen_canonical:
                    duplicates_removed += 1
                    continue
                seen_canonical.add(canonical)
                if len(files) >= MAX_READ_FILES:
                    omitted_cap += 1  # dedup prima del cap
                    continue
                if not file_path.is_file():
                    raise WorkspaceError("Il file non esiste",
                                         "path_missing", 404)
                with open(file_path, "rb") as handle:
                    info = os.fstat(handle.fileno())
                    if not stat_module.S_ISREG(info.st_mode):
                        raise WorkspaceError(
                            "Non è un file regolare", "file_binary")
                    if info.st_size > 8_000_000:
                        raise WorkspaceError(
                            "File oltre 8 MB: lettura batch rifiutata, "
                            "usa ricerca o lettura mirata",
                            "file_too_large", 413)
                    # Cap anche in lettura: un file che cresce tra
                    # stat e read non carica memoria senza tetto.
                    data = handle.read(8_000_001)
                if len(data) > 8_000_000:
                    raise WorkspaceError(
                        "File oltre 8 MB: lettura batch rifiutata",
                        "file_too_large", 413)
                # UTF-16 (desktop.ini) e' testo; binario vero resta
                # errore per-file. UTF-8 invalido: UnicodeDecodeError
                # sotto, come prima.
                decoded = decode_text_bytes(data)
                if decoded is None:
                    raise WorkspaceError("Il file sembra binario",
                                         "file_binary")
                text, encoding, lossy_decode = decoded
                allowed = min(per_file, budget)
                file_truncated = len(text) > allowed
                any_file_truncated = any_file_truncated or file_truncated
                files.append({
                    "path_input": str(raw),
                    "path": self.rel(file_path),
                    "path_absolute": str(file_path),
                    "text": text[:allowed], "encoding": encoding,
                    "lossy_decode": lossy_decode,
                    "editable": bool(encoding == "utf-8"
                                     and not lossy_decode),
                    **newline_style(text),
                    "chars": len(text), "total_chars": len(text),
                    "shown_chars": min(len(text), allowed),
                    "omitted_chars": max(0, len(text) - allowed),
                    "bytes": len(data),
                    "truncated": file_truncated,
                    "truncated_reason": (
                        "limite caratteri per file/totale"
                        if file_truncated else ""),
                    "sha256": hash_bytes(data),
                })
                budget -= min(len(text), allowed)
                if budget <= 0:
                    break
            except (WorkspaceError, OSError, UnicodeDecodeError) as exc:
                files.append({"path_input": str(raw),
                              "path": str(raw),
                              "path_absolute": None,
                              **error_dict(exc)})
        omitted = max(omitted_cap,
                      len(requested) - len(files) - duplicates_removed)
        reasons = []
        if omitted:
            reasons.append(f"limite {MAX_READ_FILES} file / budget caratteri")
        if any_file_truncated:
            reasons.append("testo file troncato al limite caratteri")
        return {"files": files, "results": files,
                "total": len(requested),
                "duplicates_removed": duplicates_removed,
                "base_path": str(base_dir) if base_dir else None,
                "base_path_error": base_path_error or None,
                "relative_base": str(base_dir) if base_dir else self.relative_base,
                "paths_relative_to": self.relative_base,
                "shown": len(files), "omitted": omitted,
                "omitted_files": omitted, "cap": MAX_READ_FILES,
                "complete": not reasons,
                "truncated": bool(reasons),
                "truncated_reason": "; ".join(reasons),
                "limits": {"max_files": MAX_READ_FILES,
                           "max_chars_per_file": per_file,
                           "max_total_chars": int(_clamp(
                               max_total_chars, 100, MAX_READ_CHARS))}}

    def file_info(self, path: str | Path) -> dict[str, Any]:
        file_path = self.resolve(path)
        if not file_path.exists():
            raise WorkspaceError("Il percorso non esiste", "path_missing", 404)
        stat = file_path.stat()
        info: dict[str, Any] = {
            "path": self.rel(file_path),
            "path_absolute": str(file_path),
            "relative_base": self.relative_base,
            "type": "directory" if file_path.is_dir() else "file",
            "size": stat.st_size, "mtime": int(stat.st_mtime),
        }
        if file_path.is_file() and stat.st_size <= 50_000_000:
            try:
                info["sha256"] = hash_file(file_path,
                                           max_bytes=50_000_000)
            except OSError:
                info["sha256"] = None
                info["sha256_error"] = "file cambiato durante l'hash"
        return info

    # -- patch atomica -------------------------------------------------------------
    def apply_patch(self, changes: Sequence[dict[str, Any]], *,
                    dry_run: bool = False,
                    include_diff: bool = False) -> dict[str, Any]:
        """Applica modifiche multi-file validate tutte prima di scrivere.

        Forme accettate per cambiamento:
        - ``{path, old, new, count=1, expected_sha256?}`` sostituzione esatta
          (``count`` = occorrenze attese, deve corrispondere);
        - ``{path, content, expected_sha256?}`` scrittura intera;
        - ``{path, content, create_only=True}`` solo file nuovo.
        Nessuna eliminazione: resta fuori da questo modulo per scelta.

        v48: modificare un file ESISTENTE senza ``expected_sha256``
        (o ``confirmation_token`` legato a percorso+sha corrente+
        contenuto proposto, restituito nel warning) non scrive nulla:
        ritorna ``requires_confirmation=True`` con warning strutturati.
        La creazione di un file nuovo resta libera (race esclusiva).
        """
        if not dry_run:
            self._require_write()
        if not changes or len(changes) > MAX_PATCH_CHANGES:
            raise WorkspaceError(
                f"Patch con 1..{MAX_PATCH_CHANGES} cambiamenti",
                "patch_invalid")
        planned: list[dict[str, Any]] = []
        seen_paths: set[Path] = set()
        seen_inodes: set[tuple[int, int]] = set()
        total_new = 0
        for change in changes:
            if not isinstance(change, dict) or "path" not in change:
                raise WorkspaceError("Cambiamento patch non valido",
                                     "patch_invalid")
            file_path = self.resolve(str(change["path"]))
            # Anche dry_run dichiara la policy: un piano "ok" verso
            # System32 che poi fallisce in scrittura è un falso via libera.
            self._require_write_allowed(str(change["path"]), file_path)
            if file_path in seen_paths:
                raise WorkspaceError(
                    f"Stesso file due volte nella patch: {change['path']}",
                    "patch_invalid")
            seen_paths.add(file_path)
            exists = file_path.is_file()
            if file_path.exists() and not exists:
                raise WorkspaceError("Il percorso esiste e non è un file",
                                     "patch_invalid")
            original = None
            if exists:
                info = file_path.stat()
                inode = (info.st_dev, info.st_ino)
                if inode in seen_inodes:
                    # Hard link / alias dello stesso file: due piani
                    # sullo stesso contenuto si sovrascriverebbero.
                    raise WorkspaceError(
                        f"Stesso file (hard link) due volte nella patch: "
                        f"{change['path']}", "patch_invalid")
                seen_inodes.add(inode)
                if info.st_size > MAX_PATCH_FILE_BYTES:
                    raise WorkspaceError(
                        f"File originale oltre {MAX_PATCH_FILE_BYTES} "
                        f"byte: {change['path']}",
                        "patch_too_large", 413)
                with open(file_path, "rb") as handle:
                    original = handle.read(MAX_PATCH_FILE_BYTES + 1)
                if len(original) > MAX_PATCH_FILE_BYTES:
                    raise WorkspaceError(
                        f"File originale oltre {MAX_PATCH_FILE_BYTES} "
                        f"byte: {change['path']}",
                        "patch_too_large", 413)
            if original is not None and b"\x00" in original[:8_192]:
                decoded = decode_text_bytes(original)
                if decoded is not None and decoded[1].startswith("utf-16"):
                    raise WorkspaceError(
                        f"File {decoded[1].upper()} non patchabile: "
                        f"convertilo in UTF-8 prima: {change['path']}",
                        "file_encoding")
                raise WorkspaceError(f"File binario non patchabile: "
                                     f"{change['path']}", "file_binary")
            expected = change.get("expected_sha256")
            if expected:
                expected_text = str(expected).strip().lower()
                if not re.fullmatch(r"[0-9a-f]{64}", expected_text):
                    raise WorkspaceError(
                        f"expected_sha256 non valido: {change['path']}",
                        "patch_invalid")
                current = hash_bytes(original) if original is not None else ""
                if current != expected_text:
                    raise WorkspaceError(
                        f"Il file è cambiato dall'ultima lettura: "
                        f"{change['path']}", "patch_conflict", 409)
            if change.get("create_only") and exists:
                raise WorkspaceError(f"Il file esiste già: {change['path']}",
                                     "patch_conflict", 409)
            if "content" in change:
                if not isinstance(change["content"], str):
                    raise WorkspaceError(
                        f"content non testuale: {change['path']}",
                        "patch_invalid")
                new_text = change["content"]
            elif "old" in change and "new" in change:
                if original is None:
                    raise WorkspaceError(
                        f"File da modificare inesistente: {change['path']}",
                        "path_missing", 404)
                if not isinstance(change["old"], str) or \
                        not isinstance(change["new"], str):
                    raise WorkspaceError(
                        f"old/new non testuali: {change['path']}",
                        "patch_invalid")
                old, new = change["old"], change["new"]
                if not old:
                    raise WorkspaceError("Testo da sostituire vuoto",
                                         "patch_invalid")
                try:
                    text = original.decode("utf-8", errors="strict")
                except UnicodeDecodeError as exc:
                    raise WorkspaceError(
                        f"File non UTF-8 non patchabile: {change['path']}",
                        "file_binary") from exc
                occurrences = text.count(old)
                try:
                    wanted = int(change.get("count", 1))
                except (TypeError, ValueError) as exc:
                    raise WorkspaceError(
                        f"count non valido: {change['path']}",
                        "patch_invalid") from exc
                if occurrences != wanted:
                    raise WorkspaceError(
                        f"Sostituzione non univoca in {change['path']}: "
                        f"{occurrences} occorrenze, attese {wanted}",
                        "patch_conflict", 409)
                new_text = text.replace(old, new)
            else:
                raise WorkspaceError(
                    "Cambiamento senza content né old/new", "patch_invalid")
            new_bytes = new_text.encode("utf-8")
            if len(new_bytes) > MAX_PATCH_FILE_BYTES:
                raise WorkspaceError(
                    f"File oltre {MAX_PATCH_FILE_BYTES} byte: "
                    f"{change['path']}", "patch_too_large", 413)
            total_new += len(new_bytes)
            if total_new > MAX_PATCH_TOTAL_BYTES:
                raise WorkspaceError("Patch oltre il tetto totale byte",
                                     "patch_too_large", 413)
            current_sha = hash_bytes(original) \
                if original is not None else None
            proposed_sha = hash_bytes(new_bytes)
            confirmation_token = hashlib.sha256("\0".join((
                str(file_path), current_sha or "", proposed_sha)
            ).encode("utf-8")).hexdigest() \
                if original is not None else None
            caller_token = str(
                change.get("confirmation_token") or "").strip().lower()
            confirmed = bool(
                original is None or expected or
                (caller_token and confirmation_token
                 and caller_token == confirmation_token))
            planned.append({
                "path": file_path, "original": original,
                "new_bytes": new_bytes,
                "mode": file_path.stat().st_mode if exists else None,
                "expected_sha256_present": bool(expected),
                "current_sha256": current_sha,
                "proposed_sha256": proposed_sha,
                "confirmation_token": confirmation_token,
                "confirmed": confirmed,
            })
        results = []
        for item in planned:
            old_text = (item["original"] or b"").decode(
                "utf-8", errors="replace")
            new_text = item["new_bytes"].decode("utf-8", errors="replace")
            entry: dict[str, Any] = {
                "path": self.rel(item["path"]),
                "path_absolute": str(item["path"]),
                "created": item["original"] is None,
                "bytes_before": len(item["original"] or b""),
                "bytes_after": len(item["new_bytes"]),
                "sha256_before": hash_bytes(item["original"])
                if item["original"] is not None else None,
                "sha256_after": hash_bytes(item["new_bytes"]),
                "line_delta": new_text.count("\n") - old_text.count("\n"),
                "expected_sha256_present":
                    item["expected_sha256_present"],
                "current_sha256": item["current_sha256"],
                "proposed_sha256": item["proposed_sha256"],
                "requires_confirmation": not item["confirmed"],
            }
            if not item["confirmed"]:
                entry["confirmation_token"] = item["confirmation_token"]
            if include_diff:
                diff = difflib.unified_diff(
                    old_text.splitlines(), new_text.splitlines(),
                    fromfile=entry["path"] + " (prima)",
                    tofile=entry["path"] + " (dopo)", lineterm="")
                entry["diff"] = compact_output(
                    "\n".join(diff), 4_000)["text"]
            results.append(entry)
        warnings = [{
            "code": "missing_expected_sha256",
            "message": "Patch NON scritta per questo file: "
                       "expected_sha256 mancante su file esistente. "
                       "Conferma con confirmation_token o "
                       "expected_sha256=current_sha256.",
            "path": entry["path"],
            "path_absolute": entry["path_absolute"],
            "current_sha256": entry["current_sha256"],
            "proposed_sha256": entry["proposed_sha256"],
            "confirmation_token": entry["confirmation_token"],
        } for entry in results if entry["requires_confirmation"]]
        if dry_run:
            return {"dry_run": True, "changed": results,
                    "results": results, "planned": results,
                    "written": False, "written_count": 0,
                    "requires_confirmation": bool(warnings),
                    "warnings": warnings,
                    "relative_base": self.relative_base,
                    "total": len(results), "shown": len(results),
                    "omitted": 0, "truncated": False,
                    "truncated_reason": "", "complete": True}
        if warnings:
            return {"dry_run": False, "success": False,
                    "changed": [], "results": [], "planned": results,
                    "written": False, "written_count": 0,
                    "requires_confirmation": True,
                    "warning": warnings[0], "warnings": warnings,
                    "warning_code": "missing_expected_sha256",
                    "relative_base": self.relative_base,
                    "total": len(results), "shown": len(results),
                    "omitted": 0, "truncated": False,
                    "truncated_reason": "", "complete": False,
                    "incomplete_reason":
                        "conferma richiesta: niente scritto",
                    "summary": "FAIL · patch non scritta: "
                               "expected_sha256 mancante, conferma "
                               "richiesta"}
        written: list[dict[str, Any]] = []
        try:
            for item in planned:
                file_path: Path = item["path"]
                file_path.parent.mkdir(parents=True, exist_ok=True)
                # Ricontrollo immediatamente prima della scrittura:
                # il file può essere cambiato dopo la validazione
                # (expected_sha256 non deve proteggere solo il piano).
                if item["original"] is None:
                    if file_path.exists():
                        raise WorkspaceError(
                            f"Il file è stato creato nel frattempo: "
                            f"{file_path}", "patch_conflict", 409)
                else:
                    with open(file_path, "rb") as handle:
                        current = handle.read(MAX_PATCH_FILE_BYTES + 1)
                    if current != item["original"]:
                        raise WorkspaceError(
                            f"Il file è cambiato dopo la validazione: "
                            f"{file_path}", "patch_conflict", 409)
                # Temp esclusivo con nome imprevedibile nella stessa
                # cartella: il nome fisso con pid si poteva pre-piantar
                # come symlink verso un altro file e write_bytes lo
                # seguiva, corrompendo la destinazione del link.
                fd, temp_name = tempfile.mkstemp(
                    prefix=file_path.name + ".muse-control-tmp-",
                    dir=str(file_path.parent))
                temporary = Path(temp_name)
                try:
                    with os.fdopen(fd, "wb") as handle:
                        handle.write(item["new_bytes"])
                    if item["mode"] is not None:
                        os.chmod(temporary, item["mode"] & 0o777)
                    if item["original"] is None:
                        # Creazione esclusiva: link atomico, mai
                        # sovrascrivere un file comparso in race.
                        os.link(temporary, file_path)
                        temporary.unlink()
                    else:
                        os.replace(temporary, file_path)
                finally:
                    try:
                        temporary.unlink(missing_ok=True)
                    except OSError:
                        pass
                written.append(item)
        except (OSError, WorkspaceError) as exc:
            rollback_errors = []
            for item in written:
                try:
                    if item["original"] is None:
                        item["path"].unlink(missing_ok=True)
                    else:
                        fd, temp_name = tempfile.mkstemp(
                            prefix=item["path"].name
                            + ".muse-control-rollback-",
                            dir=str(item["path"].parent))
                        rollback_temp = Path(temp_name)
                        try:
                            with os.fdopen(fd, "wb") as handle:
                                handle.write(item["original"])
                            os.replace(rollback_temp, item["path"])
                        finally:
                            rollback_temp.unlink(missing_ok=True)
                except OSError as rollback_exc:  # pragma: no cover
                    rollback_errors.append(str(rollback_exc))
            if isinstance(exc, WorkspaceError) and not written:
                raise
            raise WorkspaceError(
                f"Scrittura patch fallita, rollback eseguito: {exc}"
                + (f"; errori rollback: {rollback_errors}"
                   if rollback_errors else ""),
                "patch_write_failed", 500) from exc
        return {"dry_run": False, "success": True,
                "changed": results,
                "results": results, "planned": results,
                "written": True, "written_count": len(results),
                "requires_confirmation": False, "warnings": [],
                "relative_base": self.relative_base,
                "total": len(results), "shown": len(results),
                "omitted": 0, "truncated": False,
                "truncated_reason": "", "complete": True}

    # -- prune ----------------------------------------------------------------------
    def prune_backups(self, path: str | Path = ".", *,
                      older_than_days: float = 30.0, keep_newest: int = 3,
                      max_delete: int = 100,
                      dry_run: bool = True) -> dict[str, Any]:
        """Elenca (o rimuove) solo backup ``*.muse-control-backup-*`` vecchi.

        Default ``dry_run=True``: l'eliminazione vera richiede anche
        ``enable_write`` e resta cappata; tiene sempre i più recenti
        per ciascun file originale.
        """
        root = self.resolve(path)
        if not root.is_dir():
            raise WorkspaceError("La cartella non esiste", "path_missing", 404)
        if not dry_run:
            self._require_write()
            self._require_write_allowed(path, root, "delete")
        max_delete = int(_clamp(max_delete, 1, 500))
        keep_newest = int(_clamp(keep_newest, 0, 50))
        older = float(_clamp(older_than_days, 0.0, 36_500.0))
        cutoff = time.time() - older * 86_400
        groups: dict[str, list[tuple[float, Path, int]]] = {}
        deadline = time.monotonic() + MAX_SNAPSHOT_SECONDS
        scan_state: dict[str, Any] = {}
        for entry_path, is_dir, size, mtime, _d in self._walk(
                root, deadline, MAX_SNAPSHOT_FILES, scan_state):
            if is_dir or ".muse-control-backup-" not in entry_path.name:
                continue
            original = entry_path.name.split(".muse-control-backup-")[0]
            key = str(entry_path.parent / original)
            groups.setdefault(key, []).append((mtime, entry_path, size))
        candidates: list[tuple[float, Path, int]] = []
        for items in groups.values():
            items.sort(reverse=True)
            candidates.extend(
                item for item in items[keep_newest:] if item[0] < cutoff)
        candidates.sort()
        selected = candidates[:max_delete]
        deleted = 0
        if not dry_run:
            for _mtime, backup_path, _size in selected:
                try:
                    # Ricontrollo per-file: policy sul percorso vero
                    # e niente symlink/junction scambiati dopo lo scan.
                    self._require_write_allowed(
                        backup_path, backup_path.resolve(), "delete")
                    if backup_path.is_symlink() or \
                            ".muse-control-backup-" not in backup_path.name:
                        continue
                    backup_path.unlink()
                    deleted += 1
                except (OSError, WorkspaceError):
                    pass
        reasons = []
        if scan_state.get("truncated"):
            reasons.append(str(scan_state.get("reason")
                               or "limite scansione"))
        if len(candidates) > max_delete:
            reasons.append(f"limite {max_delete} eliminazioni")
        return {
            "dry_run": dry_run,
            "candidates": [{"path": self.rel(p),
                            "path_absolute": str(p), "size": size,
                            "mtime": int(mtime)}
                           for mtime, p, size in selected],
            "relative_base": self.relative_base,
            **self._walk_counters(scan_state),
            "candidate_bytes": sum(size for _m, _p, size in selected),
            # Totale vero solo se la scansione è completa.
            "total": (None if scan_state.get("truncated")
                      else len(candidates)),
            "shown": len(selected),
            # omitted int|null: null=sconosciuti se scansione
            # troncata (mai la stringa "sconosciuti" nel conteggio).
            "omitted": (None if scan_state.get("truncated")
                        else len(candidates) - len(selected)),
            "omitted_detail": {
                "candidates_beyond_limit": (
                    None if scan_state.get("truncated")
                    else len(candidates) - len(selected)),
                "files_unscanned": (
                    None if scan_state.get("truncated") else 0)},
            "omitted_count": (None if scan_state.get("truncated")
                              else len(candidates) - len(selected)),
            "omitted_text": (
                "sconosciuti (scansione troncata)"
                if scan_state.get("truncated")
                else str(len(candidates) - len(selected))),
            "cap": max_delete,
            "complete": not reasons,
            "truncated": bool(reasons),
            "truncated_reason": "; ".join(reasons),
            "deleted": deleted,
        }

    # -- job (delega confinata) -------------------------------------------------------
    def start_job(self, argv: Sequence[str], cwd: str | Path = ".",
                  **kwargs: Any) -> dict[str, Any]:
        if not self.enable_jobs:
            raise WorkspaceError("Job disabilitati in questo workspace",
                                 "jobs_disabled", 403)
        if isinstance(argv, (str, bytes)) or not argv:
            raise WorkspaceError("argv deve essere una lista non vuota "
                                 "(niente shell)", "job_argv_invalid")
        if len(argv) > MAX_ARGV_ITEMS or any(
                len(str(arg)) > MAX_ARGV_ITEM_CHARS for arg in argv):
            raise WorkspaceError("argv oltre i limiti", "job_argv_invalid")
        cwd_path = self.resolve(cwd)
        # Unica euristica dichiarata (registry_policy): argv intero e
        # singoli argomenti, poi gli script referenziati.
        reason = registry_modification_reason(
            " ".join(str(a) for a in argv))
        if not reason:
            for arg in argv:
                reason = registry_modification_reason(str(arg))
                if reason:
                    break
        if not reason:
            # Script referenziato in argv (anche argv[0]): i relativi
            # si risolvono rispetto alla cwd del job, non alla root
            # del workspace — prima si scansionava un altro file.
            # Scan su tutto il file in streaming, non 262k byte.
            for arg in argv:
                script = Path(str(arg)).expanduser()
                if not script.is_absolute():
                    script = cwd_path / script
                if script.suffix.lower() in {".ps1", ".psm1", ".bat",
                                              ".cmd", ".py", ".js",
                                              ".mjs", ".vbs", ".reg",
                                              ".hta", ".wsf", ".sh"} \
                        and script.is_file():
                    try:
                        reason = registry_reason_in_file(script)
                    except OSError:
                        continue
                    if reason:
                        reason += f" (in {script.name})"
                        break
        if reason:
            raise WorkspaceError(reason, "registry_write_blocked", 403)
        self._require_write_allowed(cwd, cwd_path, "write")
        return self.jobs.start(argv, cwd_path, **kwargs)

    def job_status(self, job_id: str, **kwargs: Any) -> dict[str, Any]:
        return self.jobs.status(job_id, **kwargs)

    def wait_job(self, job_id: str,
                 timeout: float | None = None) -> dict[str, Any]:
        return self.jobs.wait(job_id, timeout)

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        return self.jobs.cancel(job_id)

    def list_jobs(self) -> dict[str, Any]:
        return self.jobs.list_jobs()

    def selftest_status(self, report_dir: str | Path | None = None,
                        **kwargs: Any) -> dict[str, Any]:
        return selftest_status(report_dir, **kwargs)

    def selftest_quick(self, report_dir: str | Path | None = None,
                       **kwargs: Any) -> dict[str, Any]:
        return run_selftest_quick(report_dir, **kwargs)

    def prune_jobs(self, ttl_seconds: float = 3600.0) -> dict[str, Any]:
        return self.jobs.prune(ttl_seconds)

    def limits(self) -> dict[str, Any]:
        """Limiti dichiarati, per la pagina/coordinatore senza indovinare."""
        return {
            "roots": [str(root) for root in self.roots],
            "relative_base": self.relative_base,
            "path_policy": {
                "whole_pc": True,
                "default_folder": None,
                "read_allowed_everywhere": True,
                "write_blocked_system_dirs": list(
                    WRITE_BLOCKED_SYSTEM_DIRS),
                "policy_kind": "heuristic_path_policy",
                "policy_complete": False,
                "policy_note": (
                    "Canonizzazione device/UNC-admin/.. e rifiuto di "
                    "ADS, trailing dot/space e forme ambigue; non è "
                    "una sandbox (hard link/junction/ACL restano a "
                    "Windows)."),
                **registry_policy(),
            },
            "write_enabled": self.enable_write,
            "jobs_enabled": self.enable_jobs,
            "search": {"max_results": MAX_SEARCH_RESULTS,
                       "max_files": MAX_SEARCH_FILES,
                       "default_max_files": DEFAULT_SEARCH_FILES,
                       "max_seconds": MAX_SEARCH_SECONDS,
                       "default_max_seconds": DEFAULT_SEARCH_SECONDS,
                       "max_file_bytes": MAX_SEARCH_FILE_BYTES},
            "snapshot": {"max_files": MAX_SNAPSHOT_FILES,
                         "default_max_files": DEFAULT_SNAPSHOT_FILES,
                         "max_seconds": MAX_SNAPSHOT_SECONDS,
                         "default_max_seconds": DEFAULT_SNAPSHOT_SECONDS,
                         "max_entries": MAX_SNAPSHOT_ENTRIES},
            "error_schema": "{ok:false,error:'messaggio',"
                            "error_detail:{code,message,status}}",
            "patch": {"max_changes": MAX_PATCH_CHANGES,
                      "max_file_bytes": MAX_PATCH_FILE_BYTES,
                      "max_total_bytes": MAX_PATCH_TOTAL_BYTES},
            "jobs": {"max_concurrent": self.jobs.max_concurrent,
                     "max_retained": self.jobs.max_retained,
                     "output_chars_per_stream": MAX_JOB_OUTPUT_CHARS,
                     "max_seconds": MAX_JOB_SECONDS},
            "selftest": {
                "report_candidates": [
                    str(path) for path in selftest_report_candidates()],
                "status_method": "selftest_status",
                "quick_method": "selftest_quick",
                "quick_scope": SELFTEST_QUICK_SCOPE},
        }


if __name__ == "__main__":  # pragma: no cover - smoke manuale
    workspace = Workspace([Path.cwd()])
    print(workspace.snapshot(".", include_git=False)["tree"][:10])
    sys.exit(0)
