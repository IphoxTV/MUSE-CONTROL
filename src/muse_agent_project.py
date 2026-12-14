"""Project commands, search, patch, clipboard and jobs for LocalAgent.

Methods are moved verbatim from LocalAgent; the mixin is not usable
standalone and relies on LocalAgent state initialised in agent.py.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
import base64
import hashlib
import json
import os
import platform
import re
import shutil
import stat as stat_module
import subprocess
import sys
import tempfile
import threading
import time

from muse_agent_files import FilesMixin
from muse_agent_common import (
    APP_VERSION, AgentError, MAX_BODY_BYTES, WorkspaceError,
    _PYTHON_TEST_RUNNER, _clean_powershell_error, _powershell_file_command,
    child_env,
    resolve_tool_executable, git_diagnosis,
)


#: Test Python sincrono: tetto duro sotto i 96 s della batteria v47
#: (oltre, la pagina andava in timeout/cancel ambiguo). Il timeout
#: configurato resta dichiarato in ``configured_timeout_seconds``.
PYTHON_TEST_TIMEOUT_SECONDS = 90.0


class ProjectMixin:
    @staticmethod
    def _project_commands() -> dict[str, list[str]]:
        return {
            "git_status": ["git", "status", "--porcelain=v1", "--branch"],
            "git_diff": ["git", "diff", "--stat"],
            "git_diff_full": ["git", "diff"],
            "pytest": [sys.executable, "-m", "pytest", "-q", "-ra",
                       "--tb=short"],
            "python_tests": [sys.executable, "-c", _PYTHON_TEST_RUNNER],
            "npm_test": ["npm", "test"],
            "npm_build": ["npm", "run", "build"],
            "cargo_test": ["cargo", "test"],
            "dotnet_test": ["dotnet", "test"],
            "job_probe": [sys.executable, "-u", "-c",
                          "import time; [print('probe', i, flush=True) or "
                          "time.sleep(1) for i in range(60)]"],
        }

    @classmethod
    def _tool_preflight(cls, command_id: str,
                        cwd: Path | None = None) -> dict[str, Any]:
        """Preflight strumento PRIMA di partire (batteria v32: pytest
        exit 127 senza diagnosi utile ne' fallback).

        pytest assente in questo Python -> fallback automatico a
        python_tests (unittest, sempre presente), dichiarato in
        ``fallback_from``/``diagnosis``: il codice di uscita e' quello
        dei test eseguiti davvero, mai un 127 muto. Altri tool assenti
        (npm/cargo/dotnet/git): diagnosi con install_hint, niente
        processo avviato alla cieca.
        """
        commands = cls._project_commands()
        command = commands.get(command_id)
        if command is None:
            return {"available": False, "command": None,
                    "executed_command": command_id, "fallback_from": None,
                    "diagnosis": f"comando non consentito: {command_id}",
                    "install_hint": None}
        if command_id == "pytest":
            import importlib.util
            try:
                present = importlib.util.find_spec("pytest") is not None
            except (ImportError, ValueError):
                present = False
            if not present:
                return {
                    "available": False,
                    "command": commands["python_tests"],
                    "executed_command": "python_tests",
                    "fallback_from": "pytest",
                    "diagnosis": (
                        f"pytest non installato in {sys.executable} "
                        "(No module named pytest): eseguiti i test con "
                        "python_tests (unittest) come fallback dichiarato"),
                    "install_hint": f"{sys.executable} -m pip install pytest",
                }
            return {"available": True, "command": command,
                    "executed_command": command_id, "fallback_from": None,
                    "diagnosis": None, "install_hint": None}
        executable = command[0]
        # Risolto assoluto fuori dalla cwd progetto: un npm.cmd/git.exe
        # piantato nel repo non deve diventare lo strumento eseguito.
        resolved = resolve_tool_executable(executable, cwd=cwd) \
            if resolve_tool_executable else shutil.which(executable)
        if executable != sys.executable and resolved is None:
            hints = {"npm": "installa Node.js (include npm)",
                     "cargo": "installa Rust (rustup)",
                     "dotnet": "installa .NET SDK",
                     "git": "installa Git"}
            return {"available": False, "command": None,
                    "executed_command": command_id, "fallback_from": None,
                    "diagnosis": (f"{executable} non trovato nel PATH: "
                                  "comando non avviato"),
                    "install_hint": hints.get(executable)}
        resolved_command = list(command)
        if executable != sys.executable and resolved:
            # Usa il path risolto fuori cwd: nome nudo + cwd progetto
            # su Windows eseguirebbe un npm.exe piantato nel repo.
            resolved_command[0] = str(resolved)
        return {"available": True, "command": resolved_command,
                "executed_command": command_id, "fallback_from": None,
                "diagnosis": None, "install_hint": None,
                "resolved_executable": str(resolved) if resolved else None}

    @staticmethod
    def _project_tool_diagnosis(command_id: str, path: Path,
                                  returncode: int, stdout: str,
                                  stderr: str) -> str | None:
        text = (stdout + "\n" + stderr).lower()
        if command_id.startswith("git_") and returncode != 0:
            if git_diagnosis is not None:
                classified = git_diagnosis(
                    stdout + "\n" + stderr, returncode, str(path))
                return classified["diagnosis"] + (
                    f" [{classified['error_code']}]"
                    if classified["error_code"] != "unknown" else "")
            return f"Git fallito (codice {returncode}): stato non determinato"
        if command_id in {"pytest", "python_tests"} and returncode == 5:
            return ("nessun test raccolto (exit 5): cartella senza "
                    "test eseguibili per questo runner")
        if command_id.startswith("npm_"):
            package = FilesMixin._find_ancestor_file(
                path, "package.json") or (path / "package.json")
            script = "test" if command_id == "npm_test" else "build"
            if not package.is_file():
                return (f"npm disponibile ma package.json assente in "
                        f"{path} e nei 3 genitori: script {script} "
                        "non eseguibile")
            try:
                with package.open("rb") as handle:
                    raw_package = handle.read(1_000_001)
                if len(raw_package) > 1_000_000:
                    return "package.json oltre 1 MB: non letto"
                data = json.loads(raw_package.decode(
                    "utf-8", errors="replace"))
                scripts = data.get("scripts") or {}
            except Exception:
                return "package.json non leggibile/JSON non valido"
            if script not in scripts:
                return f"package.json senza script '{script}'"
            if returncode == 127:
                return (f"script npm '{script}' avviato ma un comando "
                        "interno non e' stato trovato (exit 127): "
                        "dipendenze non installate o binario assente")
        if returncode == 127 and ("not found" in text or
                                  "non riconosciuto" in text or
                                  "no module named" in text):
            return "strumento/comando interno non trovato (exit 127)"
        return None

    @staticmethod
    def _test_counts(stdout: str, stderr: str) -> dict[str, Any]:
        text = stdout + "\n" + stderr
        counts: dict[str, Any] = {}
        matches = list(re.finditer(
            r"python_tests:\s*(\d+) passed,\s*(\d+) failed,"
            r"(?:\s*(\d+) skipped,)?\s*(\d+) ran", text))
        if matches:
            match = matches[-1]  # summary finale, non echi nei test
            counts = {"tests_passed": int(match.group(1)),
                      "tests_failed": int(match.group(2)),
                      "tests_skipped": int(match.group(3) or 0),
                      "tests_ran": int(match.group(4))}
        else:
            passed = re.search(r"(\d+) passed", text)
            failed = re.search(r"(\d+) failed", text)
            if passed or failed:
                counts = {"tests_passed": int(passed.group(1)) if passed else 0,
                          "tests_failed": int(failed.group(1)) if failed else 0}
                counts["tests_ran"] = counts["tests_passed"] + counts["tests_failed"]
        failures = re.findall(r"(?m)^FAIL\s+(.+)$", text)
        if failures:
            counts["failure_labels"] = failures[:50]
        return counts

    @staticmethod
    def _terminal_state(running: bool, cancelled: bool,
                        timed_out: bool, returncode: Any) -> str:
        if running:
            return "running"
        if cancelled:
            return "cancelled"
        if timed_out:
            return "timed_out"
        return "completed" if returncode == 0 else "failed"

    def _effective_command_timeout(self, command_id: str,
                                   executed_command: str = "") -> float:
        configured = float(self._project_command_timeout)
        if command_id in {"pytest", "python_tests"} or \
                executed_command in {"pytest", "python_tests"}:
            return min(configured, PYTHON_TEST_TIMEOUT_SECONDS)
        return configured

    def selftest_status(self, report_dir: str = "") -> dict[str, Any]:
        """Stato self-test leggibile dal backend (report su disco)."""
        service = getattr(self, "workspace_service", None)
        if service is not None and hasattr(service, "selftest_status"):
            return service.selftest_status(
                report_dir or None,
                expected_app_version=APP_VERSION)
        import muse_workspace
        return muse_workspace.selftest_status(
            report_dir or None, expected_app_version=APP_VERSION)

    def run_project_command(self, command_id: str, raw_path: str) -> dict[str, Any]:
        self._require_scripts()
        path, meta = self._project_dir(raw_path)
        if command_id in {"git_status", "git_diff", "git_diff_full"} \
                and self.workspace_service is not None:
            if command_id == "git_status":
                result = self._workspace_call("git_status", str(path))
            else:
                result = self._workspace_call(
                    "git_diff", str(path),
                    full=command_id == "git_diff_full")
            result.update(meta)
            result.setdefault("path", str(path))
            result.setdefault("command", command_id)
            result.setdefault("timed_out", False)
            result.setdefault("cancelled", False)
            result.setdefault("tool_available",
                              result.get("error_code") != "git_missing")
            result.setdefault("diagnosis", result.get("diagnosis")
                              or result.get("summary"))
            result.setdefault("install_hint",
                              "installa Git" if result.get(
                                  "error_code") == "git_missing" else None)
            result.setdefault("project_configured",
                              result.get("is_repository") is True)
            # Contratto run_project_command: returncode/exit_code/
            # success/summary SEMPRE presenti (git_diff early-return
            # li ometteva: violazione contratto v40).
            if result.get("returncode") is None:
                result["returncode"] = (
                    0 if result.get("is_repository") is True
                    and not result.get("error") else
                    127 if result.get("error_code") == "git_missing"
                    else 1)
            result["exit_code"] = result["returncode"]
            result["success"] = bool(
                result.get("is_repository") is True
                and result["returncode"] == 0
                and not result.get("error_code")
                and not result.get("error")
                and result.get("git_complete") is not False)
            if not result.get("summary"):
                result["summary"] = (
                    f"{command_id}: codice {result['returncode']}")
            prefix = "OK" if result["success"] else "FAIL"
            if not str(result["summary"]).startswith(
                    ("OK ·", "FAIL ·")):
                result["summary"] = (
                    f"{prefix} · exit {result['returncode']} · "
                    f"{result['summary']}")
            return result
        if command_id not in self._project_commands():
            raise AgentError(f"Comando progetto non consentito: {command_id}")
        preflight = self._tool_preflight(command_id, cwd=path)
        command = preflight["command"]
        if command is None:
            # Tool assente senza fallback: 127 dichiarato con diagnosi
            # e hint, mai un processo che muore muto.
            diagnosis = str(preflight["diagnosis"] or "")
            hint = preflight.get("install_hint")
            return {
                "command": command_id,
                "executed_command": command_id,
                "fallback_from": None,
                "path": str(path), **meta,
                "returncode": 127, "exit_code": 127, "success": False,
                "summary": "FAIL · " + diagnosis,
                "tool_available": False, "empty_output": False,
                "diagnosis": diagnosis, "install_hint": hint,
                "timed_out": False, "cancelled": False,
                "terminal_state": "not_started",
                "process_terminated": True,
                "timeout_seconds": self._effective_command_timeout(
                    command_id),
                "configured_timeout_seconds":
                    float(self._project_command_timeout),
                "stdout": "", "output": "",
                "stderr": diagnosis + (f". {hint}" if hint else ""),
                "truncated": False, "truncated_reason": "",
                "complete": True,
            }
        project_diagnosis = self._project_tool_diagnosis(
            command_id, path, 0, "", "")
        if project_diagnosis and command_id.startswith("npm_"):
            return {
                "command": command_id,
                "executed_command": command_id,
                "fallback_from": preflight["fallback_from"],
                "path": str(path), **meta,
                "returncode": 2, "exit_code": 2, "success": False,
                "summary": "FAIL · " + project_diagnosis,
                "tool_available": True, "project_configured": False,
                "empty_output": False,
                "diagnosis": project_diagnosis, "install_hint": None,
                "timed_out": False, "cancelled": False,
                "terminal_state": "not_started",
                "process_terminated": True,
                "timeout_seconds": self._effective_command_timeout(
                    command_id, str(preflight["executed_command"])),
                "configured_timeout_seconds":
                    float(self._project_command_timeout),
                "stdout": "", "output": "", "stderr": project_diagnosis,
                "truncated": False, "truncated_reason": "",
                "complete": True,
            }
        run_cwd = path
        if command_id.startswith("npm_"):
            package = self._find_ancestor_file(path, "package.json")
            if package is not None:
                run_cwd = package.parent
                meta = dict(meta)
                meta["project_root"] = str(run_cwd)
        env = child_env({"PYTHONUNBUFFERED": "1",
                             "PYTHONIOENCODING": "utf-8"})
        effective_timeout = self._effective_command_timeout(
            command_id, str(preflight["executed_command"]))
        outcome = self._run_cancellable(
            command, cwd=str(run_cwd),
            timeout=effective_timeout, env=env)
        stdout, stderr = outcome["stdout"], outcome["stderr"]
        returncode = outcome["returncode"]
        empty = not stdout.strip() and not stderr.strip()
        if outcome["timed_out"]:
            summary = (f"{command_id}: timeout dopo "
                       f"{effective_timeout:g} secondi, albero "
                       f"{'terminato e verificato' if outcome.get('process_terminated') else 'NON verificato terminato'}, "
                       "output parziale restituito")
        elif outcome["cancelled"]:
            summary = (f"{command_id}: annullato (codice {returncode}), "
                       f"albero {'terminato e verificato' if outcome.get('process_terminated') else 'NON verificato terminato'}")
        else:
            summary = (f"{command_id}: codice {returncode}"
                       + (" (nessun output)" if empty else ""))
        if returncode != 0 and empty and not outcome["timed_out"]:
            stderr = (f"Comando {command_id} terminato con codice "
                      f"{returncode} senza output. Verifica che lo "
                      "strumento sia installato e che la cartella contenga "
                      "test/progetto validi.")
        outcome_diagnosis = self._project_tool_diagnosis(
            preflight["executed_command"], path, returncode,
            stdout, stderr)
        if outcome_diagnosis:
            summary = outcome_diagnosis
            if not stderr.strip():
                stderr = outcome_diagnosis
        fields = self._output_fields(
            stdout, stderr, outcome.get("stdout_total_chars"),
            outcome.get("stderr_total_chars"))
        if outcome["timed_out"] or outcome["cancelled"]:
            fields["complete"] = False
        if preflight["fallback_from"]:
            summary = (f"{preflight['fallback_from']} non disponibile: "
                       f"fallback {preflight['executed_command']} "
                       f"codice {returncode}")
        counts = self._test_counts(stdout, stderr)
        success = bool(returncode == 0 and not outcome["timed_out"]
                       and not outcome["cancelled"])
        prefix = "OK" if success else "FAIL"
        count_text = ""
        if counts:
            count_text = (f" · {counts.get('tests_failed', 0)} failed / "
                          f"{counts.get('tests_passed', 0)} passed / "
                          f"{counts.get('tests_ran', 0)} ran")
        summary = f"{prefix} · exit {returncode}{count_text} · {summary}"
        return {
            **counts, "success": success,
            "command": command_id,
            "executed_command": preflight["executed_command"],
            "fallback_from": preflight["fallback_from"],
            "tool_available": bool(preflight["available"]),
            "diagnosis": outcome_diagnosis or preflight["diagnosis"],
            "project_configured": not bool(outcome_diagnosis),
            "install_hint": preflight["install_hint"],
            "path": str(path), **meta,
            "returncode": returncode, "exit_code": returncode,
            "summary": summary, "empty_output": empty,
            "timed_out": outcome["timed_out"],
            "cancelled": outcome["cancelled"],
            "terminal_state": outcome.get("terminal_state"),
            "process_terminated": outcome.get("process_terminated"),
            "process_tree_killed": outcome.get("process_tree_killed"),
            "elapsed_seconds": outcome.get("elapsed_seconds"),
            "progress": {
                "running": False,
                "terminal_state": outcome.get("terminal_state"),
                "elapsed_seconds": outcome.get("elapsed_seconds"),
                "timeout_seconds": effective_timeout,
                "progress_percent": min(100.0, round(
                    100.0 * float(outcome.get("elapsed_seconds") or 0.0)
                    / effective_timeout, 1)) if effective_timeout else None,
                "stdout_total_chars": outcome.get("stdout_total_chars"),
                "stderr_total_chars": outcome.get("stderr_total_chars"),
            },
            "timeout_seconds": effective_timeout,
            "configured_timeout_seconds":
                float(self._project_command_timeout),
            "timeout_capped": effective_timeout
                < float(self._project_command_timeout),
            **fields,
        }

    def cancel_command(self) -> dict[str, Any]:
        """Annulla comando lungo/sequenza: mai dietro action_lock.

        v48: ``cancelled`` True solo a terminazione VERIFICATA
        (poll non None entro 5 s dall'uccisione dell'albero). Se il
        processo non muore, lo stato e' esplicito
        ``cancel_requested_unverified`` con ``cancelled=False``:
        niente esito ambiguo tra "annullato" e "forse ancora vivo".
        """
        process = self._current_process
        event = self._sequence_cancel_event
        sequence_cancelled = False
        if event is not None and not event.is_set():
            event.set()
            sequence_cancelled = True
        progress = self.command_progress() \
            if hasattr(self, "command_progress") else {}
        if process is None:
            return {
                "cancelled": sequence_cancelled,
                "cancel_requested": sequence_cancelled,
                "process_cancelled": False,
                "sequence_cancelled": bool(event and event.is_set()),
                "process_terminated": True, "verified": True,
                "terminal_state": "cancelled" if sequence_cancelled
                    else "no_active_command",
                "running": False, "returncode": None, "pid": None,
                "progress": progress,
                "summary": "Sequenza annullata" if sequence_cancelled
                    else "Nessun comando attivo da annullare"}
        if process.poll() is not None:
            return {
                "cancelled": sequence_cancelled,
                "cancel_requested": True,
                "process_cancelled": False,
                "sequence_cancelled": bool(event and event.is_set()),
                "process_terminated": True, "verified": True,
                "terminal_state": "already_finished",
                "running": False, "returncode": process.returncode,
                "pid": process.pid, "progress": progress,
                "summary": "Comando gia terminato prima dell'annullamento"}
        self._cancelled_processes.add(id(process))
        self._kill_process_tree(process)
        terminated = self._wait_process_terminated(process, 5.0)
        if not terminated:
            # Secondo tentativo diretto, poi stato onesto.
            try:
                process.kill()
            except OSError:
                pass
            terminated = self._wait_process_terminated(process, 2.0)
        return {
            "cancelled": bool(terminated),
            "cancel_requested": True,
            "process_cancelled": bool(terminated),
            "sequence_cancelled": bool(event and event.is_set()),
            "process_terminated": terminated,
            "process_tree_killed": terminated,
            "verified": terminated,
            "terminal_state": "cancelled" if terminated
                else "cancel_requested_unverified",
            "running": not terminated,
            "returncode": process.returncode,
            "pid": process.pid, "progress": progress,
            "summary": "Comando annullato: albero terminato e verificato"
                if terminated else
                "Annullamento richiesto ma processo NON verificato "
                "terminato: potrebbe essere ancora in esecuzione"}

    @staticmethod
    def _normalize_omitted_results(
            result: dict[str, Any], *, list_key: str,
            total_key: str = "total",
            unknown_text: str) -> dict[str, Any]:
        """Confine agent v45: omitted int|null, results alias lista.

        Difensivo verso workspace vecchio/mock: omitted dict di
        dettaglio -> omitted_detail (valori int|null, "sconosciuti"
        -> None), omitted_count/text coerenti, results=list alias
        di matches/tree, shown=len(results), total=shown+omitted
        oppure entrambi null se troncata/sconosciuti.
        """
        def _int_or_none(value: Any) -> int | None:
            return value if type(value) is int and value >= 0 else None
        items = result.get(list_key)
        if not isinstance(items, list):
            items = result.get("results")
            items = items if isinstance(items, list) else []
        result[list_key] = items
        result["results"] = items
        shown = len(items)
        result["shown"] = shown
        detail_raw = result.get("omitted_detail")
        if not isinstance(detail_raw, dict):
            detail_raw = result.get("omitted")
        detail = ({str(key): _int_or_none(value)
                   for key, value in detail_raw.items()}
                  if isinstance(detail_raw, dict) else {})
        result["omitted_detail"] = detail
        omitted = _int_or_none(result.get("omitted"))
        if omitted is None and (
                "omitted" not in result
                or isinstance(result.get("omitted"), (dict, str))):
            omitted = _int_or_none(result.get("omitted_count"))
        total = _int_or_none(result.get(total_key))
        if total is None and total_key != "total":
            total = _int_or_none(result.get("total"))
        if omitted is None and total is not None and total >= shown:
            omitted = total - shown
        if omitted is None and not (
                result.get("truncated") is True
                or result.get("complete") is False):
            omitted = 0
        result["omitted"] = omitted
        result["omitted_count"] = omitted
        result["omitted_text"] = (unknown_text if omitted is None
                                  else str(omitted))
        result["total"] = None if omitted is None else shown + omitted
        if total_key != "total":
            result[total_key] = result["total"]
        return result

    def search_text(self, raw_path: str, query: str, *,
                    regex: bool = False, case_sensitive: bool = False,
                    max_seconds: Any = None,
                    max_results: Any = None) -> dict[str, Any]:
        """Ricerca: unica implementazione workspace, schema coerente
        (cap vero, row 1-based o None, totale None se troncata)."""
        if not query:
            raise AgentError("Ricerca vuota")
        root, meta = self._project_dir(raw_path)
        seconds = 5.0
        try:
            if max_seconds is not None:
                seconds = max(0.1, min(8.0, float(max_seconds)))
        except (TypeError, ValueError):
            raise AgentError("search_text max_seconds non valido")
        results_cap = 200
        try:
            if max_results is not None:
                results_cap = max(1, min(500, int(max_results)))
        except (TypeError, ValueError):
            raise AgentError("search_text max_results non valido")
        search_kwargs = {"regex": bool(regex),
                         "case_sensitive": bool(case_sensitive),
                         "max_seconds": seconds,
                         "max_results": results_cap}
        service = getattr(self, "workspace_service", None)
        search_fn = getattr(service, "search", None)
        if search_fn is not None:
            import inspect as _inspect
            try:
                params = _inspect.signature(search_fn).parameters
                if not any(p.kind.name == "VAR_KEYWORD"
                           for p in params.values()):
                    search_kwargs = {k: v for k, v in
                                     search_kwargs.items() if k in params}
            except (TypeError, ValueError):
                pass
        result = self._workspace_call(
            "search", query, path=str(root), **search_kwargs)
        result["scanned"] = result.get("scanned_files", 0)
        result.update(meta)
        result["root"] = str(root)
        result["root_absolute"] = str(root)
        for match in result.get("matches") or []:
            if isinstance(match, dict) and not match.get("path_absolute"):
                match["path_absolute"] = str(root / str(match.get("path") or ""))
        self._normalize_omitted_results(
            result, list_key="matches",
            unknown_text="sconosciuti (ricerca troncata)")
        result["shown_matches"] = result["shown"]
        result["total_matches"] = result["total"]
        result["omitted_matches"] = result["omitted"]
        return result

    def read_many(self, paths: list[Any],
                  base_path: str = "") -> dict[str, Any]:
        raw_paths = [str(item) for item in paths]
        try:
            result = self._workspace_call(
                "read_many", raw_paths, base_path=base_path)
        except TypeError:
            result = self._workspace_call("read_many", raw_paths)
        base_root = (str(result.get("base_path") or "")
                     or (str(self.config.roots[0])
                         if self.config.roots else None))
        result["base_root"] = base_root
        result["resolved_from"] = (
            "base_path" if base_path and result.get("base_path")
            and not result.get("base_path_error")
            else "base_path_error" if result.get("base_path_error")
            else "base_root" if any(
                not Path(p).expanduser().is_absolute()
                for p in raw_paths if p.strip())
            else "absolute")
        files = result.get("files") or result.get("results") or []
        if isinstance(files, list):
            # Niente zip(files, raw_paths): i duplicati rimossi
            # sfasavano attribuzione contenuto/file. path_input
            # viene dal workspace per ogni entry.
            for item in files:
                if not isinstance(item, dict):
                    continue
                raw = str(item.get("path_input") or item.get("path")
                          or "")
                if not item.get("path_absolute") and not item.get("error"):
                    candidate = Path(raw).expanduser()
                    if not candidate.is_absolute() and base_root:
                        candidate = Path(base_root) / candidate
                    item["path_absolute"] = str(candidate)
                elif item.get("error"):
                    item["path_absolute"] = None
                item.setdefault(
                    "resolved_from",
                    "absolute" if Path(raw).expanduser().is_absolute()
                    else result.get("resolved_from") or "base_root")
                item.setdefault("base_root",
                                None if Path(raw).expanduser().is_absolute()
                                else base_root)
        # Contratto v45: results alias files, omitted int.
        if not isinstance(files, list):
            files = []
        result["files"] = files
        result["results"] = files
        result["shown"] = len(files)
        if type(result.get("omitted")) is not int \
                or result["omitted"] < 0:
            total = result.get("total")
            dup = result.get("duplicates_removed")
            result["omitted"] = (
                max(0, total - len(files) - dup)
                if type(total) is int and type(dup) is int else 0)
        return result

    def upload_file(self, raw_path: str, data: bytes) -> dict[str, Any]:
        self._require_write()
        if not str(raw_path or "").strip():
            raise AgentError("Destinazione upload mancante: path vuoto")
        if str(raw_path).strip() in {".", ".."} or \
                str(raw_path).rstrip().endswith(("/", "\\")):
            raise AgentError(
                "Destinazione upload non valida: serve un file, "
                "non una cartella")
        if not isinstance(data, (bytes, bytearray)):
            raise AgentError("Dati upload non validi")
        if len(data) > 50_000_000:
            raise AgentError("File oltre 50 MB", 413)
        path, meta = self._resolve_with_meta(raw_path, write=True)
        if path in self.config.roots or path.is_dir() or \
                (path.exists() and not path.is_file()):
            raise AgentError("Destinazione non è un file")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise AgentError(
                f"Cartella destinazione upload non creabile: {exc}"
            ) from exc
        # Ricontrollo dopo mkdir (symlink scambiato nella catella).
        path = self.resolve_allowed_path(str(path), write=True)
        if path.is_dir() or (path.exists() and not path.is_file()):
            raise AgentError("Destinazione non è un file")
        overwritten = path.exists()
        backup = self._make_backup(path) if overwritten else None
        # Temp esclusivo imprevedibile: il nome fisso
        # ".muse-control-upload" pre-piantar come symlink deviava
        # la scrittura fuori policy.
        fd, temp_name = tempfile.mkstemp(
            prefix=path.name + ".muse-control-upload-",
            dir=str(path.parent))
        temporary = Path(temp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(bytes(data))
                handle.flush()
                os.fsync(handle.fileno())
            temporary.replace(path)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        return {"path": str(path), **meta,
                "destination_absolute": str(path),
                "bytes": len(data),
                "overwritten": overwritten,
                "backup": str(backup) if backup else None,
                "sha256": hashlib.sha256(bytes(data)).hexdigest()}

    def download_file(self, raw_path: str) -> tuple[Path, bytes]:
        if not str(raw_path or "").strip():
            raise AgentError("Percorso download mancante: path vuoto")
        path = self.resolve_allowed_path(raw_path)
        if not path.is_file():
            raise AgentError("Il file non esiste")
        with path.open("rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat_module.S_ISREG(info.st_mode):
                raise AgentError("Il percorso non è un file regolare")
            if info.st_size > 50_000_000:
                raise AgentError("File oltre 50 MB", 413)
            # Cap in lettura: crescita tra stat e read non carica
            # memoria senza tetto.
            data = handle.read(50_000_001)
        if len(data) > 50_000_000:
            raise AgentError("File oltre 50 MB", 413)
        return path, data

    def project_snapshot(self, raw_path: str) -> dict[str, Any]:
        """Snapshot: unica implementazione workspace + alias legacy.

        ``git`` e ``git_status`` sono lo stesso stato strutturato;
        ``scanned`` = file+cartelle visti nella scansione dichiarata.
        """
        root, meta = self._project_dir(raw_path)
        snapshot = self._workspace_call("snapshot", str(root))
        snapshot["scanned"] = int(snapshot.get("files") or 0) + \
            int(snapshot.get("dirs") or 0)
        snapshot["git_status"] = snapshot.get("git") or {}
        snapshot.update(meta)
        snapshot["path"] = str(root)
        snapshot["path_absolute"] = str(root)
        snapshot["paths_relative_to"] = str(root)
        self._normalize_omitted_results(
            snapshot, list_key="tree", total_key="tree_total",
            unknown_text="sconosciuti (scansione troncata)")
        snapshot["tree_shown"] = snapshot["shown"]
        snapshot["tree_total_shown"] = snapshot["shown"]
        return snapshot

    def apply_patch(self, changes: list[Any], test_command: str = "",
                    test_path: str = "") -> dict[str, Any]:
        """Sostituzioni uniche multi-file, NON atomiche ma prevalidate.

        Tutte le sostituzioni sono simulate in memoria prima di scrivere
        (path, esistenza, binario, occorrenza unica anche con più
        cambiamenti sullo stesso file, comando test valido): un errore
        di prevalidazione non scrive nulla. Se una scrittura fallisce a
        metà (race), l'errore riporta ``applied``/``written`` già scritti
        e ``atomic=False`` dichiarato.
        """
        self._require_write()
        if test_command:
            self._require_scripts()
        if not isinstance(changes, list) or not changes:
            raise AgentError("Patch vuota o non valida")
        if len(changes) > 50:
            raise AgentError(
                f"Patch oltre il limite di 50 cambiamenti "
                f"({len(changes)} richiesti)")
        normalized: list[tuple[str, str, str]] = []
        for index, change in enumerate(changes):
            if not isinstance(change, dict):
                raise AgentError(f"Patch non valida al cambiamento {index}")
            raw_path = str(change.get("path", ""))
            old = change.get("old", change.get("old_text"))
            new = change.get("new", change.get("new_text"))
            if not raw_path.strip() or not isinstance(old, str) \
                    or not isinstance(new, str) or not old:
                raise AgentError(
                    f"Patch non valida al cambiamento {index}: "
                    "servono path, old non vuoto e new",
                    details={"atomic": False, "prevalidated": False,
                             "applied": [], "written": [],
                             "failed_index": index})
            normalized.append((raw_path, old, new))
        if test_command and test_command not in {
                "git_status", "git_diff", "git_diff_full", "pytest",
                "python_tests", "npm_test", "npm_build", "cargo_test",
                "dotnet_test"}:
            raise AgentError(
                f"Comando progetto non consentito: {test_command}",
                details={"atomic": False, "prevalidated": False,
                         "applied": [], "written": []})
        if test_command:
            test_root = self.resolve_allowed_path(test_path)
            if not test_root.is_dir():
                raise AgentError("La cartella progetto non esiste")
        if sum(len(old) + len(new) for _p, old, new in normalized) \
                > 2_000_000:
            raise AgentError("Patch oltre il tetto totale di 2 MB", 413)
        # Prevalidazione simulata: nessun file toccato fin qui.
        simulated: dict[str, str] = {}
        simulated_bytes = 0
        # Sha del pre-immagine simulato per cambiamento: la scrittura
        # vera passa da replace_text con expected_sha256 (v48), cosi'
        # una race tra prevalidazione e scrittura non sovrascrive.
        preimage_sha: list[str] = []
        for index, (raw_path, old, new) in enumerate(normalized):
            try:
                path = self.resolve_allowed_path(raw_path, write=True)
                if not path.is_file():
                    raise AgentError("Il file non esiste")
                key = str(path)
                if key not in simulated:
                    with path.open("rb") as handle:
                        data = handle.read(MAX_BODY_BYTES + 1)
                    if len(data) > MAX_BODY_BYTES:
                        raise AgentError(
                            f"File oltre {MAX_BODY_BYTES} byte: patch "
                            "rifiutata senza caricarlo tutto", 413)
                    simulated_bytes += len(data)
                    if simulated_bytes > 2_000_000:
                        raise AgentError(
                            "Patch oltre il tetto totale di 2 MB", 413)
                    if b"\x00" in data:
                        raise AgentError("Il file sembra binario")
                    simulated[key] = data.decode("utf-8", errors="strict")
                occurrences = simulated[key].count(old)
                if occurrences != 1:
                    raise AgentError(
                        f"Sostituzione non univoca: trovate "
                        f"{occurrences} occorrenze", 409)
                caller_sha = changes[index].get("expected_sha256") \
                    if isinstance(changes[index], dict) else None
                if caller_sha:
                    actual_sha = hashlib.sha256(
                        simulated[key].encode("utf-8")).hexdigest()
                    if str(caller_sha).strip().lower() != actual_sha:
                        raise AgentError(
                            "Il file è cambiato dall'ultima lettura: "
                            f"{raw_path}", 409)
                preimage_sha.append(hashlib.sha256(
                    simulated[key].encode("utf-8")).hexdigest())
                simulated[key] = simulated[key].replace(old, new, 1)
            except AgentError as exc:
                raise AgentError(
                    f"Patch rifiutata in prevalidazione "
                    f"(cambiamento {index}, {raw_path}): {exc}",
                    exc.status,
                    details={"atomic": False, "prevalidated": False,
                             "applied": [], "written": [],
                             "failed_index": index,
                             "failed_path": raw_path}) from exc
            except (OSError, UnicodeDecodeError) as exc:
                raise AgentError(
                    f"Patch rifiutata in prevalidazione "
                    f"(cambiamento {index}, {raw_path}): {exc}",
                    400,
                    details={"atomic": False, "prevalidated": False,
                             "applied": [], "written": [],
                             "failed_index": index,
                             "failed_path": raw_path}) from exc
        results: list[dict[str, Any]] = []
        for index, (raw_path, old, new) in enumerate(normalized):
            try:
                written = self.replace_text(
                    raw_path, old, new,
                    expected_sha256=preimage_sha[index])
                if written.get("requires_confirmation") or \
                        not written.get("written"):
                    raise AgentError(
                        "Patch non scritta: conferma/sha richiesto "
                        f"per {raw_path}", 409)
                results.append(written)
            except Exception as exc:
                status = exc.status if isinstance(exc, AgentError) else 500
                raise AgentError(
                    f"Patch interrotta al cambiamento {index} "
                    f"({raw_path}): {exc}. Scritture già applicate: "
                    f"{len(results)} (patch non atomica)",
                    status,
                    details={"atomic": False, "prevalidated": True,
                             "applied": results, "written": results,
                             "written_count": len(results),
                             "failed_index": index,
                             "failed_path": raw_path,
                             "complete": False}) from exc
        output: dict[str, Any] = {
            "changed": results, "applied": results, "written": results,
            "results": results,
            "written_count": len(results),
            "atomic": False,
            "atomicity": "non-atomic sequential, prevalidated",
            "prevalidated": True,
            "total": len(changes),
            "shown": len(results), "omitted": 0, "cap": 50,
            "truncated": False, "truncated_reason": "",
            "complete": True}
        if test_command:
            output["test"] = self.run_project_command(test_command, test_path)
        return output

    def clipboard(self, operation: str, text: str = "") -> dict[str, Any]:
        self._require_clipboard()
        if operation == "set" and len(text) > 100_000:
            raise AgentError(
                "Clipboard oltre il cap dichiarato di 100000 caratteri",
                413)
        if operation not in {"get", "set", "clear"}:
            raise AgentError(f"Operazione clipboard non valida: {operation}")
        if platform.system() == "Windows":
            if operation == "clear":
                completed = subprocess.run(
                    _powershell_file_command(
                        "$ProgressPreference='SilentlyContinue'; "
                     "try { Set-Clipboard -Value $null } catch { "
                     "Set-Clipboard -Value '' }; "
                     "$back=[string](Get-Clipboard -Raw); "
                     "[Console]::Out.Write(([string]::IsNullOrEmpty($back)).ToString().ToLower())", "clipboard-clear"),
                    capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=10, env=child_env(),
                    check=False)
                if completed.returncode != 0:
                    raise AgentError("Clipboard non svuotata: "
                                     + _clean_powershell_error(
                                         completed.stderr.strip()
                                         or completed.stdout.strip()), 500)
                verified = completed.stdout.strip().lower() == "true"
                if not verified:
                    raise AgentError(
                        "Clipboard non vuota dopo clear: readback non vuoto",
                        500)
                return {"operation": "clear", "verified": True,
                        "empty": True, "has_text": False,
                        "total_chars": 0, "shown_chars": 0,
                        "omitted_chars": 0, "cap_chars": 100_000,
                        "truncated": False, "truncated_reason": "",
                        "complete": True, "encoding": "utf-8"}
            if operation == "set":
                env = child_env()
                clipboard_b64 = base64.b64encode(
                    text.encode("utf-8")).decode("ascii")
                completed = subprocess.run(
                    _powershell_file_command(
                        "$ProgressPreference='SilentlyContinue'; "
                     "$b64=[Console]::In.ReadToEnd().Trim(); "
                     "$bytes=[Convert]::FromBase64String($b64); "
                     "$value=[Text.Encoding]::UTF8.GetString($bytes); "
                     "Set-Clipboard -Value $value; "
                     "$back=[string](Get-Clipboard -Raw); "
                     "$ok=($back.TrimEnd([char]13,[char]10) -eq "
                     "$value.TrimEnd([char]13,[char]10)); "
                     "[Console]::Out.Write($ok.ToString().ToLower())", "clipboard-set"),
                    input=clipboard_b64,
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=10, env=env, check=False,
                )
                if completed.returncode != 0:
                    raise AgentError("Clipboard non scritta: "
                                     + _clean_powershell_error(
                                         completed.stderr.strip()
                                         or completed.stdout.strip()), 500)
                verified = completed.stdout.strip().lower() == "true"
                return {"operation": "set",
                        "clipboard_set": len(text),
                        "clipboard_set_chars": len(text),
                        "total_chars": len(text),
                        "shown_chars": len(text), "omitted_chars": 0,
                        "cap_chars": 100_000, "truncated": False,
                        "truncated_reason": "", "complete": True,
                        "verified": verified,
                        "encoding": "utf-8-base64"}
            completed = subprocess.run(
                _powershell_file_command(
                    "$ProgressPreference='SilentlyContinue'; "
                 "$value=[string](Get-Clipboard -Raw); "
                 "[Console]::Out.Write([Convert]::ToBase64String("
                 "[Text.Encoding]::UTF8.GetBytes($value)))", "clipboard-get"),
                capture_output=True, text=True, encoding="ascii",
                errors="replace", timeout=10, check=False,
            )
            if completed.returncode != 0:
                raise AgentError("Clipboard non letta: " + _clean_powershell_error(
                    completed.stderr.strip() or completed.stdout.strip()), 500)
            try:
                text = base64.b64decode(
                    completed.stdout.strip(), validate=True).decode("utf-8")
            except Exception as exc:
                raise AgentError(
                    f"Clipboard non decodificabile UTF-8: {exc}", 500)
            return {"operation": "get",
                    "clipboard": text[:100_000],
                    "has_text": bool(text), "empty": not text,
                    "total_chars": len(text),
                    "shown_chars": min(len(text), 100_000),
                    "omitted_chars": max(0, len(text) - 100_000),
                    "cap_chars": 100_000,
                    "truncated": len(text) > 100_000,
                    "truncated_reason": ("limite 100000 caratteri"
                                         if len(text) > 100_000 else ""),
                    "complete": len(text) <= 100_000,
                    "encoding": "utf-8-base64"}
        # Local test fallback only; Windows uses the real clipboard above.
        if operation == "clear":
            self._clipboard_fallback = ""
            return {"operation": "clear", "verified": True, "empty": True,
                    "has_text": False, "total_chars": 0, "shown_chars": 0,
                    "omitted_chars": 0, "cap_chars": 100_000,
                    "truncated": False, "truncated_reason": "",
                    "complete": True, "encoding": "utf-8"}
        if operation == "set":
            self._clipboard_fallback = text
            return {"operation": "set", "clipboard_set": len(text),
                    "clipboard_set_chars": len(text),
                    "total_chars": len(text), "shown_chars": len(text),
                    "omitted_chars": 0, "cap_chars": 100_000,
                    "truncated": False, "truncated_reason": "",
                    "complete": True, "verified": True,
                    "encoding": "utf-8"}
        text = getattr(self, "_clipboard_fallback", "")
        return {"operation": "get", "clipboard": text,
                "has_text": bool(text), "empty": not text,
                "total_chars": len(text),
                "shown_chars": len(text), "omitted_chars": 0,
                "cap_chars": 100_000, "truncated": False,
                "truncated_reason": "", "complete": True,
                "encoding": "utf-8"}

    def start_job(self, command_id: str, raw_path: str,
                  client_request_id: str = "") -> dict[str, Any]:
        self._require_scripts()
        path, meta = self._project_dir(raw_path)
        allowed = {"pytest", "python_tests", "npm_test", "npm_build",
                   "cargo_test", "dotnet_test", "git_status", "job_probe"}
        if command_id not in allowed:
            raise AgentError("Job non valido")
        # Preflight come run_project_command: pytest assente ->
        # job python_tests dichiarato; tool assente senza fallback ->
        # errore chiaro subito, non un job che muore con exit 127.
        preflight = self._tool_preflight(command_id, cwd=path)
        command = preflight["command"]
        if command is None:
            raise AgentError(
                str(preflight["diagnosis"] or "strumento non disponibile"),
                400, details={"kind": "tool_unavailable",
                              "tool_available": False,
                              "command": command_id,
                              "install_hint": preflight.get("install_hint")})
        executed = str(preflight["executed_command"])
        # v43 dedup retry: stesso client_request_id entro 60 s =
        # stesso job, niente duplicati da doppia tab/retry.
        if client_request_id:
            lock = getattr(self, "_job_request_lock", None)
            if lock is None:
                lock = self._job_request_lock = threading.Lock()
            with lock:
                seen = getattr(self, "_job_request_ids", None)
                if seen is None:
                    seen = self._job_request_ids = {}
                now = time.monotonic()
                for key in [k for k, v in seen.items()
                            if v[0] is not None and now - v[1] > 60]:
                    seen.pop(key, None)
                if client_request_id in seen:
                    cached = seen[client_request_id][0]
                    if cached is not None:
                        dup = dict(cached)
                        dup["deduplicated"] = True
                        # Stato corrente, non snapshot running=True stale.
                        try:
                            cur = self.job_status(str(dup.get("job_id", "")))
                            dup["running"] = bool(cur.get("running"))
                            dup["already_gone"] = bool(
                                cur.get("already_gone"))
                        except Exception:
                            pass
                        return dup
                    raise AgentError(
                        "Avvio job gia in corso per questa richiesta", 409)
                seen[client_request_id] = (None, now)  # riserva atomica
        job_timeout = self._effective_command_timeout(command_id, executed)
        if self.workspace_service is not None:
            try:
                started = self.workspace_service.start_job(
                    command, cwd=str(path), label=executed,
                    timeout=job_timeout)
            except WorkspaceError as exc:
                if client_request_id:
                    getattr(self, "_job_request_ids", {}).pop(
                        client_request_id, None)
                raise AgentError(str(exc), getattr(exc, "status", 400))
            result = {"job_id": started["job_id"], "command": command_id,
                    "executed_command": executed,
                    "fallback_from": preflight["fallback_from"],
                    "tool_available": bool(preflight["available"]),
                    "diagnosis": preflight["diagnosis"],
                    "install_hint": preflight["install_hint"],
                    "running": True, "path": str(path), **meta,
                    "terminal_state": "running",
                    "timeout_seconds": started.get(
                        "timeout_seconds", job_timeout),
                    "configured_timeout_seconds":
                        float(self._project_command_timeout),
                    "timeout_capped": job_timeout
                        < float(self._project_command_timeout),
                    "stdout_offset": 0, "stderr_offset": 0,
                    "stdout_next_offset": 0, "stderr_next_offset": 0,
                    "complete": False}
            if client_request_id:
                self._job_request_ids[client_request_id] = (
                    dict(result), time.monotonic())
            return result
        # Fallback senza workspace: stessi limiti del JobManager
        # (concorrenza, timeout, coda cappata a chunk: una riga senza
        # newline non deve caricare memoria senza tetto).
        # Lock su check+counter+inserimento: start concorrenti
        # ottenevano lo stesso id e si sovrascrivevano (v38).
        jobs_lock = getattr(self, "_jobs_lock", None)
        if jobs_lock is None:
            jobs_lock = self._jobs_lock = threading.Lock()
        with jobs_lock:
            running = sum(1 for item in self._jobs.values()
                          if item.get("returncode") is None)
            if running >= 4:
                raise AgentError(
                    f"Troppi job attivi ({running}/4)", 429)
            finished_ids = [key for key, item in self._jobs.items()
                            if item.get("returncode") is not None]
            for key in finished_ids[:max(0, len(self._jobs) - 50)]:
                self._jobs.pop(key, None)
            self._job_counter += 1
            job_id = (f"job-{getattr(self, '_job_boot_id', 'boot')}-"
                      f"{self._job_counter}")
            # Placeholder riservato sotto lock: id unico anche se
            # Popen sotto e' lento/fallisce.
            self._jobs[job_id] = {
                "id": job_id, "command": executed, "path": str(path),
                "process": None, "returncode": None,
                "cancelled": False, "timed_out": False,
                "timeout_seconds": job_timeout,
                "started_monotonic": time.monotonic(),
                "stdout_text": "", "stdout_total": 0,
                "stderr_text": "", "stderr_total": 0,
                "lock": threading.Lock(), "starting": True}
        popen_kwargs: dict[str, Any] = {}
        if platform.system() == "Windows":
            popen_kwargs["creationflags"] = \
                subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True
        try:
            process = subprocess.Popen(
                command, cwd=str(path), stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                env=child_env({"PYTHONUNBUFFERED": "1"}), **popen_kwargs)
        except Exception:
            with jobs_lock:
                self._jobs.pop(job_id, None)
            raise
        job = self._jobs[job_id]
        job["process"] = process
        job.pop("starting", None)
        if job.get("cancelled"):
            self._kill_process_tree(process)

        def collect(stream: Any, prefix: str) -> None:
            import codecs
            if stream is None:
                return
            decoder = codecs.getincrementaldecoder("utf-8")("replace")
            try:
                while True:
                    raw = stream.read1(65_536) \
                        if hasattr(stream, "read1") else stream.read(65_536)
                    if not raw:
                        break
                    text = decoder.decode(raw)
                    with job["lock"]:
                        job[prefix + "_total"] += len(text)
                        job[prefix + "_text"] = (
                            job[prefix + "_text"] + text)[-200_000:]
            except (OSError, ValueError):
                pass
            finally:
                try:
                    stream.close()
                except Exception:
                    pass

        def finish() -> None:
            try:
                job["returncode"] = process.wait(timeout=job_timeout)
            except subprocess.TimeoutExpired:
                if not job.get("cancelled"):
                    job["timed_out"] = True
                self._kill_process_tree(process)
                job["returncode"] = process.wait()

        threading.Thread(target=collect, args=(process.stdout, "stdout"),
                         daemon=True).start()
        threading.Thread(target=collect, args=(process.stderr, "stderr"),
                         daemon=True).start()
        threading.Thread(target=finish, daemon=True).start()
        result = {"job_id": job_id, "command": command_id,
                "executed_command": executed,
                "fallback_from": preflight["fallback_from"],
                "tool_available": bool(preflight["available"]),
                "diagnosis": preflight["diagnosis"],
                "install_hint": preflight["install_hint"],
                "running": True, "path": str(path), **meta,
                "terminal_state": "running",
                "timeout_seconds": job_timeout,
                "configured_timeout_seconds":
                    float(self._project_command_timeout),
                "timeout_capped": job_timeout
                    < float(self._project_command_timeout),
                "stdout_offset": 0, "stderr_offset": 0,
                "stdout_next_offset": 0, "stderr_next_offset": 0,
                "complete": False, "fallback": True}
        if client_request_id:
            self._job_request_ids[client_request_id] = (
                dict(result), time.monotonic())
        return result

    def list_jobs(self) -> dict[str, Any]:
        if self.workspace_service is not None:
            try:
                return self.workspace_service.list_jobs()
            except WorkspaceError as exc:
                raise AgentError(str(exc), getattr(exc, "status", 400))
        jobs = [{"job_id": key, "label": item.get("command", ""),
                 "running": item.get("returncode") is None,
                 "returncode": item.get("returncode"),
                 "timed_out": item.get("timed_out", False),
                 "cancelled": item.get("cancelled", False),
                 "terminal_state": self._terminal_state(
                     item.get("returncode") is None,
                     bool(item.get("cancelled")),
                     bool(item.get("timed_out")),
                     item.get("returncode")),
                 "timeout_seconds": item.get("timeout_seconds")}
                for key, item in self._jobs.items()]
        return {"total": len(jobs), "shown": len(jobs), "omitted": 0,
                "truncated": False, "truncated_reason": "",
                "complete": True, "jobs": jobs}

    def job_status(self, job_id: str, offset: int = 0,
                   stdout_offset: int | None = None,
                   stderr_offset: int | None = None) -> dict[str, Any]:
        """Offset separati per stream; ``complete`` solo a job finito.

        ``offset`` legacy resta come default per entrambi, ma la
        risposta dichiara ``stdout_offset``/``stderr_offset`` usati e
        ``stdout_next_offset``/``stderr_next_offset`` da riusare.
        """
        def clean_offset(value: Any) -> int:
            try:
                number = int(value)
            except (TypeError, ValueError):
                raise AgentError("Offset job non valido")
            return max(0, min(number, 10**15))
        out_offset = clean_offset(
            offset if stdout_offset is None else stdout_offset)
        err_offset = clean_offset(
            offset if stderr_offset is None else stderr_offset)
        if self.workspace_service is not None:
            try:
                status = self.workspace_service.job_status(
                    job_id, stdout_offset=out_offset,
                    stderr_offset=err_offset)
            except WorkspaceError as exc:
                raise AgentError(str(exc), getattr(exc, "status", 400))
            stdout = str(status.get("stdout") or "")
            stderr = str(status.get("stderr") or "")
            stdout_next = int(status.get("stdout_next_offset") or 0)
            stderr_next = int(status.get("stderr_next_offset") or 0)
            stdout_dropped = max(
                0, stdout_next - out_offset - len(stdout))
            stderr_dropped = max(
                0, stderr_next - err_offset - len(stderr))
            dropped = stdout_dropped + stderr_dropped
            running = bool(status.get("running"))
            counts = ({} if running else
                      self._test_counts(stdout, stderr))
            return {**counts,
                "job_id": job_id, "command": status.get("label", ""),
                "running": running,
                "returncode": status.get("returncode"),
                "exit_code": status.get("returncode"),
                "cancelled": status.get("cancelled", False),
                "timed_out": status.get("timed_out", False),
                "terminal_state": status.get("terminal_state") or
                    self._terminal_state(
                        running, bool(status.get("cancelled")),
                        bool(status.get("timed_out")),
                        status.get("returncode")),
                "process_terminated": status.get(
                    "process_terminated", not running),
                "elapsed_seconds": status.get("elapsed_seconds"),
                "timeout_seconds": status.get("timeout_seconds"),
                "progress": status.get("progress"),
                "stdout": stdout, "stderr": stderr,
                "output": stdout + stderr,
                "stdout_offset": out_offset,
                "stderr_offset": err_offset,
                "stdout_next_offset": stdout_next,
                "stderr_next_offset": stderr_next,
                "next_stdout_offset": stdout_next,
                "next_stderr_offset": stderr_next,
                "offset": max(stdout_next, stderr_next),
                "stdout_dropped_chars": stdout_dropped,
                "stderr_dropped_chars": stderr_dropped,
                "dropped_chars": dropped,
                "truncated": dropped > 0,
                "truncated_reason": (
                    "output job oltre il buffer: caratteri più vecchi "
                    "persi e dichiarati in dropped_chars"
                    if dropped else ""),
                "complete": bool(not running and dropped == 0
                                 and status.get("returncode") is not None),
                "incomplete_reason": ("job in esecuzione" if running
                                      else ""),
            }
        job = self._jobs.get(job_id)
        if not job:
            return {"job_id": job_id, "cancelled": False,
                    "already_gone": True, "running": False,
                    "terminal_state": "not_found",
                    "process_terminated": True,
                    "success": True,
                    "summary": f"Job {job_id} gia assente"}
        with job["lock"]:
            streams: dict[str, Any] = {}
            for prefix, used_offset in (("stdout", out_offset),
                                        ("stderr", err_offset)):
                text = str(job[prefix + "_text"])
                total = int(job[prefix + "_total"])
                base = total - len(text)
                start = max(used_offset, base)
                streams[prefix] = text[start - base:]
                streams[prefix + "_next"] = total
                streams[prefix + "_dropped"] = max(0, base - used_offset)
                streams[prefix + "_total"] = total
        dropped = streams["stdout_dropped"] + streams["stderr_dropped"]
        running = job["returncode"] is None
        elapsed = round(time.monotonic()
                        - float(job.get("started_monotonic")
                                or time.monotonic()), 3)
        timeout_seconds = job.get("timeout_seconds")
        return {
            "job_id": job_id, "command": job["command"],
            "running": running,
            "returncode": job["returncode"],
            "exit_code": job["returncode"],
            "cancelled": bool(job.get("cancelled")),
            "timed_out": bool(job.get("timed_out")), "fallback": True,
            "terminal_state": self._terminal_state(
                running, bool(job.get("cancelled")),
                bool(job.get("timed_out")), job["returncode"]),
            "process_terminated": not running,
            "elapsed_seconds": elapsed,
            "timeout_seconds": timeout_seconds,
            "progress": {
                "running": running, "elapsed_seconds": elapsed,
                "timeout_seconds": timeout_seconds,
                "progress_percent": min(100.0, round(
                    100.0 * elapsed / float(timeout_seconds), 1))
                    if timeout_seconds else None},
            "stdout": streams["stdout"], "stderr": streams["stderr"],
            "output": streams["stdout"] + streams["stderr"],
            "stdout_offset": out_offset, "stderr_offset": err_offset,
            "stdout_next_offset": streams["stdout_next"],
            "stderr_next_offset": streams["stderr_next"],
            "next_stdout_offset": streams["stdout_next"],
            "next_stderr_offset": streams["stderr_next"],
            "offset": max(streams["stdout_next"],
                          streams["stderr_next"]),
            "stdout_total_chars": streams["stdout_total"],
            "stderr_total_chars": streams["stderr_total"],
            "total_chars": streams["stdout_total"]
            + streams["stderr_total"],
            "shown_chars": len(streams["stdout"]) + len(streams["stderr"]),
            "stdout_dropped_chars": streams["stdout_dropped"],
            "stderr_dropped_chars": streams["stderr_dropped"],
            "dropped_chars": dropped,
            "truncated": dropped > 0,
            "truncated_reason": (
                "output job oltre il buffer fallback: caratteri più "
                "vecchi persi e dichiarati in dropped_chars"
                if dropped else ""),
            "complete": bool(not running and dropped == 0),
            "incomplete_reason": "job in esecuzione" if running else "",
        }

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        if self.workspace_service is not None:
            try:
                return self.workspace_service.cancel_job(job_id)
            except WorkspaceError as exc:
                raise AgentError(str(exc), getattr(exc, "status", 400))
        job = self._jobs.get(job_id)
        if not job:
            raise AgentError("Job non trovato", 404)
        process = job.get("process")
        if process is None:
            job["cancelled"] = True
            return {"job_id": job_id, "cancelled": False,
                    "cancel_requested": True,
                    "running": True, "complete": False,
                    "starting": True, "success": False,
                    "terminal_state": "cancel_requested_unverified",
                    "process_terminated": False, "verified": False,
                    "summary": f"Job {job_id}: annullamento richiesto "
                               "in avvio, terminazione non ancora "
                               "verificata"}
        if process.poll() is None:
            job["cancelled"] = True
            self._kill_process_tree(process)
            terminated = self._wait_process_terminated(process, 5.0)
            return {"job_id": job_id, "cancelled": terminated,
                    "cancel_requested": True,
                    "running": not terminated, "complete": terminated,
                    "success": terminated,
                    "terminal_state": "cancelled" if terminated
                        else "cancel_requested_unverified",
                    "process_terminated": terminated,
                    "process_tree_killed": terminated,
                    "verified": terminated,
                    "returncode": process.returncode,
                    "exit_code": process.returncode,
                    "summary": f"Job {job_id} annullato: albero "
                               "terminato e verificato" if terminated
                        else f"Job {job_id}: annullamento richiesto ma "
                             "processo NON verificato terminato"}
        return {"job_id": job_id, "cancelled": False,
                "already_gone": True, "running": False,
                "terminal_state": "already_finished",
                "process_terminated": True, "verified": True,
                "success": True,
                "summary": f"Job {job_id} gia terminato",
                "returncode": job["returncode"],
                "exit_code": job["returncode"]}

    def _workspace_call(self, method: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        if self.workspace_service is None:
            raise AgentError("Modulo workspace assente", 500)
        try:
            result = getattr(self.workspace_service, method)(*args, **kwargs)
        except WorkspaceError as exc:
            err = AgentError(str(exc), getattr(exc, "status", 400))
            err.code = getattr(exc, "code", None)  # type: ignore[attr-defined]
            raise err
        return result if isinstance(result, dict) else {"result": result}
