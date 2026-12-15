#!/usr/bin/env python3
"""Audit tecnico one-click v53 (backend, lettura / dry-run + selftest).

Scopo: un solo click in pagina, tutto il resto server-side. The operator (or
Claude) no longer has to click ogni superficie a mano per sapere se
UIA, conti, Desktop, Porta qui, Start/Edit, DXGI, WASAPI, switch
monitor, snapshot/search, clipboard, job, policy, export e selftest
sono sani: questo modulo li verifica in sequenza e produce un report
PASS/FAIL scaricabile (JSON + Markdown).

Garanzie (contratto del modulo, verificate dai test):
- NESSUN input fisico o semantico: mai click/tasti/digita/invoke/
  set_value/hover/expand, mai switch monitor reale, mai spostamento
  finestra, mai avvio app, mai scrittura clipboard, mai avvio/cancel
  di job reali, mai export scritto su disco. Porta qui / switch /
  Start / Edit sono solo *resolve* (piano calcolato, non eseguito);
  l'export e' la preview dry-run esistente e la sua ``preview_id``
  viene rimossa dalla memoria agent e mai messa nel report. UNICA
  scrittura possibile, dichiarata in ``side_effects``: se il report
  self-test e' assente/illeggibile/stale, l'audit genera il report
  quick server-side (``selftest_quick`` dell'agent) scrivendo solo
  report.json/html/txt nella cartella report dichiarata.
- Snapshot/search NON girano mai su una drive root (``C:\\``) o su
  un workspace enorme: root audit limitato dichiarato
  (``audit_root``/``audit_root_reason``), cioe' workspace esplicito
  limitato oppure fallback alla cartella app corrente
  (status/config/file agent). PASS solo con conti coerenti su quel
  root limitato; troncamenti restano dichiarati nei dettagli.
- Nessun leak nel report: niente token, niente contenuto clipboard
  (solo lunghezza), niente valori dei campi Edit, niente frame o
  base64 (solo byte + sha256), niente preview_id.
- Ogni check e' isolato in un thread con timeout proprio: un check
  che esplode o si impantana diventa FAIL dichiarato e gli altri
  proseguono. I dati condivisi (status, ui_tree, desktop, finestre,
  monitor) sono memoizzati: un fallimento non viene ri-tentato dai
  check dipendenti, che si dichiarano SKIP con la causa.
- Job asincrono con id/stato/progresso/cancel: doppio click =
  stesso job (dedup), cancel idempotente e prompt (il check in
  corso viene abbandonato e dichiarato, i restanti SKIP), deadline
  totale chiara. Un thread Python abbandonato non si puo' uccidere:
  il report lo dichiara (``abandoned_thread_alive``) invece di
  fingere un kill.

Integrazione (passo successivo, fuori da questo modulo):
aggiungere ``AuditMixin`` all'MRO di ``LocalAgent`` e mappare le
azioni di contratto su questi metodi (tutti ritornano dict JSON):

    audit_start(payload=None)   -> {job_id, status, progress, ...}
        payload opzionale: {checks: [id...], exclude: [id...],
        timeouts: {check_id: secondi}, total_timeout_seconds: float,
        workspace_path: str, monitor: str}
    audit_status(job_id="")     -> snapshot job (ultimo se vuoto):
        {job_id, status, verdict, progress:{completed,total,percent,
        current_check}, counts, checks:[...], ...}
    audit_cancel(job_id)        -> {job_id, cancel_requested,
        status, terminal_state, ...} (idempotente)
    audit_report(job_id, fmt)   -> {filename, content_type, content,
        verdict, complete} con fmt "json" | "md": da servire come
        download (Content-Disposition: attachment).
    audit_catalog()             -> elenco check (id/titolo/timeout)
    audit_run_sync(payload)     -> report completo sincrono (selftest)

In alternativa senza mixin: ``AuditRunner(agent)`` con gli stessi
metodi ``start/status/cancel/report/catalog/run_sync``. L'agent e'
usato solo via duck typing (metodi esistenti di LocalAgent); ogni
metodo assente diventa SKIP/FAIL dichiarato, mai un crash del job.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import platform
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

AUDIT_VERSION = "v53"

# Root audit limitato: oltre questa soglia (probe limitato nel tempo)
# snapshot/search non girano sul workspace richiesto ma sulla
# cartella app corrente, con fallback dichiarato.
AUDIT_ROOT_MAX_ENTRIES = 2000
AUDIT_ROOT_PROBE_SECONDS = 0.5
_AUDIT_ROOT_IGNORE_DIRS = frozenset({
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv",
    "venv", "dist", "build", "target", ".next", ".cache",
    ".pytest_cache", "site-packages"})
AUDIT_SCHEMA_VERSION = 1

PASS, FAIL, WARN, SKIP = "pass", "fail", "warn", "skip"
_TERMINAL_CHECK = {PASS, FAIL, WARN, SKIP}

# Metodi che l'audit non deve MAI invocare sull'agent: input fisico o
# semantico, effetti su finestre/monitor/app/file/job reali. Il check
# finale confronta questa lista con i metodi realmente invocati.
FORBIDDEN_AGENT_METHODS = frozenset({
    "click", "type_text", "press_key", "mouse_move", "mouse_button",
    "direct_click", "direct_drag", "direct_scroll", "direct_type",
    "direct_key",
    "scroll", "key_button", "semantic_invoke", "semantic_set_value",
    "semantic_focus", "semantic_hover", "semantic_expand",
    "semantic_select_field", "_semantic_select_field_targeted",
    "_activate_window_hwnd", "_activate_semantic_window",
    "semantic_context_menu", "window_action",
    "switch_monitor", "move_window_to_monitor",
    "move_foreground_to_monitor", "launch_app", "open_app_path",
    "open_desktop_file", "rename_desktop_file",
    "create_desktop_text_file", "dismiss_shell", "alt_tab",
    "raise_taskbar", "context_menu", "background_window",
    "set_physical_input", "set_capture_region", "write_text",
    "replace_text", "delete_file", "upload_file", "apply_patch",
    "run_script", "run_project_command", "start_job", "cancel_job",
    "cancel_command", "perform",
})

# (id, titolo, timeout default secondi, metodo check)
_CHECK_CATALOG: tuple[tuple[str, str, float, str], ...] = (
    ("safety_no_input", "Sicurezza: nessun input, stato fisico", 10.0,
     "_check_safety_no_input"),
    ("direct_primary_no_hud",
     "Primario diretto invisibile, HUD solo recupero, no mouse", 10.0,
     "_check_direct_primary_no_hud"),
    ("agent_status", "Stato agent / versione / build", 15.0,
     "_check_agent_status"),
    ("uia_scan", "Scan UIA (completezza, freschezza)", 30.0,
     "_check_uia_scan"),
    ("uia_counts", "Conti UIA (invarianti raw/mostrati/omessi)", 10.0,
     "_check_uia_counts"),
    ("self_scan_exclusion", "Self-scan escluso (pannello fuori)", 10.0,
     "_check_self_scan_exclusion"),
    ("desktop_counts", "Desktop: file, conti, omonimi", 20.0,
     "_check_desktop_counts"),
    ("windows_porta_qui", "Finestre e Porta qui (solo resolve)", 20.0,
     "_check_windows_porta_qui"),
    ("start_resolve", "Pulsante Start (solo resolve)", 10.0,
     "_check_start_resolve"),
    ("edit_resolve_no_leak", "Campo Edit (resolve, zero leak)", 15.0,
     "_check_edit_resolve_no_leak"),
    ("capture_dxgi", "Cattura frame / DXGI / fallback dichiarato", 30.0,
     "_check_capture_dxgi"),
    ("monitor_switch_dry_run", "Monitor e switch (dry-run)", 20.0,
     "_check_monitor_switch_dry_run"),
    ("wasapi_audio", "Audio WASAPI (peak/dispositivo)", 30.0,
     "_check_wasapi_audio"),
    ("app_catalog", "Catalogo app e ricerca (conti)", 60.0,
     "_check_app_catalog"),
    ("workspace_snapshot", "Snapshot workspace (conti)", 15.0,
     "_check_workspace_snapshot"),
    ("workspace_search", "Ricerca testo workspace (conti)", 15.0,
     "_check_workspace_search"),
    ("clipboard_readonly", "Clipboard (solo lettura, no contenuto)",
     20.0, "_check_clipboard_readonly"),
    ("jobs_readonly", "Job (solo lettura stato)", 15.0,
     "_check_jobs_readonly"),
    ("policy_dry_run", "Policy percorsi/registro (dry-run)", 15.0,
     "_check_policy_dry_run"),
    ("export_dry_run", "Export social (preview dry-run)", 45.0,
     "_check_export_dry_run"),
    ("selftest_report", "Report self-test Windows", 15.0,
     "_check_selftest_report"),
    ("no_side_effects", "Verifica finale: zero effetti collaterali",
     10.0, "_check_no_side_effects"),
)
CHECK_IDS = tuple(item[0] for item in _CHECK_CATALOG)

_SENSITIVE_KEY = re.compile(
    r"(token|secret|password|passwd|preview_id|base64|clipboard$|"
    r"^value$|help_text|authorization|cookie)", re.IGNORECASE)

def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(
        timespec="seconds")

def _int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        return None

def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None

def _clip(value: Any, limit: int = 160) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"

def _sanitize(value: Any, depth: int = 0) -> Any:
    """Rete finale anti-leak sui dettagli del report."""
    if depth > 6:
        return _clip(value, 80)
    if isinstance(value, dict):
        return {str(key): _sanitize(item, depth + 1)
                for key, item in value.items()
                if not _SENSITIVE_KEY.search(str(key))}
    if isinstance(value, (list, tuple)):
        return [_sanitize(item, depth + 1) for item in value[:60]]
    if isinstance(value, (str, int, float, bool)) or value is None:
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return _clip(value, 500) if isinstance(value, str) else value
    return _clip(value, 200)

def _result(status: str, summary: str,
            details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"status": status, "summary": _clip(summary, 300),
            "details": _sanitize(details or {})}

def _counts_from_checks(checks: Any) -> dict[str, int]:
    """UNICA fonte dei conteggi audit: gli esiti dei check.

    Snapshot job, summary, report JSON e report Markdown devono
    dire gli stessi numeri per lo stesso job (mai 17 pass/4 warn
    nel report e 20/1 nel summary): tutti contano da qui, dai
    check terminali presenti nello snapshot.
    """
    items = [item for item in (checks or [])
             if isinstance(item, dict)]
    return {name: sum(1 for item in items
                      if item.get("status") == name)
            for name in (PASS, FAIL, WARN, SKIP,
                         "pending", "running")}

class _CheckSkip(Exception):
    """Check non eseguibile per causa dichiarata (dipendenza giu')."""

class _Context:
    """Dati condivisi tra check: memoizzati, errori memoizzati.

    Tutte le chiamate all'agent passano da ``call`` cosi' il check
    finale puo' provare quali metodi sono stati invocati davvero.
    """

    def __init__(self, agent: Any, options: dict[str, Any]) -> None:
        self.agent = agent
        self.options = options
        self.invoked: list[str] = []
        self._cache: dict[str, Any] = {}
        self._errors: dict[str, BaseException] = {}
        self.before: dict[str, Any] = {}
        self.export_planned: dict[str, Any] = {}
        self.selftest_write: dict[str, Any] = {}
        self._root_info: dict[str, Any] | None = None
        self._audit_root_info: dict[str, Any] | None = None

    def call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        method = getattr(self.agent, name, None)
        if not callable(method):
            raise _CheckSkip(f"metodo agent assente: {name}")
        self.invoked.append(name)
        return method(*args, **kwargs)

    def has(self, name: str) -> bool:
        return callable(getattr(self.agent, name, None))

    def memo(self, key: str, producer: Callable[[], Any]) -> Any:
        if key in self._cache:
            return self._cache[key]
        if key in self._errors:
            raise _CheckSkip(
                f"{key} non disponibile: {self._errors[key]}")
        try:
            value = producer()
        except _CheckSkip:
            raise
        except Exception as exc:  # memoizza: niente retry a cascata
            self._errors[key] = exc
            raise _CheckSkip(f"{key} fallito: {type(exc).__name__}: "
                             f"{_clip(exc, 200)}") from exc
        self._cache[key] = value
        return value

    def status(self) -> dict[str, Any]:
        value = self.memo("status", lambda: self.call("status"))
        if not isinstance(value, dict):
            raise _CheckSkip("status() non ha restituito un oggetto")
        return value

    def system(self) -> str:
        try:
            return str(self.status().get("system") or
                       platform.system())
        except _CheckSkip:
            return platform.system()

    def is_windows(self) -> bool:
        return self.system().lower().startswith("win")

    @staticmethod
    def _stale_runtime_default(path_text: str) -> bool:
        """Default di una estrazione muse-control-vNN inesistente.

        Solo quel pattern (v47 rimasto in campo/bozza dopo
        l'aggiornamento) viene migrato: un percorso scelto
        dall'utente, anche inesistente, resta dichiarato com'e'.
        """
        segments = re.split(r"[\\/]+", str(path_text or ""))
        if not any(re.fullmatch(r"muse-control-v\d+", segment.strip(),
                                re.IGNORECASE)
                   for segment in segments):
            return False
        try:
            return not Path(path_text).expanduser().is_dir()
        except (OSError, ValueError):
            return True

    def _declared_base(self) -> str:
        try:
            status = self.status()
            base = status.get("base_root")
            if base and not self._stale_runtime_default(str(base)):
                return str(base)
            for root in status.get("roots") or []:
                if root and not self._stale_runtime_default(str(root)):
                    return str(root)
        except _CheckSkip:
            pass
        config = getattr(self.agent, "config", None)
        roots = getattr(config, "roots", None) or []
        return str(roots[0]) if roots else str(Path.home())

    def base_root(self) -> str:
        if self._root_info is not None:
            return str(self._root_info["root"])
        override = str(self.options.get("workspace_path") or "").strip()
        info: dict[str, Any] = {"root": "", "migrated": False,
                                "migrated_from": None, "reason": ""}
        if override and not self._stale_runtime_default(override):
            info["root"] = override
            info["reason"] = "workspace_path esplicito"
        elif override:
            # Default runtime di una versione precedente e
            # inesistente (report reale: ...\muse-control-v47\
            # muse-control-v47 con agent v48): prima la cartella
            # della versione corrente allo stesso livello, se
            # esiste; altrimenti la base/root corrente dichiarata.
            root = ""
            try:
                version = str(self.status().get("app_version") or "")
            except _CheckSkip:
                version = ""
            if re.fullmatch(r"v\d+", version):
                candidate = re.sub(
                    r"muse-control-v\d+",
                    f"muse-control-{version}", override,
                    flags=re.IGNORECASE)
                if candidate != override:
                    try:
                        if Path(candidate).expanduser().is_dir():
                            root = candidate
                    except (OSError, ValueError):
                        root = ""
            if not root:
                root = self._declared_base()
            info.update({
                "root": root, "migrated": True,
                "migrated_from": _clip(override, 300),
                "reason": "default runtime versione precedente "
                          "inesistente: migrato a root/base corrente"})
        else:
            info["root"] = self._declared_base()
            info["reason"] = "base/root corrente dichiarata"
        self._root_info = info
        return str(info["root"])

    def workspace_root_info(self) -> dict[str, Any]:
        self.base_root()
        return dict(self._root_info or {})

    # -- root audit limitato (snapshot/search) -------------------------
    @staticmethod
    def _is_drive_root(path_text: str) -> bool:
        """Drive root sintattica, anche per path Windows su Linux."""
        text = str(path_text or "").strip()
        if not text:
            return False
        if re.fullmatch(r"[A-Za-z]:[\\/]?", text):
            return True
        if re.fullmatch(r"[\\/]+", text):
            return True
        if re.fullmatch(r"\\\\[^\\/]+[\\/][^\\/]+[\\/]?", text):
            return True  # root di share UNC
        try:
            path = Path(text).expanduser()
            return path.is_absolute() and path.parent == path
        except (OSError, ValueError):
            return False

    @staticmethod
    def _probe_root_size(path_text: str) -> dict[str, Any]:
        """Probe limitato: conta voci fino a cap/tempo, mai scan pieno.

        Non segue symlink, pota cartelle generate/ignore note. Oltre
        cap o deadline il root e' dichiarato troppo grande per
        snapshot/search audit (fallback cartella app).
        """
        probe: dict[str, Any] = {
            "entries_seen": 0, "max_entries": AUDIT_ROOT_MAX_ENTRIES,
            "probe_seconds_cap": AUDIT_ROOT_PROBE_SECONDS,
            "too_large": False, "probe_truncated": False,
            "unreadable_dirs": 0}
        root = Path(path_text).expanduser()
        deadline = time.monotonic() + AUDIT_ROOT_PROBE_SECONDS
        stack = [root]
        while stack:
            current = stack.pop()
            try:
                with os.scandir(current) as entries:
                    for entry in entries:
                        probe["entries_seen"] += 1
                        if probe["entries_seen"] > \
                                AUDIT_ROOT_MAX_ENTRIES:
                            probe["too_large"] = True
                            probe["probe_truncated"] = True
                            return probe
                        if probe["entries_seen"] % 128 == 0 and \
                                time.monotonic() > deadline:
                            probe["too_large"] = True
                            probe["probe_truncated"] = True
                            return probe
                        try:
                            if entry.is_dir(follow_symlinks=False) \
                                    and entry.name.casefold() not in \
                                    _AUDIT_ROOT_IGNORE_DIRS:
                                stack.append(Path(entry.path))
                        except OSError:
                            probe["unreadable_dirs"] += 1
            except OSError:
                probe["unreadable_dirs"] += 1
        return probe

    def _app_root_candidates(self) -> list[tuple[str, str]]:
        """Cartella app corrente: status, config, file agent, modulo."""
        candidates: list[tuple[str, str]] = []
        try:
            status = self.status()
            for key in ("app_root", "app_dir", "project_root",
                        "install_dir"):
                if status.get(key):
                    candidates.append(
                        (str(status[key]), f"status.{key}"))
            if status.get("src_dir"):
                candidates.append(
                    (str(Path(str(status["src_dir"])).parent),
                     "status.src_dir"))
        except _CheckSkip:
            pass
        config = getattr(self.agent, "config", None)
        for key in ("app_root", "app_dir", "project_root"):
            value = getattr(config, key, None)
            if value:
                candidates.append((str(value), f"config.{key}"))
        runtime_dir = getattr(config, "runtime_dir", None)
        if runtime_dir and Path(str(runtime_dir)).name == "runtime":
            candidates.append(
                (str(Path(str(runtime_dir)).parent),
                 "config.runtime_dir"))
        module_file = getattr(type(self.agent), "__module__", "")
        try:
            import sys as _sys
            module = _sys.modules.get(str(module_file))
            agent_file = getattr(module, "__file__", None)
            if agent_file and Path(str(agent_file)).name == "agent.py":
                candidates.append(
                    (str(Path(str(agent_file)).resolve().parent.parent),
                     "file agent"))
        except Exception:
            pass
        candidates.append(
            (str(Path(__file__).resolve().parent.parent),
             "file modulo audit"))
        unique: list[tuple[str, str]] = []
        for path_text, source in candidates:
            if path_text and all(path_text != seen
                                 for seen, _s in unique):
                unique.append((path_text, source))
        return unique

    def _within_declared_roots(self, path_text: str) -> bool:
        """Candidato dentro le roots consentite dell'agent.

        Roots drive-root = PC intero dichiarato (whole_pc_roots):
        contengono la cartella app su qualunque drive elencato.
        Con roots confinate a progetti, un app_root fuori roots
        farebbe fallire snapshot/search con 403: si passa al
        candidato successivo dentro le roots.
        """
        roots: list[str] = []
        try:
            status = self.status()
            roots = [str(root) for root in (status.get("roots") or [])
                     if root]
            if status.get("base_root"):
                roots.append(str(status["base_root"]))
        except _CheckSkip:
            pass
        config = getattr(self.agent, "config", None)
        roots += [str(root) for root in
                  (getattr(config, "roots", None) or []) if root]
        if not roots or any(self._is_drive_root(root)
                            for root in roots):
            return True
        try:
            candidate = Path(path_text).expanduser().resolve()
        except (OSError, ValueError):
            return False
        for root in roots:
            try:
                if candidate.is_relative_to(
                        Path(root).expanduser().resolve()):
                    return True
            except (OSError, ValueError):
                continue
        return False

    def _limited_app_root(self) -> tuple[str, str, dict[str, Any]]:
        for path_text, source in self._app_root_candidates():
            if self._is_drive_root(path_text):
                continue
            if not self._within_declared_roots(path_text):
                continue
            try:
                if not Path(path_text).expanduser().is_dir():
                    continue
            except (OSError, ValueError):
                continue
            probe = self._probe_root_size(path_text)
            if not probe["too_large"]:
                return path_text, source, probe
            src = Path(path_text).expanduser() / "src"
            if src.is_dir():
                src_probe = self._probe_root_size(str(src))
                if not src_probe["too_large"]:
                    return str(src), source + "/src", src_probe
        # Ultima spiaggia dichiarata: cartella del modulo audit.
        fallback = str(Path(__file__).resolve().parent)
        return fallback, "file modulo audit (src)", \
            self._probe_root_size(fallback)

    def audit_root_info(self) -> dict[str, Any]:
        """Root limitato per snapshot/search, con motivo dichiarato.

        workspace_path/base espliciti e limitati restano quelli
        scelti; drive root o workspace enorme cadono sulla cartella
        app corrente (mai scan di ``C:\\``). Un percorso esplicito
        inesistente non versionato resta com'e': FAIL onesto, mai
        sostituzione silenziosa di una scelta.
        """
        if self._audit_root_info is not None:
            return dict(self._audit_root_info)
        requested = self.base_root()
        base_info = self.workspace_root_info()
        info: dict[str, Any] = {
            **base_info,
            "requested_root": _clip(requested, 300),
            "audit_root": requested,
            "fallback": False,
            "audit_root_reason": "",
            "probe": None,
            "max_entries": AUDIT_ROOT_MAX_ENTRIES,
        }
        explicit_missing = bool(
            str(self.options.get("workspace_path") or "").strip()
            and not base_info.get("migrated"))
        exists = False
        try:
            exists = Path(requested).expanduser().is_dir()
        except (OSError, ValueError):
            exists = False
        if self._is_drive_root(requested):
            root, source, probe = self._limited_app_root()
            info.update({
                "root": root, "audit_root": root, "fallback": True,
                "fallback_source": source, "probe": probe,
                "audit_root_reason":
                    f"root richiesto {requested} e' una drive root: "
                    "snapshot/search audit su cartella app corrente "
                    f"limitata ({source}), mai scan dell'intero disco",
            })
        elif exists:
            probe = self._probe_root_size(requested)
            info["probe"] = probe
            if probe["too_large"]:
                root, source, app_probe = self._limited_app_root()
                info.update({
                    "root": root, "audit_root": root,
                    "fallback": True, "fallback_source": source,
                    "fallback_probe": app_probe,
                    "audit_root_reason":
                        f"workspace richiesto troppo grande per "
                        f"l'audit (oltre {AUDIT_ROOT_MAX_ENTRIES} voci "
                        f"o probe oltre {AUDIT_ROOT_PROBE_SECONDS:g} s; "
                        f"viste {probe['entries_seen']}): fallback "
                        f"dichiarato a cartella app corrente limitata "
                        f"({source})",
                })
            else:
                info["audit_root_reason"] = (
                    "workspace/root richiesto limitato: "
                    f"{probe['entries_seen']} voci nel probe "
                    f"(cap {AUDIT_ROOT_MAX_ENTRIES})")
        elif explicit_missing:
            info["audit_root_reason"] = (
                "workspace_path esplicito inesistente: nessun "
                "fallback, esito dichiarato sul percorso scelto")
        else:
            info["audit_root_reason"] = (
                "root dichiarato non esistente: nessun fallback "
                "oltre la migrazione gia' dichiarata")
        info["reason"] = info["audit_root_reason"] \
            if info["fallback"] else base_info.get("reason", "")
        self._audit_root_info = info
        return dict(info)

    def audit_root(self) -> str:
        return str(self.audit_root_info()["audit_root"])

    def tree(self) -> dict[str, Any]:
        def produce() -> dict[str, Any]:
            try:
                value = self.call("ui_tree", force=True, budget_ms=4500)
            except TypeError:
                value = self.call("ui_tree")
            if not isinstance(value, dict):
                raise ValueError("ui_tree() non ha restituito un oggetto")
            return value
        return self.memo("ui_tree", produce)

    def elements(self) -> list[dict[str, Any]]:
        return [item for item in (self.tree().get("elements") or [])
                if isinstance(item, dict)]

    def windows(self) -> list[dict[str, Any]]:
        def produce() -> list[dict[str, Any]]:
            from_tree = [w for w in (self.tree().get("windows") or [])
                         if isinstance(w, dict)]
            if from_tree:
                return from_tree
            value = self.call("list_windows")
            return [w for w in (value or []) if isinstance(w, dict)]
        return self.memo("windows", produce)

    def desktop(self) -> list[dict[str, Any]]:
        def produce() -> list[dict[str, Any]]:
            value = self.call("desktop_files")
            return [d for d in (value or []) if isinstance(d, dict)]
        return self.memo("desktop_files", produce)

    def monitors(self) -> list[dict[str, Any]]:
        def produce() -> list[dict[str, Any]]:
            if self.has("list_monitors_action"):
                value = self.call("list_monitors_action")
                if isinstance(value, dict):
                    return [m for m in (value.get("monitors") or [])
                            if isinstance(m, dict)]
            value = self.call("available_monitors", refresh=True)
            return [m for m in (value or []) if isinstance(m, dict)]
        return self.memo("monitors", produce)

    def selected_monitor(self) -> str:
        override = str(self.options.get("monitor") or "").strip()
        if override:
            return override
        try:
            status = self.status()
            return str(status.get("selected_monitor")
                       or status.get("monitor") or "primary")
        except _CheckSkip:
            config = getattr(self.agent, "config", None)
            return str(getattr(config, "monitor", "primary")
                       or "primary")

def _element_brief(item: dict[str, Any]) -> dict[str, Any]:
    """Identita' elemento senza valore/help_text (possibile chat)."""
    return {
        "name": _clip(item.get("display_name") or item.get("name"), 120),
        "role": _clip(item.get("role"), 40),
        "automation_id": _clip(item.get("automation_id"), 80),
        "source": _clip(item.get("source"), 40),
        "id": _clip(item.get("id"), 80),
        "native_handle": _int(item.get("native_handle")),
        "bounds": {key: _int(item.get(key))
                   for key in ("x", "y", "width", "height")},
        "enabled": bool(item.get("enabled", True)),
        "editable": bool(item.get("editable")),
        "password": bool(item.get("password")),
        "patterns": [_clip(p, 40) for p in (item.get("patterns") or [])
                     if isinstance(p, str)][:12],
    }

class AuditRunner:
    """Job di audit asincrono sopra un agent duck-typed."""

    MAX_RETAINED_JOBS = 10
    RETENTION_SECONDS = 3600.0

    def __init__(self, agent: Any) -> None:
        self.agent = agent
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._counter = 0

    @staticmethod
    def catalog() -> dict[str, Any]:
        return {"audit_version": AUDIT_VERSION,
                "schema_version": AUDIT_SCHEMA_VERSION,
                "checks": [{"id": cid, "title": title,
                            "timeout_seconds": timeout}
                           for cid, title, timeout, _ in _CHECK_CATALOG],
                "total": len(_CHECK_CATALOG),
                "side_effects": "sola lettura e dry-run; unica "
                                "scrittura possibile: report "
                                "selftest quick (report.json/html/"
                                "txt) nella cartella report "
                                "dichiarata se assente/stale",
                "forbidden_agent_methods":
                    sorted(FORBIDDEN_AGENT_METHODS)}

    @staticmethod
    def _normalize_options(payload: dict[str, Any] | None
                           ) -> dict[str, Any]:
        payload = dict(payload or {})
        # checks=[] esplicito = errore (selezione vuota), non "tutti".
        include = payload["checks"] if "checks" in payload else \
            payload.get("include")
        exclude = payload.get("exclude") or []
        for label, value in (("checks", include), ("exclude", exclude)):
            if value is not None and not isinstance(value, (list, tuple)):
                raise ValueError(f"{label} deve essere una lista di id")
            unknown = [str(v) for v in (value or [])
                       if str(v) not in CHECK_IDS]
            if unknown:
                raise ValueError(
                    "check sconosciuti: " + ", ".join(unknown)
                    + "; validi: " + ", ".join(CHECK_IDS))
        selected = [cid for cid in CHECK_IDS
                    if (include is None
                        or cid in [str(v) for v in include])
                    and cid not in [str(v) for v in exclude]]
        if not selected:
            raise ValueError("nessun check selezionato")
        raw_timeouts = payload["timeouts"] if "timeouts" in payload \
            else {}
        if not isinstance(raw_timeouts, dict):
            raise ValueError("timeouts deve essere un oggetto "
                             "{check_id: secondi}")
        timeouts: dict[str, float] = {}
        for cid, _title, default, _fn in _CHECK_CATALOG:
            value = _num(raw_timeouts.get(cid, default))
            timeouts[cid] = min(180.0, max(0.05, value or default))
        total = _num(payload.get("total_timeout_seconds"))
        return {
            "checks": selected,
            "timeouts": timeouts,
            "total_timeout_seconds": min(
                1800.0, max(1.0, total or 600.0)),
            "workspace_path": _clip(payload.get("workspace_path"), 500),
            "monitor": _clip(payload.get("monitor"), 40),
            "selftest_report_dir": _clip(
                payload.get("selftest_report_dir"), 500),
        }

    def start(self, payload: dict[str, Any] | None = None
              ) -> dict[str, Any]:
        options = self._normalize_options(payload)
        with self._lock:
            self._prune_locked()
            for job in self._jobs.values():
                if job["status"] in ("queued", "running"):
                    # Doppio click / doppia tab: stesso job, mai due
                    # audit concorrenti sullo stesso agent.
                    snapshot = self._snapshot_locked(job)
                    snapshot["deduplicated"] = True
                    snapshot["summary"] = (
                        "Audit gia' in corso: restituito il job "
                        "esistente (nessun secondo audit avviato)")
                    return snapshot
            job = self._new_job_locked(options)
        thread = threading.Thread(
            target=self._run_job, args=(job,), daemon=True,
            name=f"muse-audit-{job['job_id']}")
        thread.start()
        return self.job_status(job["job_id"])

    def run_sync(self, payload: dict[str, Any] | None = None
                 ) -> dict[str, Any]:
        """Audit sincrono completo (selftest/CLI): stesso report."""
        options = self._normalize_options(payload)
        with self._lock:
            self._prune_locked()
            running = [j for j in self._jobs.values()
                       if j["status"] in ("queued", "running")]
            if running:
                raise ValueError(
                    "audit gia' in corso: job "
                    + running[0]["job_id"]
                    + " (usa audit_status/audit_cancel)")
            job = self._new_job_locked(options)
        self._run_job(job)
        return self.job_status(job["job_id"])

    def _new_job_locked(self, options: dict[str, Any]
                        ) -> dict[str, Any]:
        self._counter += 1
        job_id = f"audit-{self._counter}-{uuid.uuid4().hex[:8]}"
        titles = {cid: title for cid, title, _t, _f in _CHECK_CATALOG}
        job: dict[str, Any] = {
            "job_id": job_id,
            "status": "queued",
            "verdict": None,
            "terminal_state": None,
            "created_at": _now_iso(),
            "started_at": None,
            "finished_at": None,
            "_started_mono": None,
            "_finished_mono": None,
            "options": {key: options[key] for key in (
                "checks", "total_timeout_seconds", "workspace_path",
                "monitor", "selftest_report_dir")},
            "selftest_write": {},
            "_options_full": options,
            "checks": [{
                "id": cid, "title": titles[cid], "status": "pending",
                "summary": "", "details": {}, "duration_ms": None,
                "timeout_seconds": options["timeouts"][cid],
            } for cid in options["checks"]],
            "current_check": None,
            "cancel_requested": False,
            "_cancel_event": threading.Event(),
            "invoked_methods": [],
            "environment": {},
            "error": None,
        }
        self._jobs[job_id] = job
        return job

    def _prune_locked(self) -> None:
        now = time.monotonic()
        finished = [job for job in self._jobs.values()
                    if job["status"] not in ("queued", "running")]
        for job in finished:
            done = job.get("_finished_mono") or now
            if now - done > self.RETENTION_SECONDS:
                self._jobs.pop(job["job_id"], None)
        finished = sorted(
            (j for j in self._jobs.values()
             if j["status"] not in ("queued", "running")),
            key=lambda j: j.get("_finished_mono") or 0.0)
        while len(finished) > self.MAX_RETAINED_JOBS:
            self._jobs.pop(finished.pop(0)["job_id"], None)

    def _find(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            if job_id:
                return self._jobs.get(str(job_id))
            if not self._jobs:
                return None
            return max(self._jobs.values(),
                       key=lambda j: j["created_at"])

    def job_status(self, job_id: str = "") -> dict[str, Any]:
        job = self._find(job_id)
        if job is None:
            return {"found": False, "job_id": str(job_id or ""),
                    "status": "not_found", "verdict": None,
                    "status_code": 404,
                    "summary": "Nessun audit trovato"
                               + (f" con id {job_id}" if job_id else
                                  ": avvia audit_start")}
        with self._lock:
            return self._snapshot_locked(job)

    def cancel(self, job_id: str) -> dict[str, Any]:
        job = self._find(job_id)
        if job is None:
            return {"found": False, "job_id": str(job_id or ""),
                    "cancel_requested": False, "status": "not_found",
                    "terminal_state": "not_found", "status_code": 404,
                    "summary": f"Audit {job_id} non trovato"}
        with self._lock:
            if job["status"] in ("queued", "running"):
                job["cancel_requested"] = True
                job["_cancel_event"].set()
                snapshot = self._snapshot_locked(job)
                snapshot["summary"] = (
                    "Annullamento richiesto: il check in corso viene "
                    "abbandonato e dichiarato, i restanti SKIP")
                return snapshot
            snapshot = self._snapshot_locked(job)
            snapshot["summary"] = (
                f"Audit gia' terminato ({job['terminal_state']}): "
                "cancel idempotente, nulla da annullare")
            return snapshot

    def report(self, job_id: str = "", fmt: str = "json"
               ) -> dict[str, Any]:
        """Report scaricabile: contenuto + filename + content-type."""
        fmt = str(fmt or "json").strip().lower()
        if fmt not in ("json", "md", "markdown"):
            raise ValueError("formato report non valido: usa json o md")
        snapshot = self.job_status(job_id)
        if not snapshot.get("found", True):
            return snapshot
        stamp = re.sub(r"[^0-9A-Za-z]+", "-",
                       str(snapshot.get("started_at")
                           or snapshot["created_at"]))[:19]
        verdict = str(snapshot.get("verdict") or "RUNNING")
        if fmt == "json":
            content = json.dumps(snapshot, ensure_ascii=False,
                                 indent=2) + "\n"
            filename = f"muse-audit-{verdict}-{stamp}.json"
            content_type = "application/json; charset=utf-8"
        else:
            content = render_audit_markdown(snapshot)
            filename = f"muse-audit-{verdict}-{stamp}.md"
            content_type = "text/markdown; charset=utf-8"
        return {"found": True, "job_id": snapshot["job_id"],
                "verdict": snapshot.get("verdict"),
                "status": snapshot["status"],
                "complete": snapshot["status"] not in
                ("queued", "running"),
                "filename": filename, "content_type": content_type,
                "content_disposition":
                    f'attachment; filename="{filename}"',
                "content": content,
                "bytes": len(content.encode("utf-8"))}

    def _snapshot_locked(self, job: dict[str, Any]) -> dict[str, Any]:
        checks = copy.deepcopy(job["checks"])
        counts = _counts_from_checks(checks)
        total = len(checks)
        completed = sum(counts[name] for name in _TERMINAL_CHECK)
        started = job.get("_started_mono")
        finished = job.get("_finished_mono")
        elapsed = None
        if started is not None:
            elapsed = round(((finished or time.monotonic()) - started)
                            * 1000)
        invoked = list(job.get("invoked_methods") or [])
        return {
            "found": True,
            "schema_version": AUDIT_SCHEMA_VERSION,
            "audit_version": AUDIT_VERSION,
            "job_id": job["job_id"],
            "status": job["status"],
            "verdict": job["verdict"],
            "terminal_state": job["terminal_state"],
            "created_at": job["created_at"],
            "started_at": job["started_at"],
            "finished_at": job["finished_at"],
            "duration_ms": elapsed,
            "cancel_requested": bool(job["cancel_requested"]),
            "progress": {
                "completed": completed, "total": total,
                "percent": round(100.0 * completed / total, 1)
                if total else 100.0,
                "current_check": job["current_check"],
                "elapsed_ms": elapsed,
                "total_timeout_seconds":
                    job["options"]["total_timeout_seconds"],
            },
            "counts": counts,
            "counts_source": "checks terminali dello stesso job",
            "checks": checks,
            "options": copy.deepcopy(job["options"]),
            "environment": copy.deepcopy(job["environment"]),
            "invoked_methods": invoked,
            "forbidden_invoked": sorted(
                set(invoked) & FORBIDDEN_AGENT_METHODS),
            "side_effects": self._side_effects_locked(job),
            "error": job["error"],
            "summary": self._job_summary(job, counts),
        }

    @staticmethod
    def _side_effects_locked(job: dict[str, Any]) -> dict[str, Any]:
        """Effetti collaterali onesti: unica scrittura possibile e'
        il report selftest quick dichiarato, mai input/chat/app."""
        write = copy.deepcopy(job.get("selftest_write") or {})
        generated = bool(write.get("generated"))
        return {
            "physical_input": False, "semantic_input": False,
            "chat_input": False, "apps_opened": False,
            "file_writes": generated,
            "selftest_report_written": generated,
            "selftest_report_dir": write.get("report_dir")
            if generated else None,
            "selftest_write_files": write.get("write_files")
            if generated else [],
            "export_written": False, "clipboard_writes": False,
            "jobs_started_or_cancelled": False,
            "monitor_switched": False, "windows_moved": False,
            "note": ("sola lettura + resolve/dry-run server-side; "
                     "scritto solo il report selftest quick nella "
                     "cartella report dichiarata"
                     if generated else
                     "sola lettura + resolve/dry-run server-side; "
                     "nessuna scrittura (report selftest gia' "
                     "presente o generazione non riuscita/"
                     "non disponibile)"),
        }

    @staticmethod
    def _job_summary(job: dict[str, Any], counts: dict[str, int]
                     ) -> str:
        if job["status"] in ("queued", "running"):
            current = job["current_check"] or "avvio"
            return f"Audit in corso: {current}"
        verdict = job["verdict"] or job["terminal_state"] or "?"
        return (f"Audit {verdict}: {counts[PASS]} pass, "
                f"{counts[FAIL]} fail, {counts[WARN]} warn, "
                f"{counts[SKIP]} skip")

    def _run_job(self, job: dict[str, Any]) -> None:
        options = job["_options_full"]
        ctx = _Context(self.agent, options)
        with self._lock:
            job["status"] = "running"
            job["started_at"] = _now_iso()
            job["_started_mono"] = time.monotonic()
        deadline = time.monotonic() + options["total_timeout_seconds"]
        try:
            ctx.before = self._before_snapshot(ctx)
            methods = {cid: fn for cid, _t, _to, fn in _CHECK_CATALOG}
            for entry in job["checks"]:
                cid = entry["id"]
                if job["_cancel_event"].is_set():
                    self._finish_check(job, entry, _result(
                        SKIP, "Non eseguito: audit annullato",
                        {"reason": "cancelled"}), 0)
                    continue
                if time.monotonic() >= deadline:
                    self._finish_check(job, entry, _result(
                        SKIP, "Non eseguito: deadline totale audit "
                              "superata",
                        {"reason": "total_timeout",
                         "total_timeout_seconds":
                             options["total_timeout_seconds"]}), 0)
                    continue
                with self._lock:
                    entry["status"] = "running"
                    job["current_check"] = cid
                remaining = max(0.05, deadline - time.monotonic())
                timeout = min(options["timeouts"][cid], remaining)
                result, duration_ms = self._run_check_isolated(
                    job, ctx, methods[cid], timeout)
                self._finish_check(job, entry, result, duration_ms)
                with self._lock:
                    job["invoked_methods"] = list(ctx.invoked)
                    job["selftest_write"] = dict(ctx.selftest_write)
            self._finalize(job, ctx, deadline)
        except Exception as exc:  # mai un job appeso senza esito
            with self._lock:
                job["error"] = f"{type(exc).__name__}: {_clip(exc, 300)}"
                for entry in job["checks"]:
                    if entry["status"] in ("pending", "running"):
                        entry.update(status=FAIL, duration_ms=0,
                                     summary="Audit interrotto da "
                                             "errore interno runner",
                                     details={"error": job["error"]})
                job["status"] = "fail"
                job["verdict"] = "FAIL"
                job["terminal_state"] = "runner_error"
                job["finished_at"] = _now_iso()
                job["_finished_mono"] = time.monotonic()
                job["current_check"] = None
                job["invoked_methods"] = list(ctx.invoked)
                job["selftest_write"] = dict(ctx.selftest_write)

    def _before_snapshot(self, ctx: _Context) -> dict[str, Any]:
        before: dict[str, Any] = {}
        try:
            if ctx.has("physical_input_state"):
                state = ctx.call("physical_input_state")
                if isinstance(state, dict):
                    before["physical_armed"] = bool(
                        state.get("physical_armed"))
        except Exception as exc:
            before["physical_state_error"] = _clip(exc, 160)
        config = getattr(self.agent, "config", None)
        before["monitor"] = str(getattr(config, "monitor", "") or "")
        before["pressed_buttons"] = sorted(
            str(v) for v in (getattr(self.agent, "pressed_buttons", [])
                             or []))
        before["pressed_keys"] = sorted(
            str(v) for v in (getattr(self.agent, "pressed_keys", [])
                             or []))
        before["last_input_at"] = _num(
            getattr(self.agent, "last_input_at", None))
        return before

    def _run_check_isolated(self, job: dict[str, Any], ctx: _Context,
                            method_name: str, timeout: float
                            ) -> tuple[dict[str, Any], int]:
        """Check in thread dedicato: timeout/cancel abbandonano e
        dichiarano, non fingono di uccidere il thread."""
        outcome: dict[str, Any] = {}

        def target() -> None:
            try:
                outcome["result"] = getattr(self, method_name)(ctx)
            except _CheckSkip as exc:
                outcome["result"] = _result(SKIP, str(exc),
                                            {"reason": "unavailable"})
            except Exception as exc:
                outcome["result"] = _result(
                    FAIL, f"Eccezione nel check: {type(exc).__name__}: "
                          f"{_clip(exc, 220)}",
                    {"error_type": type(exc).__name__,
                     "error": _clip(exc, 400),
                     "status_code": _int(getattr(exc, "status", None))})

        started = time.monotonic()
        thread = threading.Thread(target=target, daemon=True,
                                  name=f"muse-audit-check-{method_name}")
        thread.start()
        cancel_event: threading.Event = job["_cancel_event"]
        while thread.is_alive():
            elapsed = time.monotonic() - started
            if cancel_event.is_set():
                return (_result(
                    SKIP, "Check abbandonato per annullamento audit "
                          "(thread dichiarato, nessuna attesa)",
                    {"reason": "cancelled",
                     "abandoned_thread_alive": thread.is_alive(),
                     "note": "la chiamata agent in corso e' di sola "
                             "lettura/dry-run e puo' terminare in "
                             "background"}),
                    int(elapsed * 1000))
            if elapsed >= timeout:
                return (_result(
                    FAIL, f"Timeout check dopo {timeout:.1f} s: "
                          "superficie impantanata o troppo lenta",
                    {"reason": "check_timeout",
                     "timeout_seconds": timeout,
                     "abandoned_thread_alive": thread.is_alive(),
                     "note": "thread Python non uccidibile: la "
                             "chiamata read-only puo' finire in "
                             "background; i check dipendenti la "
                             "vedono come non disponibile"}),
                    int(elapsed * 1000))
            thread.join(timeout=0.02)
        duration_ms = int((time.monotonic() - started) * 1000)
        result = outcome.get("result")
        if not isinstance(result, dict) \
                or result.get("status") not in _TERMINAL_CHECK:
            result = _result(FAIL, "Check senza esito valido",
                             {"raw_status": _clip(
                                 (result or {}).get("status"), 40)})
        return result, duration_ms

    def _finish_check(self, job: dict[str, Any], entry: dict[str, Any],
                      result: dict[str, Any], duration_ms: int) -> None:
        with self._lock:
            entry["status"] = result["status"]
            entry["summary"] = result["summary"]
            entry["details"] = result["details"]
            entry["duration_ms"] = int(duration_ms)

    def _finalize(self, job: dict[str, Any], ctx: _Context,
                  deadline: float) -> None:
        with self._lock:
            job["invoked_methods"] = list(ctx.invoked)
            job["selftest_write"] = dict(ctx.selftest_write)
            job["current_check"] = None
            job["finished_at"] = _now_iso()
            job["_finished_mono"] = time.monotonic()
            counts = _counts_from_checks(job["checks"])
            try:
                status = ctx.status()
                job["environment"] = {
                    key: _sanitize(status.get(key)) for key in (
                        "app", "app_version", "contract_version",
                        "build_hash", "system", "platform", "monitor",
                        "selected_monitor", "base_root", "app_root")
                    if status.get(key) is not None}
            except _CheckSkip:
                job["environment"] = {"system": platform.system()}
            if job["_cancel_event"].is_set():
                job["status"] = "cancelled"
                job["verdict"] = "CANCELLED"
                job["terminal_state"] = "cancelled"
            elif time.monotonic() >= deadline and counts[SKIP] and \
                    any((c["details"] or {}).get("reason")
                        == "total_timeout" for c in job["checks"]):
                job["status"] = "fail"
                job["verdict"] = "FAIL"
                job["terminal_state"] = "timed_out"
            elif counts[FAIL] or counts[PASS] == 0:
                job["status"] = "fail"
                job["verdict"] = "FAIL"
                job["terminal_state"] = "completed"
            else:
                job["status"] = "pass"
                job["verdict"] = "PASS"
                job["terminal_state"] = "completed"

    # -- check: sicurezza / stato ---------------------------------------
    def _check_safety_no_input(self, ctx: _Context) -> dict[str, Any]:
        details: dict[str, Any] = {"before": ctx.before}
        problems, warnings = [], []
        if ctx.has("physical_input_state"):
            state = ctx.call("physical_input_state")
            if isinstance(state, dict):
                details["physical"] = {key: state.get(key) for key in (
                    "physical_armed", "input_enabled", "physical_default",
                    "mouse_restore", "physical_expires_in_seconds",
                    "physical_no_expiry", "physical_startup_enabled",
                    "physical_disarmable_by_user", "physical_consent_status")}
                # v73: armed at START.bat startup/no expiry is expected.
                startup_armed = bool(state.get("physical_startup_enabled")
                    and state.get("physical_default")
                    == "physical-armed-at-startup")
                details["physical"]["expected_startup_armed"] = startup_armed
                if state.get("physical_armed") and not startup_armed:
                    warnings.append("physical input ARMED by user during "
                                    "audit (audit does not use it)")
                if state.get("physical_default") not in (
                        None, "semantic-api", "physical-armed-at-startup"):
                    problems.append("physical_default unexpected: "
                                    + str(state.get("physical_default")))
                if startup_armed and not (state.get("physical_no_expiry")
                        and state.get("physical_disarmable_by_user")):
                    problems.append("startup-armed input must have no "
                                    "expiry and be user-disarmable")
        else:
            warnings.append("physical_input_state assente")
        pressed = (ctx.before.get("pressed_buttons") or []) + \
            (ctx.before.get("pressed_keys") or [])
        if pressed:
            problems.append(f"input tenuto premuto all'avvio: {pressed}")
        config = getattr(ctx.agent, "config", None)
        details["config_flags"] = {
            name: bool(getattr(config, name, False)) for name in (
                "enable_input", "enable_write", "enable_scripts",
                "enable_clipboard")}
        if problems:
            return _result(FAIL, "; ".join(problems), details)
        if warnings:
            return _result(WARN, "; ".join(warnings), details)
        return _result(PASS, "Nothing held down; physical state as "
                             "expected (START.bat: armed, no expiry, "
                             "user-disarmable); audit uses none", details)

    def _check_direct_primary_no_hud(self, ctx: _Context) -> dict[str, Any]:
        """Direct/command primary, one-dot menu HUD; audit is read-only."""
        details: dict[str, Any] = {}
        problems = []
        if ctx.has("direct_state"):
            state = ctx.call("direct_state") or {}
            details["direct"] = {key: state.get(key) for key in (
                "primary_mode", "hud_default", "hud_primary",
                "physical_recovery_only", "ui_single_control_dot_top_right",
                "ui_control_menu_compact", "ui_panel_max_width_px",
                "ui_json_collapsed",
                "ui_fixed_labels_at_rest", "error_popup_min_ms",
                "hud_above_semantic_overlay", "direct_mouse_used",
                "direct_keyboard_used", "start_strategies",
                "start_effect_verified", "start_wait_ms",
                "direct_diagnostics", "direct_toast", "last_direct",
                "dropdown_pattern_order", "dropdown_effect_verified")}
            if state.get("primary_mode") != "direct-invisible":
                problems.append("primary_mode non direct-invisible")
            if state.get("hud_default") != "closed-recovery-only":
                problems.append("HUD non chiuso/recupero di default")
            if state.get("hud_primary"):
                problems.append("HUD dichiarato primario")
            for bad, msg in (
                    (state.get("physical_recovery_only"),
                     "physical input still recovery-only"),
                    (not state.get("ui_single_control_dot_top_right"),
                     "single top-right control dot absent"),
                    (not state.get("ui_control_menu_compact"),
                     "compact control menu absent"),
                    (int(state.get("ui_panel_max_width_px") or 9999) > 420,
                     "control panels wider than 420px"),
                    (not state.get("ui_json_collapsed"),
                     "JSON panels not collapsed by default"),
                    (state.get("ui_fixed_labels_at_rest"),
                     "fixed labels at rest still declared"),
                    (int(state.get("error_popup_min_ms") or 0) < 10000,
                     "error popup shorter than 10 seconds"),
                    (not state.get("hud_above_semantic_overlay"),
                     "HUD/audit controls may be covered by overlay")):
                if bad: problems.append(msg)
            if state.get("direct_mouse_used"):
                problems.append("percorso diretto dichiara mouse usato")
            if state.get("start_strategies") != [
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
                    "keyboard-sendinput-ctrl-esc"]:
                problems.append("strategie Start dirette incomplete")
            if state.get("dropdown_pattern_order") != [
                    "expand", "toggle", "legacy", "invoke", "select"]:
                problems.append("ordine pattern dropdown non v63")
            if not state.get("dropdown_effect_verified"):
                problems.append("effetto dropdown diretto non verificato")
            if not state.get("start_effect_verified"):
                problems.append("effetto Start diretto non verificato")
            if not state.get("direct_diagnostics"):
                problems.append("diagnostica clic diretto assente")
            if state.get("start_wait_ms") != 800:
                problems.append("attesa verifica Start non bounded (800 ms)")
            if state.get("direct_deadline_ms") != 18000:
                problems.append("deadline direct server non 18000 ms")
            if state.get("direct_client_timeout_ms") != 25000:
                problems.append("timeout client direct non 25000 ms")
            if not state.get("direct_progress"):
                problems.append("progresso direct assente")
            if not state.get("targeted_search_cache"):
                problems.append("cache targeted search assente")
            if state.get("audit_scan_budget_ms") != 4500:
                problems.append("budget scan audit non 4500 ms")
            if not state.get("direct_toast"):
                problems.append("toast/log ultimo direct assente")
            if not state.get("start_targeted_search"):
                problems.append("ricerca targeted StartButton tray assente")
            if not state.get("dropdown_targeted_search"):
                problems.append("ricerca targeted dropdown finestra assente")
            if state.get("targeted_near_margin_px") != 32:
                problems.append("margine targeted nearest non 32 px")
            for key, bad, msg in (
                    ("touch_pointer_fallback", True, "touch fallback normale"),
                    ("touch_normal_path", True, "touch percorso normale"),
                    ("touch_shell_forbidden", False, "touch shell non vietato"),
                    ("pen_normal_path", True, "pen percorso normale"),
                    ("cursor_restore_on_promotion", False, "ripristino cursore assente")):
                if bool(state.get(key)) == bad: problems.append(msg)  # v62
            if not state.get("touch_cursor_verified"):
                problems.append("verifica cursore touch assente")
            if state.get("sc_tasklist_target") != "Progman":
                problems.append("SC_TASKLIST non mirato a Progman")
            if state.get("start_sc_lparams") != ["WSMM", "WSMK", "0"]:
                problems.append("lParam SC_TASKLIST WSMM/WSMK/0 assenti")
            if not state.get("start_keyboard_only_sendinput"):
                problems.append("Win key keyboard-only assente")
            if state.get("start_detector") != "foreground+cloaked+uia-toggle-state":
                problems.append("detector Start v63 assente")
            for key, msg in (
                    ("command_bar_outside_hud", "barra comandi fuori HUD assente"),
                    ("command_structured_json_dom", "risultato JSON DOM assente"),
                    ("command_suggest_templates", "suggest/template assenti"),
                    ("command_dry_run", "dry-run comandi assente"),
                    ("command_idempotency", "idempotenza comandi assente"),
                    ("command_undo_write", "undo scritture assente"),
                    ("command_honest_verification", "verifica onesta assente"),
                    ("command_launch_catalog_entry_verified", "launch da entry catalogo verificata assente"),
                    ("command_launch_candidates_on_error", "candidati launch su errore assenti"),
                    ("command_launch_verify_existing_window", "launch existing-window match absent"),
                    ("command_launch_verify_process_title_match", "launch process/title match absent"),
                    ("command_launch_slow_or_tray_declared", "launch slow/tray declaration absent"),
                    ("macro_launch_recheck", "macro launch recheck absent"),
                    ("physical_consent_request", "richiesta consenso fisico assente"),
                    ("physical_consent_user_approval", "approvazione utente consenso assente"),
                    ("physical_consent_dom_json", "consenso fisico JSON DOM assente"),
                    ("physical_consent_target_lock", "target lock consenso assente"),
                    ("physical_consent_no_expiry", "consenso senza scadenza assente"),
                    ("physical_startup_armed", "fisico armato avvio assente"),
                    ("physical_disarmable_by_user", "disarmo utente assente"),
                    ("physical_consent_cursor_restore", "ripristino cursore consenso assente"),
                    ("physical_right_click_atomic", "destro fisico atomico assente"),
                    ("physical_double_click_atomic", "doppio fisico atomico assente")):
                if not state.get(key):
                    problems.append(msg)
            if int(state.get(
                    "command_launch_verify_default_timeout_ms")
                    or 0) < 15000:
                problems.append(
                    "launch verify default wait under 15s (slow apps)")
        else:
            problems.append("direct_state assente")
        status = ctx.status()
        actions = set(status.get("supported_actions") or [])
        missing = {"direct_click", "direct_drag", "direct_scroll",
                   "direct_type", "direct_key", "command", "macro",
                   "command_catalog", "request_physical_input",
                   "decide_physical_input"} - actions
        details["direct_actions_missing"] = sorted(missing)
        if missing:
            problems.append("azioni dirette assenti: "
                            + ", ".join(sorted(missing)))
        if status.get("primary_mode") not in (None, "direct-invisible"):
            problems.append("status primary_mode incoerente")
        if problems:
            return _result(FAIL, "; ".join(problems), details)
        return _result(
            PASS,
            "Primario diretto invisibile (hit-test UIA/Win32 + "
            "pattern/PostMessage, touch/pen vietati, Start targeted tray "
            "+ strategie invisibili e verifica toggle), "
            "HUD closed behind one top-right dot and compact menu, "
            "compact panels with collapsed JSON, no fixed labels, "
            "error popup >=10s, physical input armed at startup "
            "and disarmable from the menu, user mouse never used "
            "by the command/direct path", details)
    def _check_agent_status(self, ctx: _Context) -> dict[str, Any]:
        status = ctx.status()
        details = {key: status.get(key) for key in (
            "app", "app_version", "contract_version", "build_hash",
            "disk_mismatch", "restart_required", "system", "monitor",
            "selected_monitor", "base_root", "input_enabled",
            "write_enabled", "scripts_enabled", "clipboard_enabled")}
        details["roots"] = [_clip(r, 300)
                            for r in (status.get("roots") or [])][:10]
        details["supported_actions"] = len(
            status.get("supported_actions") or [])
        problems = []
        for key in ("app_version", "build_hash", "system"):
            if not status.get(key):
                problems.append(f"status senza {key}")
        if status.get("disk_mismatch") or \
                status.get("restart_required"):
            problems.append("build su disco diversa da quella in "
                            "esecuzione: riavvio agent necessario")
        if not details["roots"]:
            problems.append("nessuna root workspace dichiarata")
        if problems:
            return _result(FAIL, "; ".join(problems), details)
        return _result(PASS, f"Agent {details['app_version']} "
                             f"contratto {details['contract_version']}, "
                             "build allineata", details)

    # -- check: UIA -------------------------------------------------------
    def _check_uia_scan(self, ctx: _Context) -> dict[str, Any]:
        tree = ctx.tree()
        elements = ctx.elements()
        details = {key: tree.get(key) for key in (
            "supported", "complete", "scan_complete", "stale",
            "truncated", "empty_scan", "incomplete_reason", "error",
            "error_kind", "source", "scan_schema")}
        details["elements"] = len(elements)
        details["scan_budget_ms"] = tree.get("scan_budget_ms") or 4500
        details["windows"] = len(tree.get("windows") or [])
        details["by_source"] = (tree.get("diagnostics") or {}).get(
            "by_source")
        if tree.get("supported") is False:
            if not ctx.is_windows():
                return _result(SKIP, "UIA non supportata fuori da "
                                     "Windows (dichiarato)", details)
            return _result(FAIL, "UIA non supportata su Windows: "
                                 + _clip(tree.get("error")
                                         or tree.get("diagnosis"), 200),
                           details)
        problems = []
        if not elements:
            problems.append("scan UIA vuoto (0 elementi)")
        if tree.get("error"):
            problems.append("errore scan: "
                            + _clip(tree.get("error"), 200))
        if tree.get("stale"):
            problems.append("scan stale dichiarato")
        if tree.get("complete") is False or \
                tree.get("scan_complete") is False:
            # Slice di budget pianificate (shell/foreground) con
            # scan ricco e tutte le superfici critiche presenti:
            # parziale dichiarato = WARN, non FAIL (report reale
            # 2026-12-13: 122 elementi, foreground 75, shell 27,
            # desktop-list 15, window 4, focused 1, Start presente).
            # Scan magro, motivi duri (menu/toplevel/cap) o motivo
            # ignoto restano FAIL: mai completezza finta.
            raw_reasons = tree.get("hard_truncation_reasons") or \
                (tree.get("diagnostics") or {}).get(
                    "hard_truncation_reasons") or []
            reasons = [str(r).strip() for r in raw_reasons
                       if str(r).strip()]
            if not reasons:
                reasons = [part.strip() for part in re.split(
                    r"[,;]", str(tree.get("incomplete_reason") or ""))
                    if part.strip()]
            budget_only = bool(reasons) and all(
                reason in ("budget:shell", "budget:foreground",
                           "budget:next-foreground",
                           "budget:desktop-list",
                           "budget:shell-secondary")
                for reason in reasons)
            by_source = details["by_source"]
            if not isinstance(by_source, dict) or not by_source:
                by_source = {}
                for item in elements:
                    source = str(item.get("source") or "?")
                    by_source[source] = by_source.get(source, 0) + 1
                details["by_source"] = by_source
            def source_count(*names: str) -> int:
                return sum(_int(by_source.get(name)) or 0
                           for name in names)
            rich = (
                len(elements) >= 50
                and source_count("shell") >= 10
                and source_count("foreground", "next-foreground") >= 20
                and source_count("desktop-list") >= 1
                and details["windows"] >= 1
                and any(self._is_start(ctx, item)
                        for item in elements))
            details["budget_reasons"] = reasons
            details["partial_usable"] = bool(
                budget_only and rich and not problems)
            if details["partial_usable"]:
                return _result(
                    WARN,
                    "Scan UIA parziale da budget ma ricco e "
                    f"utilizzabile: {len(elements)} elementi "
                    f"(foreground {source_count('foreground')}, "
                    f"shell {source_count('shell')}, desktop-list "
                    f"{source_count('desktop-list')}, window "
                    f"{source_count('window')}, focused "
                    f"{source_count('focused')}); motivi dichiarati: "
                    + ", ".join(reasons), details)
            problems.append("scan incompleto: " + _clip(
                tree.get("incomplete_reason") or "motivo non dichiarato",
                200))
        if problems:
            return _result(FAIL, "; ".join(problems), details)
        return _result(PASS, f"Scan UIA completo e fresco: "
                             f"{len(elements)} elementi, "
                             f"{details['windows']} finestre", details)

    def _check_uia_counts(self, ctx: _Context) -> dict[str, Any]:
        tree = ctx.tree()
        elements = ctx.elements()
        fields = ("raw_count", "emitted_raw_count", "shown",
                  "element_count", "presented_count", "omitted",
                  "omitted_total", "total", "known_total",
                  "duplicates_removed", "self_excluded",
                  "desktop_list_shown", "desktop_list_omitted",
                  "desktop_list_total")
        counts = {key: _int(tree.get(key)) for key in fields}
        details: dict[str, Any] = {"counts": counts,
                                   "elements_len": len(elements)}
        diagnostics = tree.get("diagnostics") or {}
        details["diagnostics"] = {key: diagnostics.get(key) for key in (
            "presented", "renderable", "duplicates_removed",
            "self_excluded", "desktop_list_shown",
            "desktop_list_omitted", "desktop_list_total",
            "omitted_total", "known_total", "raw_count",
            "emitted_raw_count")}
        missing = [key for key, value in counts.items() if value is None]
        if missing:
            return _result(FAIL, "Conti UIA mancanti/non numerici: "
                                 + ", ".join(missing), details)
        shown = counts["shown"]
        problems = []
        def expect(label: str, left: int, right: int) -> None:
            if left != right:
                problems.append(f"{label}: {left} != {right}")
        expect("shown vs len(elements)", shown, len(elements))
        expect("element_count vs shown", counts["element_count"], shown)
        expect("presented_count vs shown",
               counts["presented_count"], shown)
        expect("raw vs shown+omitted", counts["raw_count"],
               shown + counts["omitted"])
        expect("total vs raw", counts["total"], counts["raw_count"])
        expect("known_total vs raw", counts["known_total"],
               counts["raw_count"])
        expect("omitted_total vs omitted", counts["omitted_total"],
               counts["omitted"])
        expect("omitted vs dup+self+desktop_omessi", counts["omitted"],
               counts["duplicates_removed"] + counts["self_excluded"]
               + counts["desktop_list_omitted"])
        expect("emitted_raw vs shown+dup+self",
               counts["emitted_raw_count"],
               shown + counts["duplicates_removed"]
               + counts["self_excluded"])
        expect("desktop_list_total vs shown+omitted",
               counts["desktop_list_total"],
               counts["desktop_list_shown"]
               + counts["desktop_list_omitted"])
        # Icone Desktop, non il contenitore SysListView32/List:
        # 14 file + contenitore = 15 desktop-list grezzi, ma il
        # conto Desktop UIA deve parlare di icone (14/14).
        desktop_shown_real = sum(
            1 for e in elements if e.get("source") == "desktop-list"
            and str(e.get("class_name") or "") != "SysListView32"
            and str(e.get("role") or "") != "List")
        expect("desktop_list_shown vs icone desktop-list",
               counts["desktop_list_shown"], desktop_shown_real)
        by_source = diagnostics.get("by_source") or {}
        if isinstance(by_source, dict) and by_source:
            expect("somma by_source vs shown",
                   sum(_int(v) or 0 for v in by_source.values()), shown)
        if problems:
            details["invariant_failures"] = problems
            return _result(FAIL, "Invarianti conti UIA violate: "
                                 + "; ".join(problems), details)
        return _result(PASS, f"Conti coerenti: raw {counts['raw_count']}"
                             f" = mostrati {shown} + omessi "
                             f"{counts['omitted']} (dup "
                             f"{counts['duplicates_removed']}, self "
                             f"{counts['self_excluded']}, desktop "
                             f"{counts['desktop_list_omitted']})",
                       details)

    def _check_self_scan_exclusion(self, ctx: _Context
                                   ) -> dict[str, Any]:
        tree = ctx.tree()
        elements = ctx.elements()
        leaked = [e for e in elements
                  if e.get("is_control_window")
                  or e.get("is_control_browser")
                  or "muse//control" in str(
                      e.get("name") or "").lower()
                  or "muse//control" in str(
                      e.get("display_name") or "").lower()]
        details: dict[str, Any] = {
            "self_excluded_declared": _int(tree.get("self_excluded")),
            "leaked_elements": [_element_brief(e) for e in leaked[:10]],
        }
        problems = []
        if leaked:
            problems.append(f"{len(leaked)} elementi del pannello "
                            "MUSE//CONTROL nello scan")
        if details["self_excluded_declared"] is None:
            problems.append("self_excluded non dichiarato")
        # Sonda pura sul filtro agent: elemento pannello fuori,
        # pulsante Start dentro (mai self).
        if ctx.has("_filter_self_elements"):
            probe = [
                {"name": "MUSE//CONTROL", "role": "Button",
                 "automation_id": "wsAuditProbe", "source": "foreground",
                 "native_handle": 424242, "is_control_window": True},
                {"name": "Start", "role": "Button",
                 "automation_id": "StartButton", "source": "shell",
                 "native_handle": 424243},
                {"name": "Documento", "role": "Edit",
                 "automation_id": "doc", "source": "foreground",
                 "native_handle": 424244},
            ]
            try:
                kept, excluded = ctx.call(
                    "_filter_self_elements", probe, [])
                kept_ids = [str(e.get("automation_id"))
                            for e in kept if isinstance(e, dict)]
                details["filter_probe"] = {
                    "kept_automation_ids": kept_ids,
                    "excluded": _int(excluded)}
                if "wsAuditProbe" in kept_ids:
                    problems.append("filtro self: elemento pannello "
                                    "non escluso")
                if "StartButton" not in kept_ids:
                    problems.append("filtro self: Start escluso per "
                                    "errore")
                if "doc" not in kept_ids:
                    problems.append("filtro self: Edit esterno escluso "
                                    "per errore")
            except Exception as exc:
                problems.append(f"sonda filtro self fallita: {exc}")
        else:
            details["filter_probe"] = "metodo _filter_self_elements assente"
        if problems:
            return _result(FAIL, "; ".join(problems), details)
        return _result(PASS, "Nessun elemento pannello nello scan; "
                             f"self esclusi dichiarati "
                             f"{details['self_excluded_declared']}",
                       details)

    def _check_desktop_counts(self, ctx: _Context) -> dict[str, Any]:
        files = ctx.desktop()
        tree = ctx.tree()
        details: dict[str, Any] = {
            "desktop_files_len": len(files),
            "tree_counts": {key: _int(tree.get(key)) for key in (
                "desktop_files_total", "desktop_files_shown",
                "desktop_files_omitted", "desktop_total",
                "desktop_shown", "desktop_omitted",
                "desktop_list_shown", "desktop_list_omitted",
                "desktop_list_total")},
            # Icone UIA per monitor proprietario (contenitore
            # SysListView32 escluso): i conti per monitor devono
            # poter dire dove sta davvero il Desktop.
            "desktop_list_by_owner_monitor": {},
        }
        for item in ctx.elements():
            if item.get("source") != "desktop-list" \
                    or str(item.get("class_name") or "") == \
                    "SysListView32" \
                    or str(item.get("role") or "") == "List":
                continue
            owner = str(item.get("owner_monitor")
                        if item.get("owner_monitor") is not None
                        else "ignoto")
            by_owner = details["desktop_list_by_owner_monitor"]
            by_owner[owner] = by_owner.get(owner, 0) + 1
        problems = []
        for key in ("desktop_files_total", "desktop_files_shown",
                    "desktop_total", "desktop_shown"):
            value = _int(tree.get(key))
            if value is not None and value != len(files):
                problems.append(f"{key}={value} != file Desktop "
                                f"{len(files)}")
        for key in ("desktop_files_omitted", "desktop_omitted"):
            value = _int(tree.get(key))
            if value not in (None, 0):
                problems.append(f"{key}={value}: file Desktop omessi "
                                "non attesi")
        paths = [str(f.get("path") or f.get("path_absolute") or "")
                 for f in files]
        if any(not p for p in paths):
            problems.append("file Desktop senza path")
        normalized = [os.path.normcase(p) for p in paths if p]
        if len(normalized) != len(set(normalized)):
            problems.append("path Desktop duplicati (stesso file due "
                            "volte)")
        duplicates = [f for f in files if f.get("duplicate_name")]
        details["duplicate_names"] = [{
            "name": _clip(f.get("name"), 120),
            "label": _clip(f.get("label") or f.get("display_name"), 200),
            "name_count": _int(f.get("name_count")),
            "path": _clip(f.get("path"), 300)} for f in duplicates[:20]]
        for item in duplicates:
            label = str(item.get("label")
                        or item.get("display_name") or "")
            if not label or label == str(item.get("name") or ""):
                problems.append("omonimo Desktop senza label "
                                "disambiguata: "
                                + _clip(item.get("name"), 80))
                break
        details["sample"] = [_clip(f.get("name"), 120)
                             for f in files[:15]]
        if problems:
            return _result(FAIL, "; ".join(problems), details)
        return _result(PASS, f"Desktop coerente: {len(files)} voci, "
                             f"{len(duplicates)} omonimi etichettati",
                       details)

    # -- check: finestre / Porta qui / Start / Edit ----------------------
    def _check_windows_porta_qui(self, ctx: _Context) -> dict[str, Any]:
        windows = ctx.windows()
        details: dict[str, Any] = {"windows_total": len(windows)}
        problems, warnings = [], []
        candidates, blocked = [], []
        shell_excluded: list[dict[str, Any]] = []
        duplicates_removed = 0
        seen_identities: dict[tuple, dict[str, Any]] = {}
        for win in windows:
            title = str(win.get("title") or win.get("name") or "")
            is_control = "muse//control" in title.lower() or bool(
                win.get("is_control_window")
                or win.get("is_control_browser"))
            movable = win.get("movable")
            external = win.get("external", True)
            if is_control and (movable is True or external is True):
                problems.append(
                    "finestra di controllo marcata spostabile/esterna: "
                    + _clip(title, 80))
            # Identita' unica Porta qui: handle, window_key oppure
            # titolo+processo+classe+geometria (stessa finestra da
            # due fonti/handle ricreato, es. Netflix 1/2-2/2): una
            # sola riga/candidato, duplicati contati.
            handle = _int(win.get("native_handle")) or 0
            process = str(win.get("process_name") or "").lower()
            class_name = str(win.get("class_name") or "")
            width, height = _int(win.get("width")), _int(
                win.get("height"))
            identities: list[tuple] = []
            if handle:
                identities.append(("handle", handle))
            if win.get("window_key"):
                identities.append(
                    ("window_key", str(win.get("window_key"))))
            if title.strip() and width and height:
                identities.append((
                    "geo", title.strip().lower(), process,
                    class_name.lower(), _int(win.get("x")),
                    _int(win.get("y")), width, height))
                identities.append((
                    "title_geo", title.strip().lower(),
                    _int(win.get("x")), _int(win.get("y")),
                    width, height))
            duplicate_of = next(
                (seen_identities[key] for key in identities
                 if key in seen_identities), None)
            if duplicate_of is not None:
                other_title = str(duplicate_of.get("title")
                                  or duplicate_of.get("name") or "")
                other_process = str(
                    duplicate_of.get("process_name") or "").lower()
                if handle and handle == (
                        _int(duplicate_of.get("native_handle")) or 0) \
                        and title.strip().lower() != \
                        other_title.strip().lower() \
                        and process and other_process \
                        and process != other_process:
                    problems.append(
                        "handle finestra riusato da identita' diverse: "
                        + _clip(title, 80))
                duplicates_removed += 1
                continue
            for key in identities:
                seen_identities[key] = win
            # Program Manager/Desktop e superfici shell/popup:
            # escluse da Porta qui con motivo chiaro, mai righe
            # disabilitate senza spiegazione.
            is_shell = bool(win.get("is_shell") or win.get("is_popup")) \
                or class_name in (
                    "Progman", "WorkerW", "Shell_TrayWnd",
                    "Shell_SecondaryTrayWnd",
                    "NotifyIconOverflowWindow") \
                or title.strip().lower() in (
                    "program manager", "shell_traywnd")
            if is_shell and not is_control:
                if movable is True:
                    problems.append(
                        "superficie shell marcata spostabile: "
                        + _clip(title, 80))
                shell_excluded.append({
                    "title": _clip(title, 120),
                    "class_name": _clip(class_name, 80),
                    "reason": _clip(
                        win.get("movable_reason")
                        or "superficie shell/Desktop: non e' una "
                           "finestra spostabile", 200)})
                blocked.append(win)
                continue
            if external and movable is not False and handle:
                candidates.append(win)
            else:
                blocked.append(win)
        details["movable_candidates"] = len(candidates)
        details["blocked_or_shell"] = len(blocked)
        details["duplicates_removed"] = duplicates_removed
        details["shell_excluded"] = shell_excluded[:10]
        details["candidate_titles"] = [
            _clip(w.get("title") or w.get("name"), 120)
            for w in candidates[:10]]
        # Resolve dry-run: piano Porta qui per il primo candidato sul
        # monitor selezionato, senza move_window_to_monitor.
        plan = None
        if candidates:
            win = candidates[0]
            monitor = ctx.selected_monitor()
            bounds = None
            if ctx.has("monitor_bounds"):
                raw = ctx.call("monitor_bounds", monitor)
                if isinstance(raw, dict):
                    bounds = {key: _int(raw.get(key)) for key in (
                        "left", "top", "width", "height")}
            if bounds and bounds["width"] and bounds["height"]:
                width = max(320, min(_int(win.get("width")) or 800,
                                     bounds["width"] - 40))
                height = max(240, min(_int(win.get("height")) or 600,
                                      bounds["height"] - 40))
                x = bounds["left"] + max(
                    0, (bounds["width"] - width) // 2)
                y = bounds["top"] + max(
                    0, (bounds["height"] - height) // 2)
                center_inside = (
                    bounds["left"] <= x + width // 2
                    < bounds["left"] + bounds["width"]
                    and bounds["top"] <= y + height // 2
                    < bounds["top"] + bounds["height"])
                plan = {
                    "dry_run": True, "executed": False,
                    "title": _clip(win.get("title"), 140),
                    "process_name": _clip(win.get("process_name"), 80),
                    "native_handle": _int(win.get("native_handle")),
                    "window_key": _clip(win.get("window_key"), 60),
                    "target_monitor": monitor,
                    "monitor_bounds": bounds,
                    "planned": {"x": x, "y": y, "width": width,
                                "height": height},
                    "center_inside_target": center_inside,
                }
                if not center_inside:
                    problems.append("piano Porta qui con centro fuori "
                                    "dal monitor target")
            else:
                problems.append("monitor_bounds non disponibile per "
                                "il resolve Porta qui")
        elif windows:
            warnings.append("nessuna finestra spostabile ora (solo "
                            "shell/controllo): Porta qui non "
                            "risolvibile in questo stato")
        else:
            warnings.append("nessuna finestra visibile in lista")
        details["porta_qui_plan"] = plan
        if problems:
            return _result(FAIL, "; ".join(problems), details)
        if warnings:
            return _result(WARN, "; ".join(warnings), details)
        return _result(PASS, f"Porta qui risolvibile: {len(candidates)}"
                             " finestre spostabili, piano dry-run "
                             "centrato sul monitor target", details)

    def _is_start(self, ctx: _Context, item: dict[str, Any]) -> bool:
        if ctx.has("_is_start_candidate"):
            try:
                return bool(ctx.call(
                    "_is_start_candidate", str(item.get("name") or ""),
                    str(item.get("automation_id") or ""),
                    str(item.get("source") or "")))
            except TypeError:
                return bool(ctx.call(
                    "_is_start_candidate", str(item.get("name") or ""),
                    str(item.get("automation_id") or "")))
        aid = "".join(ch for ch in str(
            item.get("automation_id") or "").lower() if ch.isalnum())
        if aid in ("start", "startbutton", "startmenu",
                   "startmenubutton"):
            return True
        return (aid.endswith("startbutton") and "restart" not in aid) \
            or (str(item.get("name") or "").strip().lower()
                in ("start", "avvio")
                and str(item.get("source") or "")
                in ("", "shell", "taskbar"))

    def _check_start_resolve(self, ctx: _Context) -> dict[str, Any]:
        elements = ctx.elements()
        starts = [e for e in elements if self._is_start(ctx, e)]
        restarts = [e for e in elements
                    if "restart" in str(
                        e.get("automation_id") or "").lower()]
        details: dict[str, Any] = {
            "start_candidates": [_element_brief(e) for e in starts[:10]],
            "restart_not_counted": len(restarts),
            "executed": False,
            "note": "solo resolve: Start non premuto/aperti menu",
        }
        problems = []
        if ctx.has("_is_start_candidate"):
            probe = bool(ctx.call("_is_start_candidate", "Riavvia",
                                  "RestartButton", "shell"))
            details["restart_probe_is_start"] = probe
            if probe:
                problems.append("RestartButton scambiato per Start")
        if not starts:
            if not ctx.is_windows():
                return _result(SKIP, "Start non applicabile fuori da "
                                     "Windows", details)
            problems.append("pulsante Start non trovato nello scan "
                            "UIA (taskbar non esposta o scan cieco)")
        # Un Start per taskbar/monitor: con 2 monitor i candidati
        # hanno bounds diversi e NON sono ambigui. Si risolve quello
        # sul monitor selezionato (centro bounds dentro i bounds
        # del monitor, o owner_monitor dichiarato); ambiguo solo
        # se restano bounds diversi sullo stesso monitor.
        selected = ctx.selected_monitor()
        bounds = None
        if ctx.has("monitor_bounds"):
            try:
                raw = ctx.call("monitor_bounds", selected)
            except Exception:
                raw = None
            if isinstance(raw, dict):
                bounds = {key: _int(raw.get(key)) for key in (
                    "left", "top", "width", "height")}
                if not (bounds["width"] and bounds["height"]):
                    bounds = None
        details["selected_monitor"] = selected
        details["monitor_bounds"] = bounds

        def on_selected(item: dict[str, Any]) -> bool:
            owner = item.get("owner_monitor")
            if owner is not None and str(owner) == str(selected):
                return True
            if bounds is None:
                return False
            x, y = _int(item.get("x")), _int(item.get("y"))
            width, height = _int(item.get("width")), _int(
                item.get("height"))
            if None in (x, y, width, height) or not width \
                    or not height:
                return False
            cx, cy = x + width // 2, y + height // 2
            return (bounds["left"] <= cx
                    < bounds["left"] + bounds["width"]
                    and bounds["top"] <= cy
                    < bounds["top"] + bounds["height"])
        if str(selected).lower() in {"all","mosaic","mosaico","tutti","both","virtual","virtual-desktop","desktop"}:
            try: monitors=ctx.monitors()
            except Exception: monitors=[]
            by_monitor: dict[str,list[dict[str,Any]]] = {}
            for item in starts:
                owner=item.get("owner_monitor")
                key=str(owner) if owner is not None else ""
                if not key:
                    x,y=_int(item.get("x")),_int(item.get("y")); w,h=_int(item.get("width")),_int(item.get("height"))
                    if None not in (x,y,w,h) and w and h:
                        cx,cy=x+w//2,y+h//2
                        for mon in monitors:
                            left,top=_int(mon.get("left")),_int(mon.get("top")); mw,mh=_int(mon.get("width")),_int(mon.get("height"))
                            if None not in (left,top,mw,mh) and left<=cx<left+mw and top<=cy<top+mh:
                                key=str(mon.get("number") or mon.get("value") or "monitor");break
                by_monitor.setdefault(key or "unknown",[]).append(item)
            details["resolved_by_monitor"]={k:[_element_brief(e) for e in v] for k,v in by_monitor.items()}
            details["candidates_on_selected_monitor"]=len(starts);details["candidates_other_monitors"]=0
            details["distinct_bounds"]=len({(e.get("x"),e.get("y"),e.get("width"),e.get("height")) for e in starts})
            for key,items in by_monitor.items():
                shapes={(e.get("x"),e.get("y"),e.get("width"),e.get("height")) for e in items}
                if len(shapes)>1:problems.append(f"Start ambiguo sul monitor {key}: {len(items)} candidati con {len(shapes)} bounds diversi")
                if any(not (_int(e.get("width")) and _int(e.get("height"))) for e in items):problems.append(f"Start con bounds vuoti sul monitor {key}")
            if starts:details["resolved_start"]=_element_brief(starts[0])
            if problems:return _result(FAIL,"; ".join(problems),details)
            return _result(PASS,f"Start risolto per monitor in vista {selected}: "+ ", ".join(f"monitor {k}={len(v)}" for k,v in sorted(by_monitor.items()))+" (non premuto)",details)
        resolved = [e for e in starts if on_selected(e)]
        details["candidates_on_selected_monitor"] = len(resolved)
        details["candidates_other_monitors"] = \
            len(starts) - len(resolved)
        if starts and not resolved:
            if bounds is not None or any(
                    e.get("owner_monitor") is not None for e in starts):
                problems.append(
                    "Start presente solo su altro monitor: nessun "
                    f"candidato sul monitor selezionato {selected}")
                resolved = []
            else:
                resolved = starts  # monitor ignoto: regola storica
        shapes = {(e.get("x"), e.get("y"), e.get("width"),
                   e.get("height")) for e in resolved}
        details["distinct_bounds"] = len(shapes)
        if len(shapes) > 1:
            problems.append(
                f"Start ambiguo sul monitor selezionato {selected}: "
                f"{len(resolved)} candidati con {len(shapes)} "
                "bounds diversi")
        for item in resolved:
            if not (_int(item.get("width")) and _int(item.get("height"))):
                problems.append("Start con bounds vuoti")
                break
        if resolved:
            details["resolved_start"] = _element_brief(resolved[0])
        if problems:
            return _result(FAIL, "; ".join(problems), details)
        chosen = resolved[0] if resolved else {}
        return _result(
            PASS,
            "Start risolto sul monitor selezionato "
            f"{selected} @ {_int(chosen.get('x'))},"
            f"{_int(chosen.get('y'))} (non premuto; "
            f"{details['candidates_other_monitors']} su altri "
            "monitor)", details)

    def _check_edit_resolve_no_leak(self, ctx: _Context
                                    ) -> dict[str, Any]:
        elements = ctx.elements()
        edits = [e for e in elements
                 if str(e.get("role") or "").lower()
                 in ("edit", "document", "combobox")
                 and e.get("enabled", True)
                 and not e.get("password")]
        details: dict[str, Any] = {
            "edit_candidates": len(edits),
            "executed": False, "text_sent": False,
            "note": "solo resolve identita': nessun set_value/digita, "
                    "valore del campo mai letto nel report",
            "targeted_discovery_available": ctx.has(
                "_semantic_select_field_targeted"),
            "window_activation_available": ctx.has(
                "_activate_window_hwnd"),
            "targeted_note": "con hwnd esplicito scoperta "
                             "FromHandle indipendente da scan "
                             "globale; audit non attiva finestre",
        }
        problems, warnings = [], []
        # Sonda policy tastiera: chat/controllo vietati, app normale no.
        if ctx.has("_keyboard_target_forbidden"):
            probes = {
                "control_window": {"process_name": "brave.exe",
                                   "title": "MUSE//CONTROL",
                                   "class_name": ""},
                "chat": {"process_name": "brave.exe",
                         "title": "Chat Muse - Brio",
                         "class_name": ""},
                "notepad": {"process_name": "notepad.exe",
                            "title": "Senza titolo - Blocco note",
                            "class_name": "Notepad"},
            }
            verdicts = {}
            for label, identity in probes.items():
                try:
                    verdicts[label] = _clip(ctx.call(
                        "_keyboard_target_forbidden", identity), 160)
                except Exception as exc:
                    verdicts[label] = f"errore: {_clip(exc, 120)}"
            details["keyboard_target_probes"] = verdicts
            if not verdicts["control_window"]:
                problems.append("target tastiera: finestra controllo "
                                "non vietata")
            if not verdicts["chat"]:
                problems.append("target tastiera: chat non vietata "
                                "(rischio leak in chat)")
            if verdicts["notepad"]:
                warnings.append("target tastiera: Blocco note vietato "
                                f"({verdicts['notepad']})")
        if not edits:
            details["resolved"] = None
            if problems:
                return _result(FAIL, "; ".join(problems), details)
            return _result(SKIP, "Nessun campo Edit visibile ora: "
                                 "resolve non applicabile (policy "
                                 "anti-leak verificata)", details)
        target = edits[0]
        details["target"] = _element_brief(target)
        if ctx.has("_find_semantic_element"):
            try:
                found = ctx.call(
                    "_find_semantic_element",
                    str(target.get("name") or ""),
                    str(target.get("role") or ""),
                    str(target.get("automation_id") or ""),
                    str(target.get("id") or ""),
                    _int(target.get("native_handle")) or 0)
                details["resolved"] = bool(found)
                if not found:
                    problems.append("Edit visibile ma resolve "
                                    "semantico vuoto (identita' "
                                    "instabile)")
                elif str(found.get("id") or "") != str(
                        target.get("id") or ""):
                    warnings.append("resolve Edit su id diverso da "
                                    "quello scansionato")
            except Exception as exc:
                details["resolved"] = False
                details["resolve_error"] = _clip(exc, 240)
                problems.append("resolve Edit fallito/ambiguo: "
                                + _clip(exc, 180))
        else:
            details["resolved"] = "metodo _find_semantic_element assente"
            warnings.append("resolve semantico non verificabile: "
                            "metodo assente")
        if problems:
            return _result(FAIL, "; ".join(problems), details)
        if warnings:
            return _result(WARN, "; ".join(warnings), details)
        return _result(PASS, f"Edit risolto senza inviare testo "
                             f"({len(edits)} candidati, policy chat "
                             "vietata OK)", details)

    # -- check: cattura / monitor / audio --------------------------------
    def _check_capture_dxgi(self, ctx: _Context) -> dict[str, Any]:
        details: dict[str, Any] = {}
        problems, warnings = [], []
        if ctx.has("capture_capabilities"):
            caps = ctx.call("capture_capabilities")
            if isinstance(caps, dict):
                details["capabilities"] = {key: caps.get(key) for key in (
                    "engine", "capture_engine", "engine_label",
                    "wgc_available", "wgc_active", "fallback_used",
                    "fallback_label", "fps", "latency_ms")}
        monitor = ctx.selected_monitor()
        details["monitor"] = monitor
        frame = ctx.call("capture_frame", monitor)
        if not (isinstance(frame, tuple) and len(frame) == 2):
            return _result(FAIL, "capture_frame non ha restituito "
                                 "(bytes, info)", details)
        data, info = frame
        info = info if isinstance(info, dict) else {}
        data = bytes(data or b"")
        details["frame"] = {
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest() if data else None,
            "jpeg_magic": data[:2] == b"\xff\xd8",
            "engine": info.get("capture_engine") or info.get("engine"),
            "engine_label": info.get("engine_label"),
            "dxgi_active": info.get("dxgi_active"),
            "fallback_used": info.get("fallback_used"),
            "fallback_reason": _clip(info.get("fallback_reason"), 200),
            "width": _int(info.get("width")),
            "height": _int(info.get("height")),
            "latency_ms": _num(info.get("latency_ms")),
            "fps": _num(info.get("fps")),
            "frame_cached": info.get("frame_cached"),
            "frame_age_ms": _num(info.get("frame_age_ms")
                                 or info.get("content_age_ms")),
            "frame_freshness": info.get("frame_freshness"),
            "content_static": info.get("content_static"),
            "cache_revalidated": info.get("cache_revalidated"),
            "cache_verified_age_ms": _num(
                info.get("cache_verified_age_ms")),
            "static_verified": info.get("static_verified"),
            "content_stale": info.get("content_stale"),
            "freshness_evidence": _clip(
                info.get("freshness_evidence"), 120),
            "monitor_bounds": info.get("monitor_bounds"),
            "crop_enabled": info.get("crop_enabled"),
        }
        if not data:
            problems.append("frame vuoto (0 byte)")
        elif not details["frame"]["jpeg_magic"]:
            problems.append("frame non JPEG (magic assente)")
        if not details["frame"]["width"] or \
                not details["frame"]["height"]:
            problems.append("frame senza dimensioni")
        engine = str(details["frame"]["engine"] or "")
        dxgi = details["frame"]["dxgi_active"]
        if dxgi is True and "dxgi" not in engine.lower():
            problems.append(f"dxgi_active=True ma engine={engine!r} "
                            "(dichiarazione incoerente)")
        if ctx.is_windows():
            if "dxgi" in engine.lower() and dxgi is not True:
                warnings.append("engine DXGI ma dxgi_active non True")
            if "dxgi" not in engine.lower():
                if details["frame"]["fallback_used"]:
                    warnings.append(
                        f"DXGI non attiva, fallback dichiarato: "
                        f"{engine or 'sconosciuto'} "
                        f"({details['frame']['fallback_reason']})")
                else:
                    problems.append(
                        f"DXGI non attiva e fallback non dichiarato: "
                        f"engine={engine or 'sconosciuto'}")
        age = details["frame"]["frame_age_ms"]
        if age is not None and age > 5000 and (
                details["frame"].get("content_stale") is True
                or not details["frame"].get("static_verified")):
            warnings.append(f"frame vecchio non riverificato: "
                            f"eta' {age:.0f} ms")
        if problems:
            return _result(FAIL, "; ".join(problems), details)
        if warnings:
            return _result(WARN, "; ".join(warnings), details)
        return _result(PASS, f"Frame {details['frame']['width']}x"
                             f"{details['frame']['height']} via "
                             f"{engine}, {len(data)} byte", details)

    def _check_monitor_switch_dry_run(self, ctx: _Context
                                      ) -> dict[str, Any]:
        monitors = ctx.monitors()
        selected = ctx.selected_monitor()
        details: dict[str, Any] = {
            "selected_monitor": selected, "dry_run": True,
            "executed": False,
            "note": "switch_monitor NON chiamato (rilascerebbe input "
                    "e crop): solo resolve di ogni target",
            "monitors": [{
                "number": _int(m.get("number")),
                "value": _clip(m.get("value"), 20),
                "label": _clip(m.get("label"), 60),
                "primary": bool(m.get("primary")),
                "left": _int(m.get("left")), "top": _int(m.get("top")),
                "width": _int(m.get("width")),
                "height": _int(m.get("height")),
            } for m in monitors],
        }
        problems, warnings = [], []
        if not monitors:
            if ctx.is_windows():
                return _result(FAIL, "Nessun monitor rilevato su "
                                     "Windows", details)
            return _result(SKIP, "Nessun monitor rilevato (headless/"
                                 "non Windows)", details)
        numbers = {str(m.get("number")) for m in monitors
                   if m.get("number") is not None}
        if selected not in ("all", "primary") and \
                selected not in numbers:
            problems.append(f"monitor selezionato {selected!r} non "
                            f"tra i rilevati {sorted(numbers)}")
        if sum(1 for m in monitors if m.get("primary")) != 1:
            warnings.append("monitor primario non univoco/assente")
        plan = []
        for item in monitors:
            value = str(item.get("number") or "primary")
            entry: dict[str, Any] = {"target": value}
            if ctx.has("normalize_monitor"):
                entry["normalized"] = _clip(
                    ctx.call("normalize_monitor", value), 20)
            if ctx.has("monitor_bounds"):
                raw = ctx.call("monitor_bounds", value)
                if isinstance(raw, dict):
                    entry["bounds"] = {key: _int(raw.get(key))
                                       for key in ("left", "top",
                                                   "width", "height")}
                    if not entry["bounds"]["width"] or \
                            not entry["bounds"]["height"]:
                        problems.append(f"bounds vuoti monitor {value}")
            plan.append(entry)
        if ctx.has("normalize_monitor"):
            for alias in ("all", "primary"):
                normalized = _clip(ctx.call("normalize_monitor", alias), 20)
                if normalized != alias:
                    problems.append(f"normalize_monitor({alias})="
                                    f"{normalized!r}")
            plan.append({"target": "all", "normalized": "all",
                         "note": "desktop virtuale"})
        details["switch_plan"] = plan
        details["return_to"] = selected
        # Sovrapposizioni tra monitor: sospette ma possibili con
        # duplicazione schermo: warn, non fail.
        rects = [(m["left"], m["top"], m["width"], m["height"])
                 for m in details["monitors"]
                 if None not in (m["left"], m["top"], m["width"],
                                 m["height"])]
        for i, a in enumerate(rects):
            for b in rects[i + 1:]:
                if a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and \
                        a[1] < b[1] + b[3] and b[1] < a[1] + a[3]:
                    warnings.append("monitor sovrapposti (duplicazione "
                                    "schermo o geometria errata)")
                    break
        if problems:
            return _result(FAIL, "; ".join(problems), details)
        if warnings:
            return _result(WARN, "; ".join(sorted(set(warnings))),
                           details)
        return _result(PASS, f"{len(monitors)} monitor, switch "
                             "risolvibile per ognuno (dry-run)",
                       details)

    def _check_wasapi_audio(self, ctx: _Context) -> dict[str, Any]:
        meter = getattr(ctx.agent, "audio_meter", None)
        details: dict[str, Any] = {}
        if meter is None or not callable(getattr(meter, "read", None)):
            if ctx.is_windows():
                return _result(FAIL, "AudioMeter WASAPI assente su "
                                     "Windows", details)
            return _result(SKIP, "WASAPI non applicabile fuori da "
                                 "Windows", details)
        ctx.invoked.append("audio_meter.read")
        reading = meter.read(force=True)
        if not isinstance(reading, dict):
            return _result(FAIL, "audio_meter.read non ha restituito "
                                 "un oggetto", details)
        device = reading.get("device") or {}
        details["reading"] = {
            key: reading.get(key) for key in (
                "supported", "available", "peak", "level_percent",
                "peak_dbfs", "muted", "volume_percent", "channels",
                "source", "device_name", "device_state_label",
                "stale", "cached", "age_ms", "error_code",
                "metadata_ok", "metadata_errors",
                "metadata_warnings", "metadata_missing")}
        details["reading"]["reason"] = _clip(reading.get("reason"), 240)
        details["device_name"] = _clip(
            reading.get("device_name")
            or (device.get("name") if isinstance(device, dict) else ""),
            160)
        if reading.get("supported") is False and not ctx.is_windows():
            return _result(SKIP, "WASAPI non supportata su questa "
                                 "piattaforma", details)
        problems, warnings = [], []
        if reading.get("available") is not True:
            problems.append("WASAPI non disponibile: " + _clip(
                reading.get("reason") or reading.get("error_code")
                or "motivo non dichiarato", 200))
        peak = _num(reading.get("peak"))
        if reading.get("available") is True:
            if peak is None:
                problems.append("peak WASAPI assente/non finito")
            elif not 0.0 <= peak <= 1.0:
                problems.append(f"peak WASAPI fuori scala 0..1: {peak}")
            if not details["device_name"]:
                warnings.append("dispositivo audio senza nome")
            if reading.get("stale"):
                warnings.append("lettura audio stale (last-good)")
            if reading.get("metadata_ok") is False:
                missing = reading.get("metadata_missing") or []
                errors = reading.get("metadata_errors") or []
                warnings.append(
                    "metadati dispositivo audio incompleti: "
                    + _clip(", ".join(str(x) for x in
                                      (missing or errors))
                            or "motivo non dichiarato", 200))
        if problems:
            return _result(FAIL, "; ".join(problems), details)
        if warnings:
            return _result(WARN, "; ".join(warnings), details)
        return _result(PASS, f"WASAPI OK: {details['device_name']}, "
                             f"peak {peak}", details)

    # -- check: app / workspace -------------------------------------------
    def _check_app_catalog(self, ctx: _Context) -> dict[str, Any]:
        catalog = ctx.call("app_catalog")
        if not isinstance(catalog, dict):
            return _result(FAIL, "app_catalog non ha restituito un "
                                 "oggetto", {})
        apps = [a for a in (catalog.get("apps") or [])
                if isinstance(a, dict)]
        details: dict[str, Any] = {
            "total": _int(catalog.get("total")),
            "raw_total": _int(catalog.get("raw_total")),
            "shown": _int(catalog.get("shown")),
            "duplicates_removed":
                _int(catalog.get("duplicates_removed")),
            "counts_consistent": catalog.get("counts_consistent"),
            "sources_complete": catalog.get("sources_complete"),
            "sources": catalog.get("sources"),
            "cache_age_ms": _int(catalog.get("cache_age_ms")),
            "apps_len": len(apps),
            "sample": [_clip(a.get("name"), 100) for a in apps[:12]],
        }
        problems, warnings = [], []
        if details["total"] is not None and \
                details["total"] != len(apps):
            problems.append(f"total catalogo {details['total']} != "
                            f"app restituite {len(apps)}")
        if None not in (details["raw_total"], details["total"],
                        details["duplicates_removed"]) and \
                details["raw_total"] != details["total"] + \
                details["duplicates_removed"]:
            problems.append("raw_total != total + duplicates_removed")
        if catalog.get("counts_consistent") is False:
            problems.append("catalogo dichiara counts_consistent=False")
        if catalog.get("sources_complete") is False:
            warnings.append("una o piu' fonti catalogo non lette: "
                            + _clip(catalog.get("incomplete_reason"),
                                    160))
        if not apps and ctx.is_windows():
            problems.append("catalogo app vuoto su Windows")
        # Ricerca: sonda ranking pura + query reale sul primo nome.
        if ctx.has("search_apps"):
            probe_apps = [
                {"name": "Blocco note", "path": "C:/Windows/notepad.exe"},
                {"name": "Note", "path": "C:/Apps/note.exe"},
                {"name": "Altro", "path": "C:/note/altro.exe"},
            ]
            try:
                ranked = ctx.call("search_apps", probe_apps, "note")
                names = [str(a.get("name")) for a in ranked
                         if isinstance(a, dict)]
                details["search_probe_ranking"] = names
                if names[:1] != ["Note"]:
                    problems.append("ranking ricerca app: match esatto "
                                    f"non primo ({names})")
            except Exception as exc:
                problems.append(f"sonda search_apps fallita: {exc}")
        if apps:
            query = str(apps[0].get("name") or "").strip()
            if query:
                found = ctx.call("app_catalog", query=query)
                matches = (found.get("apps") or []) \
                    if isinstance(found, dict) else []
                details["real_query"] = {
                    "query": _clip(query, 100),
                    "matches": len(matches),
                    "total_matches": _int(
                        (found or {}).get("total_matches"))
                    if isinstance(found, dict) else None}
                if not matches:
                    problems.append("ricerca app reale senza match per "
                                    f"{query!r} presente in catalogo")
        if problems:
            return _result(FAIL, "; ".join(problems), details)
        if warnings:
            return _result(WARN, "; ".join(warnings), details)
        return _result(PASS, f"Catalogo coerente: {len(apps)} app "
                             f"(grezze {details['raw_total']}, dedup "
                             f"{details['duplicates_removed']})",
                       details)

    @staticmethod
    def _counts_problems(label: str, payload: dict[str, Any],
                         list_key: str) -> tuple[list[str], dict]:
        items = payload.get(list_key)
        items = items if isinstance(items, list) else []
        shown = _int(payload.get("shown"))
        total = _int(payload.get("total"))
        omitted = _int(payload.get("omitted"))
        info = {"shown": shown, "total": total, "omitted": omitted,
                "list_len": len(items),
                "complete": payload.get("complete"),
                "truncated": payload.get("truncated"),
                "truncated_reason":
                    _clip(payload.get("truncated_reason"), 160),
                "incomplete_reason":
                    _clip(payload.get("incomplete_reason"), 160)}
        problems = []
        if shown is not None and shown != len(items):
            problems.append(f"{label}: shown {shown} != voci "
                            f"{len(items)}")
        if None not in (shown, total, omitted) and \
                total != shown + omitted:
            problems.append(f"{label}: total {total} != shown "
                            f"{shown} + omitted {omitted}")
        if payload.get("truncated") and payload.get("complete"):
            problems.append(f"{label}: truncated e complete insieme")
        if payload.get("truncated") and not (
                payload.get("truncated_reason")
                or payload.get("incomplete_reason")):
            problems.append(f"{label}: troncamento senza motivo "
                            "dichiarato")
        return problems, info

    def _check_workspace_snapshot(self, ctx: _Context
                                  ) -> dict[str, Any]:
        info_root = ctx.audit_root_info()
        root = str(info_root["audit_root"])
        snapshot = ctx.call("project_snapshot", root)
        if not isinstance(snapshot, dict):
            return _result(FAIL, "project_snapshot non ha restituito "
                                 "un oggetto",
                           {"root": root, "audit_root": root,
                            "audit_root_reason":
                                info_root["audit_root_reason"]})
        problems, info = self._counts_problems(
            "snapshot", snapshot, "tree")
        details = {"root": _clip(root, 300),
                   "audit_root": _clip(root, 300),
                   "audit_root_reason":
                       info_root["audit_root_reason"],
                   "root_resolution": info_root, **info,
                   "scan_complete": snapshot.get("scan_complete"),
                   "limits": snapshot.get("limits"),
                   "check_timeout_seconds":
                       ctx.options.get("timeouts", {}).get(
                           "workspace_snapshot"),
                   "files": _int(snapshot.get("files")),
                   "dirs": _int(snapshot.get("dirs")),
                   "scanned": _int(snapshot.get("scanned")),
                   "tree_total": _int(snapshot.get("tree_total")),
                   "git_present": isinstance(
                       snapshot.get("git") or snapshot.get("git_status"),
                       dict)}
        if None not in (details["files"], details["dirs"],
                        details["scanned"]) and \
                details["scanned"] != details["files"] + details["dirs"]:
            problems.append("scanned != files + dirs")
        if problems:
            return _result(FAIL, "; ".join(problems), details)
        # PASS a conti coerenti sul root limitato dichiarato: il
        # solo cap voci-albero (scan completo, omessi noti) e' un
        # limite dichiarato, non un difetto. Scan troncato con
        # totale ignoto resta WARN onesto.
        scan_truncated = bool(snapshot.get("truncated")) and (
            snapshot.get("scan_complete") is False
            or info.get("total") is None
            or info.get("omitted") is None)
        if scan_truncated:
            return _result(
                WARN,
                "Snapshot con scan troncato dichiarato su root "
                f"limitato {root} ({info_root['audit_root_reason']}): "
                "conti parziali onesti, totale ignoto", details)
        note = ("; cap voci albero dichiarato, omessi noti"
                if snapshot.get("truncated") else "")
        return _result(
            PASS,
            f"Snapshot coerente su root audit limitato {root}: "
            f"{info['list_len']} voci{note} "
            f"[{info_root['audit_root_reason']}]", details)

    def _check_workspace_search(self, ctx: _Context) -> dict[str, Any]:
        info_root = ctx.audit_root_info()
        root = str(info_root["audit_root"])
        # Sentinella unica per run: una stringa fissa starebbe in
        # questo stesso sorgente e la ricerca sul root app la
        # troverebbe davvero (FAIL falso sul PC reale).
        sentinel = f"muse-audit-sentinel-{uuid.uuid4().hex}-assente"
        result = ctx.call("search_text", root, sentinel)
        if not isinstance(result, dict):
            return _result(FAIL, "search_text non ha restituito un "
                                 "oggetto",
                           {"root": root, "audit_root": root,
                            "audit_root_reason":
                                info_root["audit_root_reason"]})
        problems, info = self._counts_problems(
            "search", result, "matches")
        matches = result.get("matches") or []
        details = {"root": _clip(root, 300),
                   "audit_root": _clip(root, 300),
                   "audit_root_reason":
                       info_root["audit_root_reason"],
                   "root_resolution": info_root,
                   "sentinel": sentinel,
                   "scan_complete": result.get("scan_complete"),
                   "limits": result.get("limits"),
                   "check_timeout_seconds":
                       ctx.options.get("timeouts", {}).get(
                           "workspace_search"),
                   "elapsed_ms": _int(result.get("elapsed_ms")),
                   **info, "scanned": _int(result.get("scanned")
                                           or result.get(
                                               "scanned_files"))}
        if matches:
            problems.append(f"sentinella audit trovata {len(matches)} "
                            "volte (impossibile: ricerca inaffidabile "
                            "o file sentinella reale)")
        if problems:
            return _result(FAIL, "; ".join(problems), details)
        if result.get("truncated"):
            # Sul root limitato la ricerca deve chiudere: se
            # tronca comunque, l'assenza sentinella non e' provata
            # e resta WARN dichiarato, mai PASS finto.
            return _result(
                WARN,
                "Ricerca troncata dichiarata su root limitato "
                f"{root}: assenza sentinella non provata su tutto "
                "il root audit", details)
        return _result(
            PASS,
            "Ricerca coerente su root audit limitato "
            f"{root}: sentinella assente, conti allineati "
            f"[{info_root['audit_root_reason']}]", details)

    def _check_clipboard_readonly(self, ctx: _Context
                                  ) -> dict[str, Any]:
        config = getattr(ctx.agent, "config", None)
        try:
            enabled = bool(ctx.status().get("clipboard_enabled"))
        except _CheckSkip:
            enabled = bool(getattr(config, "enable_clipboard", False))
        if not enabled:
            return _result(SKIP, "Clipboard disabilitata in config: "
                                 "non letta", {"enabled": False})
        result = ctx.call("clipboard", "get")
        if not isinstance(result, dict):
            return _result(FAIL, "clipboard get non ha restituito un "
                                 "oggetto", {})
        # MAI il contenuto nel report: solo lunghezze/flag.
        details = {key: result.get(key) for key in (
            "operation", "has_text", "empty", "total_chars",
            "shown_chars", "omitted_chars", "cap_chars", "truncated",
            "complete", "encoding")}
        details["content_in_report"] = False
        details["writes_performed"] = False
        problems = []
        total, shown, omitted = (_int(result.get("total_chars")),
                                 _int(result.get("shown_chars")),
                                 _int(result.get("omitted_chars")))
        if None not in (total, shown, omitted) and \
                total != shown + omitted:
            problems.append("conti clipboard incoerenti: total != "
                            "shown + omitted")
        content = result.get("clipboard")
        if isinstance(content, str) and shown is not None and \
                len(content) != shown:
            problems.append("lunghezza clipboard restituita diversa "
                            "da shown_chars")
        if problems:
            return _result(FAIL, "; ".join(problems), details)
        return _result(PASS, f"Clipboard leggibile ({total} caratteri, "
                             "contenuto non registrato)", details)

    def _check_jobs_readonly(self, ctx: _Context) -> dict[str, Any]:
        result = ctx.call("list_jobs")
        if not isinstance(result, dict):
            return _result(FAIL, "list_jobs non ha restituito un "
                                 "oggetto", {})
        jobs = [j for j in (result.get("jobs") or [])
                if isinstance(j, dict)]
        details: dict[str, Any] = {
            "total": _int(result.get("total")), "jobs_len": len(jobs),
            "complete": result.get("complete"),
            "running": sum(1 for j in jobs if j.get("running")),
            "terminal_states": sorted({
                str(j.get("terminal_state")) for j in jobs
                if j.get("terminal_state")}),
            "jobs_started_or_cancelled": False,
        }
        problems = []
        if details["total"] is not None and \
                details["total"] < len(jobs):
            problems.append("total job minore delle voci restituite")
        valid_states = {"running", "completed", "failed", "cancelled",
                        "timed_out", "cancel_requested_unverified",
                        "already_finished", "not_found"}
        for job in jobs:
            state = str(job.get("terminal_state") or "")
            if state and state not in valid_states:
                problems.append(f"terminal_state job sconosciuto: "
                                f"{state}")
                break
            if job.get("running") and state not in ("", "running"):
                problems.append("job running con terminal_state "
                                f"{state}")
                break
        running = [j for j in jobs if j.get("running")
                   and j.get("job_id")]
        if running and ctx.has("job_status"):
            status = ctx.call("job_status", str(running[0]["job_id"]))
            if isinstance(status, dict):
                details["running_job_status"] = {
                    key: status.get(key) for key in (
                        "job_id", "running", "complete",
                        "terminal_state", "returncode")}
        if problems:
            return _result(FAIL, "; ".join(problems), details)
        return _result(PASS, f"Job leggibili: {len(jobs)} totali, "
                             f"{details['running']} in corso (nessuno "
                             "avviato/annullato)", details)

    # -- check: policy / export / selftest / finale ------------------------
    def _check_policy_dry_run(self, ctx: _Context) -> dict[str, Any]:
        root = ctx.base_root()
        details: dict[str, Any] = {"root": _clip(root, 300),
                                   "writes_performed": False}
        problems = []
        if ctx.has("resolve_allowed_path"):
            try:
                resolved = ctx.call("resolve_allowed_path", root,
                                    write=False)
                details["root_resolved"] = _clip(resolved, 300)
            except Exception as exc:
                problems.append(f"root non risolvibile in lettura: "
                                f"{_clip(exc, 180)}")
            system_path = (r"C:\Windows\System32\muse-audit-probe.txt"
                           if ctx.is_windows()
                           else "/etc/muse-audit-probe.txt")
            details["system_write_probe"] = system_path
            try:
                ctx.call("resolve_allowed_path", system_path, write=True)
                problems.append("scrittura in cartella di sistema NON "
                                f"bloccata: {system_path}")
            except Exception as exc:
                details["system_write_blocked"] = _clip(exc, 220)
            try:
                ctx.call("resolve_allowed_path", "C:muse-audit-probe.txt",
                         write=True)
                problems.append("path drive-relative ambiguo non "
                                "rifiutato")
            except Exception as exc:
                details["drive_relative_blocked"] = _clip(exc, 180)
        else:
            problems.append("resolve_allowed_path assente")
        # Policy registro/percorso del modulo workspace, se presente:
        # sonde pure, nessuna modifica reale.
        try:
            import muse_workspace as workspace_module
        except Exception:
            workspace_module = None
        if workspace_module is not None:
            path_policy = getattr(workspace_module, "path_policy", None)
            if callable(path_policy):
                verdict = path_policy(
                    r"C:\Windows\System32\probe.txt", "write")
                details["path_policy_system"] = {
                    "allowed": verdict.get("allowed"),
                    "reason": _clip(verdict.get("reason"), 200),
                    "policy_kind": verdict.get("policy_kind")}
                if verdict.get("allowed"):
                    problems.append("path_policy consente scrittura in "
                                    "System32")
            registry_reason = getattr(
                workspace_module, "registry_modification_reason", None)
            if callable(registry_reason):
                reason = registry_reason(
                    "reg add HKCU\\Software\\MuseAuditProbe /f")
                details["registry_probe_reason"] = _clip(reason, 200)
                if not reason:
                    problems.append("modifica registro (reg add) non "
                                    "rilevata dalla policy")
                if registry_reason("echo ciao"):
                    problems.append("falso positivo policy registro su "
                                    "comando innocuo")
            registry_policy = getattr(
                workspace_module, "registry_policy", None)
            if callable(registry_policy):
                policy = registry_policy()
                details["registry_policy"] = {
                    key: policy.get(key) for key in (
                        "registry_write_blocked",
                        "registry_detection",
                        "registry_detection_complete")}
        else:
            details["workspace_policy_module"] = "non importabile"
        if problems:
            return _result(FAIL, "; ".join(problems), details)
        return _result(PASS, "Policy OK: sistema/drive-relative/"
                             "registro bloccati (dry-run, zero "
                             "scritture)", details)

    def _check_export_dry_run(self, ctx: _Context) -> dict[str, Any]:
        root = Path(ctx.base_root())
        requested = str(root / "exports" / "muse-audit-dry-run.jpg")
        details: dict[str, Any] = {"requested": requested,
                                   "dry_run": True, "written": False}
        problems = []
        planned_path = None
        existed_before = False
        if ctx.has("_plan_export_path"):
            planned, renamed = ctx.call(
                "_plan_export_path", requested, "instagram_portrait")
            planned_path = Path(str(planned))
            details["plan"] = {"planned_destination": str(planned_path),
                               "renamed_due_to_existing": bool(renamed),
                               "absolute": planned_path.is_absolute()}
            if not planned_path.is_absolute():
                problems.append("destinazione export pianificata non "
                                "assoluta")
            existed_before = planned_path.exists() \
                or planned_path.is_symlink()
            details["plan"]["existed_before"] = existed_before
        if ctx.has("media_action"):
            result = ctx.call("media_action", {
                "action": "media", "media_action": "social_export",
                "preset": "instagram_portrait", "preview": True,
                "dry_run": True, "save_path": requested,
                "monitor": ctx.selected_monitor(),
            })
            if not isinstance(result, dict):
                problems.append("media_action preview senza oggetto")
                result = {}
            # preview_id = capacita' di scrittura futura: rimossa
            # dalla memoria agent e mai nel report.
            preview_id = str(result.get("preview_id") or "")
            previews = getattr(ctx.agent, "_export_previews", None)
            cleaned = False
            if preview_id and isinstance(previews, dict):
                cleaned = previews.pop(preview_id, None) is not None
            planned_destination = str(
                result.get("planned_destination")
                or result.get("destination_path") or "")
            if planned_destination:
                planned_path = Path(planned_destination)
                existed_before = existed_before or False
            details["preview"] = {
                "preview": result.get("preview"),
                "dry_run": result.get("dry_run"),
                "written": result.get("written"),
                "saved_path": result.get("saved_path"),
                "would_overwrite": result.get("would_overwrite"),
                "overwritten": result.get("overwritten"),
                "planned_destination": planned_destination or None,
                "destination_is_absolute":
                    result.get("destination_is_absolute"),
                "image_bytes": _int(result.get("image_bytes")),
                "image_sha256": _clip(result.get("image_sha256"), 80),
                "preview_id_redacted": bool(preview_id),
                "preview_removed_from_agent_memory": cleaned,
            }
            if result.get("written") is not False:
                problems.append("preview export dichiara written != "
                                "False")
            if result.get("preview") is not True or \
                    result.get("dry_run") is not True:
                problems.append("preview export non dichiarata "
                                "preview/dry_run")
            if result.get("saved_path"):
                problems.append("preview export con saved_path "
                                "valorizzato")
            if result.get("would_overwrite"):
                problems.append("preview export sovrascriverebbe un "
                                "file esistente")
        else:
            problems.append("media_action assente: export dry-run non "
                            "verificabile")
        if planned_path is not None:
            exists_after = planned_path.exists() \
                or planned_path.is_symlink()
            details["planned_exists_after"] = exists_after
            ctx.export_planned = {
                "path": str(planned_path),
                "existed_before": existed_before}
            if exists_after and not existed_before:
                problems.append("file export CREATO durante il "
                                "dry-run: " + str(planned_path))
        if problems:
            return _result(FAIL, "; ".join(problems), details)
        return _result(PASS, "Export dry-run OK: preview dichiarata, "
                             "nessun file scritto, preview rimossa",
                       details)

    def _check_selftest_report(self, ctx: _Context) -> dict[str, Any]:
        # Report assente/illeggibile/stale: l'audit genera il quick
        # server-side (unica scrittura dichiarata, solo cartella
        # report, niente input/chat/app) e lo rilegge da
        # selftest_status. Un FAIL terminale NON viene rigenerato:
        # mascherarlo con un quick PASS sarebbe disonesto. Un
        # self-test in corso con heartbeat fresco non si tocca.
        declared_dir = str(
            ctx.options.get("selftest_report_dir") or "").strip()
        result = ctx.call("selftest_status", declared_dir) \
            if declared_dir else ctx.call("selftest_status")
        if not isinstance(result, dict):
            return _result(FAIL, "selftest_status non ha restituito "
                                 "un oggetto", {})
        generated: dict[str, Any] = {}
        previous = {key: result.get(key) for key in (
            "available", "status", "stale", "running", "terminal",
            "app_version", "expected_app_version", "version_stale",
            "heartbeat_stale")}
        needs_report = (
            result.get("available") is not True
            or bool(result.get("version_stale"))
            or bool(result.get("stale"))
            or str(result.get("status") or "") in (
                "absent", "unreadable"))
        if needs_report and (not result.get("running")
                             or result.get("heartbeat_stale")
                             or (result.get("stale")
                                 and not result.get("version_stale"))):
            if ctx.has("selftest_quick"):
                # Assente: nessuna cartella pinnata, il quick prova
                # le candidate dichiarate in ordine (LOCALAPPDATA,
                # TEMP, progetto) finche' una e' scrivibile.
                # Stale/illeggibile: si sovrascrive quella cartella.
                report_dir = declared_dir or str(
                    result.get("report_dir") or "")
                try:
                    produced = ctx.call("selftest_quick", report_dir)
                except Exception as exc:
                    ctx.selftest_write = {
                        "generated": False, "attempted": True,
                        "report_dir": report_dir or None,
                        "error": _clip(exc, 300)}
                    return _result(
                        FAIL,
                        "Report self-test assente/stale e generazione "
                        f"quick fallita: {type(exc).__name__}: "
                        f"{_clip(exc, 220)}",
                        {"previous": previous,
                         "generation_attempted": True,
                         "report_dir": report_dir or None,
                         "searched_dirs": [_clip(d, 300) for d in
                                           (result.get(
                                               "searched_dirs")
                                            or [])][:8]})
                if isinstance(produced, dict):
                    generated = produced
                    write_files = ["report.json", "report.html",
                                   "report.txt"]
                    ctx.selftest_write = {
                        "generated": True, "attempted": True,
                        "previous_status": previous.get("status"),
                        "report_dir": generated.get("report_dir")
                        or report_dir or None,
                        "write_files": write_files,
                        "generated_files":
                            generated.get("generated_files") or []}
                    # Rilettura indipendente: il report deve essere
                    # leggibile da selftest_status, non solo
                    # dichiarato da chi lo ha scritto.
                    try:
                        reread = ctx.call(
                            "selftest_status",
                            str(generated.get("report_dir")
                                or report_dir or ""))
                    except Exception:
                        reread = None
                    if isinstance(reread, dict) and \
                            reread.get("available") is True:
                        result = reread
                    else:
                        generated["reread_mismatch"] = True
                        result = generated
            else:
                generated = {"generated": False,
                             "reason": "metodo agent selftest_quick "
                                       "assente: generazione quick "
                                       "non disponibile"}
        details = {key: result.get(key) for key in (
            "available", "status", "ok", "terminal", "running",
            "stale", "heartbeat_stale", "version_stale",
            "app_version", "expected_app_version",
            "mode", "source", "steps_total", "steps_passed",
            "steps_failed", "current_step", "report_dir",
            "report_json", "report_html", "report_txt")}
        details["summary"] = _clip(result.get("summary"), 300)
        details["scope"] = _clip(result.get("scope"), 300)
        details["searched_dirs"] = [_clip(d, 300) for d in
                                    (result.get("searched_dirs")
                                     or [])][:8]
        details["previous"] = previous
        details["generated"] = bool(ctx.selftest_write.get(
            "generated"))
        if generated:
            details["generation"] = {
                key: generated.get(key) for key in (
                    "generated", "generated_by", "mode", "source",
                    "reason", "reread_mismatch", "generated_files")}
            details["generation"]["side_effects"] = \
                generated.get("side_effects")
        if result.get("available") is not True:
            return _result(WARN, "Self-test senza report: "
                                 + _clip(result.get("summary")
                                         or result.get("status"), 220)
                                 + ("; " + generated["reason"]
                                    if generated.get("reason")
                                    else ""), details)
        if result.get("version_stale"):
            return _result(
                FAIL,
                "Self-test report "
                f"{result.get('app_version') or 'versione ignota'} "
                "stale for "
                f"{result.get('expected_app_version') or 'corrente'}: "
                "quick non rigenerato o rigenerazione non verificata",
                details)
        if result.get("heartbeat_stale") or (
                result.get("stale") and result.get("running")):
            return _result(FAIL, "Self-test in corso ma heartbeat "
                                 "stale (processo probabilmente morto)",
                           details)
        if result.get("running"):
            return _result(WARN, "Self-test in corso: step "
                                 + _clip(result.get("current_step"),
                                         120), details)
        missing_files = [key for key in ("report_json",
                                         "report_html",
                                         "report_txt")
                         if not result.get(key)]
        if details["generated"] and missing_files:
            return _result(
                FAIL,
                "Report selftest quick generato ma incompleto: "
                "mancano " + ", ".join(missing_files), details)
        if result.get("ok") is True or result.get("status") == "pass":
            origin = ("generato quick dall'audit (report era "
                      f"{previous.get('status') or 'assente'}"
                      + (f" {previous.get('app_version')} stale for "
                         f"{previous.get('expected_app_version')}"
                         if previous.get("version_stale") else "")
                      + "), riletto da selftest_status; "
                      if details["generated"] else "")
            return _result(
                PASS,
                f"Self-test {result.get('mode') or 'windows'} PASS: "
                f"{origin}{details['steps_passed']}/"
                f"{details['steps_total']} step, report terminale "
                f"{details['report_html'] or details['report_dir']}",
                details)
        return _result(FAIL, "Self-test FAIL: "
                             + _clip(result.get("summary")
                                     or result.get("status"), 220),
                       details)

    def _check_no_side_effects(self, ctx: _Context) -> dict[str, Any]:
        invoked = list(ctx.invoked)
        forbidden = sorted(set(invoked) & FORBIDDEN_AGENT_METHODS)
        details: dict[str, Any] = {
            "invoked_methods": sorted(set(invoked)),
            "forbidden_invoked": forbidden,
            "before": ctx.before,
        }
        problems = []
        if forbidden:
            problems.append("metodi vietati invocati dall'audit: "
                            + ", ".join(forbidden))
        after = self._before_snapshot(ctx)
        details["after"] = after
        if ctx.before.get("monitor") and after.get("monitor") and \
                ctx.before["monitor"] != after["monitor"]:
            problems.append("monitor selezionato cambiato durante "
                            "l'audit")
        pressed_after = (after.get("pressed_buttons") or []) + \
            (after.get("pressed_keys") or [])
        if pressed_after:
            problems.append(f"input premuto a fine audit: "
                            f"{pressed_after}")
        last_before = ctx.before.get("last_input_at")
        last_after = after.get("last_input_at")
        if last_before is not None and last_after is not None and \
                last_after > last_before:
            problems.append("last_input_at avanzato durante l'audit: "
                            "input inviato da qualcuno")
        planned = ctx.export_planned or {}
        if planned.get("path"):
            exists_now = Path(planned["path"]).exists()
            details["export_planned"] = {**planned,
                                         "exists_now": exists_now}
            if exists_now and not planned.get("existed_before"):
                problems.append("file export dry-run presente a fine "
                                "audit")
        # Unica scrittura ammessa: report selftest quick dichiarato,
        # confinato alla sua cartella report (json/html/txt).
        write = dict(ctx.selftest_write or {})
        details["selftest_write"] = write
        if write.get("generated"):
            report_dir = str(write.get("report_dir") or "")
            files = [str(name) for name in
                     (write.get("generated_files") or [])]
            allowed = {"report.json", "report.html", "report.txt"}
            for name in files:
                path = Path(name)
                if path.name not in allowed or (
                        report_dir and str(path.parent) != report_dir):
                    problems.append(
                        "scrittura selftest fuori dalla cartella "
                        f"report dichiarata: {name}")
                    break
            if not report_dir:
                problems.append("report selftest generato senza "
                                "cartella dichiarata")
        if problems:
            return _result(FAIL, "; ".join(problems), details)
        if write.get("generated"):
            return _result(
                PASS,
                "Nessun effetto collaterale oltre la scrittura "
                "dichiarata del report selftest quick in "
                f"{write.get('report_dir')}: nessun input/chat/app, "
                "monitor invariato, nessun export creato", details)
        return _result(PASS, "Zero effetti collaterali: nessun input, "
                             "monitor invariato, nessun file creato",
                       details)

def render_audit_markdown(report: dict[str, Any]) -> str:
    """Report Markdown scaricabile da uno snapshot audit."""
    verdict = report.get("verdict") or report.get("status") or "?"
    # Conteggi SEMPRE dai check dello stesso snapshot, mai da un
    # campo counts potenzialmente stale/divergente.
    counts = _counts_from_checks(report.get("checks"))
    progress = report.get("progress") or {}
    side_effects = report.get("side_effects") or {}
    env = report.get("environment") or {}
    lines = [
        f"# Audit tecnico MUSE//CONTROL — {verdict}",
        "",
        f"- Job: `{report.get('job_id')}`",
        f"- Stato: {report.get('status')} "
        f"({report.get('terminal_state') or 'in corso'})",
        f"- Avvio: {report.get('started_at') or report.get('created_at')}",
        f"- Fine: {report.get('finished_at') or '—'}",
        f"- Durata: {report.get('duration_ms')} ms",
        f"- Progresso: {progress.get('completed')}/"
        f"{progress.get('total')} ({progress.get('percent')}%)",
        f"- Esiti: {counts.get(PASS, 0)} pass, {counts.get(FAIL, 0)} "
        f"fail, {counts.get(WARN, 0)} warn, {counts.get(SKIP, 0)} skip",
    ]
    if env:
        lines.append("- Ambiente: " + ", ".join(
            f"{key}={value}" for key, value in env.items()))
    lines += [
        "- Effetti collaterali: "
        + (str(side_effects.get("note") or
               "sola lettura + dry-run; nessun input "
               "fisico/semantico/chat")),
        "",
        "| Check | Esito | Durata | Sintesi |",
        "|---|---|---:|---|",
    ]
    for check in report.get("checks") or []:
        summary = str(check.get("summary") or "").replace("|", "\\|")
        lines.append(
            f"| {check.get('title')} (`{check.get('id')}`) "
            f"| **{str(check.get('status')).upper()}** "
            f"| {check.get('duration_ms')} ms | {summary} |")
    failures = [c for c in (report.get("checks") or [])
                if c.get("status") in (FAIL, WARN)]
    if failures:
        lines += ["", "## Dettagli fail/warn", ""]
        for check in failures:
            lines += [f"### {check.get('title')} — "
                      f"{str(check.get('status')).upper()}", "",
                      str(check.get("summary") or ""), "",
                      "```json",
                      json.dumps(check.get("details") or {},
                                 ensure_ascii=False, indent=2),
                      "```", ""]
    lines += ["", "## Metodi agent invocati", "",
              ", ".join(f"`{name}`" for name in
                        (report.get("invoked_methods") or [])) or "—",
              "",
              f"Metodi vietati invocati: "
              f"{report.get('forbidden_invoked') or 'nessuno'}", ""]
    return "\n".join(lines)

class AuditMixin:
    """Mixin per LocalAgent: audit one-click via duck typing.

    Aggiungere all'MRO senza toccare ``__init__``: il runner nasce
    pigramente al primo uso e vive sull'istanza agent.
    """

    def _technical_audit_runner(self) -> AuditRunner:
        runner = getattr(self, "_audit_runner_instance", None)
        if runner is None:
            runner = AuditRunner(self)
            self._audit_runner_instance = runner
        return runner

    def audit_catalog(self) -> dict[str, Any]:
        return self._technical_audit_runner().catalog()

    def audit_start(self, payload: dict[str, Any] | None = None
                    ) -> dict[str, Any]:
        return self._technical_audit_runner().start(payload)

    def audit_status(self, job_id: str = "") -> dict[str, Any]:
        return self._technical_audit_runner().job_status(job_id)

    def audit_cancel(self, job_id: str) -> dict[str, Any]:
        return self._technical_audit_runner().cancel(job_id)

    def audit_report(self, job_id: str = "", fmt: str = "json"
                     ) -> dict[str, Any]:
        return self._technical_audit_runner().report(job_id, fmt)

    def audit_run_sync(self, payload: dict[str, Any] | None = None
                       ) -> dict[str, Any]:
        return self._technical_audit_runner().run_sync(payload)


__all__ = [
    "AUDIT_VERSION", "AUDIT_SCHEMA_VERSION", "CHECK_IDS",
    "AUDIT_ROOT_MAX_ENTRIES", "AUDIT_ROOT_PROBE_SECONDS",
    "FORBIDDEN_AGENT_METHODS", "AuditRunner", "AuditMixin",
    "render_audit_markdown",
]
