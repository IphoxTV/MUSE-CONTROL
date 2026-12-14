"""File, Git, script and project-command behaviour for LocalAgent.

Methods are moved verbatim from LocalAgent; the mixin is not usable
standalone and relies on LocalAgent state initialised in agent.py.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
import hashlib
import heapq
import hmac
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

from muse_agent_common import (
    AgentError, MAX_BODY_BYTES, MAX_OUTPUT_CHARS,
    MAX_TEXT_BYTES, _clean_powershell_error, _powershell_file_command,
    child_env, is_protected_write_path, parse_git_status_porcelain,
    path_policy, registry_reason_in_file, registry_touch_detected,
    resolve_tool_executable, git_diagnosis, powershell_executable,
)


class FilesMixin:
    # File / project actions
    # ------------------------------------------------------------------
    @staticmethod
    def _decode_text_bytes(
            data: bytes, *, allow_lossy_utf8: bool = False,
            truncated: bool = False) -> tuple[str, str, bool] | None:
        """(testo, encoding, lossy) o None se binario vero.

        Gemello di muse_workspace.decode_text_bytes (moduli caricati
        opzionalmente, niente import diretto): desktop.ini UTF-16LE
        con BOM FF FE o senza BOM (NUL a parita' dominante) e' testo,
        non binario; NUL sparsi/controlli decodificati restano None.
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
                    text = raw[:-2].decode(encoding, errors="strict")
                    dropped = True
                except UnicodeDecodeError:
                    return None
            if "\x00" in text:
                return None
            controls = sum(1 for char in text
                           if ord(char) < 32
                           and char not in "\t\r\n")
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
                        return (cut.decode("utf-8", errors="strict"),
                                codec, True)
                    except UnicodeDecodeError:
                        continue
            if not allow_lossy_utf8:
                raise
            return (payload.decode("utf-8", errors="replace"),
                    codec, True)

    @staticmethod
    def _newline_fields(text: str) -> dict[str, Any]:
        crlf = text.count("\r\n"); rest = text.replace("\r\n", "")
        lf = rest.count("\n"); cr = rest.count("\r")
        kinds = [n for n, c in (("crlf", crlf), ("lf", lf), ("cr", cr)) if c]
        return {"newline_style": kinds[0] if len(kinds) == 1
                else "mixed" if kinds else "none",
                "newline_crlf": crlf, "newline_lf": lf, "newline_cr": cr}

    @staticmethod
    def _expand_path_env(text: str) -> str:
        """Espansione %VAR%/$VAR come muse_workspace.resolve.

        Prima agent e workspace divergevano: "%USERPROFILE%\\file"
        veniva espanso dalla ricerca ma trattato come nome letterale
        da read/write. Variabile non definita = rifiuto, mai letterale.
        """
        def expand_percent(match: re.Match) -> str:
            name = match.group(1)
            if name not in os.environ:
                raise AgentError(
                    f"Variabile d'ambiente non definita nel percorso: "
                    f"%{name}%")
            return os.environ[name]
        expanded = re.sub(r"%([A-Za-z_][A-Za-z0-9_]*)%",
                          expand_percent, text)
        def expand_dollar(match: re.Match) -> str:
            name = match.group(2) or match.group(3)
            if name not in os.environ:
                raise AgentError(
                    f"Variabile d'ambiente non definita nel percorso: "
                    f"${name}")
            return match.group(1) + os.environ[name]
        return re.sub(
            r"(^|[\\/])\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|"
            r"([A-Za-z_][A-Za-z0-9_]*))(?=[\\/]|$)",
            expand_dollar, expanded)

    def _path_meta(self, raw_path: str, resolved: Path) -> dict[str, Any]:
        """Dichiarazione risoluzione relativi (PC intero, base esplicita)."""
        raw = str(raw_path or "")
        stripped = raw.strip()
        try:
            expanded_text = self._expand_path_env(stripped)
        except AgentError:
            expanded_text = stripped
        expanded = Path(expanded_text).expanduser() \
            if stripped else Path(raw)
        windows_absolute = bool(
            re.match(r"^[A-Za-z]:[\\/]", expanded_text)
            or expanded_text.startswith("\\\\"))
        is_relative = bool(stripped) and not expanded.is_absolute() \
            and not windows_absolute
        base_root = str(self._declared_base()) \
            if self.config.roots else None
        if stripped.startswith("~"):
            resolved_from = "home_expansion"
        elif expanded_text != stripped and not is_relative:
            resolved_from = "env_expansion"
        elif is_relative:
            resolved_from = "base_root"
        else:
            resolved_from = "absolute"
        return {"path_input": raw,
                "path_absolute": str(resolved),
                "resolved_from": resolved_from,
                "base_root": base_root if is_relative else None,
                "is_relative_input": is_relative}

    def _declared_base(self) -> Path:
        """Base dichiarata dei relativi: prima root config, mai la
        cwd implicita del processo server (batteria v44: script con
        cwd relativo falliva a seconda di dove girava il server)."""
        roots = getattr(self.config, "roots", None) or []
        return Path(roots[0]).expanduser().resolve() if roots \
            else Path.home().resolve()

    def _absolute_declared(self, raw: str | Path) -> Path:
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = self._declared_base() / candidate
        return candidate.resolve()

    def _resolve_with_meta(
            self, raw_path: str,
            write: bool = False) -> tuple[Path, dict[str, Any]]:
        path = self.resolve_allowed_path(raw_path, write=write)
        return path, self._path_meta(raw_path, path)

    def resolve_allowed_path(self, raw_path: str,
                             write: bool = False) -> Path:
        if not str(raw_path or "").strip():
            raise AgentError("Percorso mancante")
        raw_text = str(raw_path).strip()
        if "\x00" in raw_text:
            raise AgentError("Percorso con carattere NUL")
        if re.match(r"^[A-Za-z]:(?![\\/])", raw_text):
            raise AgentError(
                f"Percorso drive-relative ambiguo rifiutato: {raw_text} "
                "(usa la forma assoluta C:\\...)")
        if re.match(r"^\\(?![\\?])", raw_text):
            raise AgentError(
                f"Percorso root-relative ambiguo rifiutato: {raw_text} "
                "(indica il drive, es. C:\\...)")
        expanded_text = self._expand_path_env(raw_text)
        candidate = Path(expanded_text).expanduser()
        if not candidate.is_absolute():
            candidate = self._declared_base() / candidate
        candidate = candidate.resolve()
        if write and path_policy is not None:
            # Anche il percorso Windows grezzo (C:\Windows\System32)
            # è bloccato, non solo quello risolto sull'host corrente.
            for raw in (raw_path, expanded_text, candidate):
                policy = path_policy(raw, "write")
                if not policy["allowed"]:
                    reason = policy["reason"]
                    if "lettura consentita" not in reason.lower():
                        reason += " (lettura consentita)"
                    raise AgentError(reason, 403)
        if write and is_protected_write_path(candidate):
            raise AgentError(
                "Scrittura bloccata in cartella di sistema protetta: "
                f"{candidate} (lettura consentita)", 403)
        for root in self.config.roots:
            try:
                candidate.relative_to(root)
                return candidate
            except ValueError:
                continue
        raise AgentError(
            "Percorso fuori dalle cartelle consentite: "
            + ", ".join(str(root) for root in self.config.roots),
            403,
        )

    def list_dir(self, raw_path: str) -> dict[str, Any]:
        """Elenco con cap vero e totali coerenti.

        ``omitted_cap`` = voci mai tentate per il cap (solo queste sono
        troncamento); ``errors`` = stat fallite (incompletezza, non
        troncamento); ``omitted`` legacy = omitted_cap + errors.
        """
        path, meta = self._resolve_with_meta(raw_path)
        if not path.is_dir():
            raise AgentError("La cartella non esiste")
        cap = 500
        entries: list[dict[str, Any]] = []
        total = 0
        errors = 0
        attempted = 0
        error_names: list[str] = []
        # nsmallest sul cap: una cartella enorme (WinSxS) non viene
        # materializzata e stat-ata tutta per mostrarne 500; lo stat
        # vero si fa solo sulle voci tentate.
        def scan():
            nonlocal total
            with os.scandir(path) as scanner:
                for entry in scanner:
                    total += 1
                    try:
                        is_dir = entry.is_dir()
                    except OSError:
                        is_dir = False
                    yield (not is_dir, entry.name.lower(), entry)
        try:
            selected = heapq.nsmallest(cap, scan(),
                                       key=lambda item: item[:2])
        except OSError as exc:
            raise AgentError(f"Cartella non leggibile: {exc}") from exc
        for _not_dir, _name, entry in selected:
            attempted += 1
            try:
                stat = entry.stat()
                is_dir = entry.is_dir()
                entries.append({
                    "name": entry.name,
                    "path": entry.path,
                    "path_absolute": entry.path,
                    "type": "directory" if is_dir else "file",
                    "size": stat.st_size if entry.is_file() else None,
                })
            except OSError:
                errors += 1
                if len(error_names) < 20:
                    error_names.append(entry.name)
                continue
        shown = len(entries)
        omitted_cap = total - attempted
        omitted = total - shown
        truncated = omitted_cap > 0
        return {"path": str(path), **meta, "entries": entries,
                "total": total, "shown": shown, "omitted": omitted,
                "omitted_cap": omitted_cap,
                "omitted_errors": errors,
                "cap": cap, "errors": errors,
                "error_names": error_names,
                "complete": not truncated and errors == 0,
                "truncated": truncated,
                "truncated_reason": (f"limite {cap} voci" if truncated
                                     else ""),
                "incomplete_reason": (
                    f"{errors} voci non leggibili (stat)" if errors
                    else "")}

    def read_text(self, raw_path: str) -> dict[str, Any]:
        path, meta = self._resolve_with_meta(raw_path)
        if path.is_dir():
            readme = path / "README.md"
            hint = f" (es. {readme})" if readme.is_file() else ""
            raise AgentError(
                f"È una cartella: Leggi file richiede un file{hint}")
        if not path.is_file():
            raise AgentError(f"Il file non esiste: {path}")
        # Un solo passaggio streaming: prefisso mostrato, totale e
        # sha256 dello STESSO contenuto. Prima sha era un secondo
        # read_bytes() integrale: file enormi in memoria e, se il
        # file cambiava tra le due letture, sha di una versione mai
        # mostrata che poi autorizzava la sovrascrittura in editor.
        digest = hashlib.sha256()
        prefix = bytearray()
        total_bytes = 0
        with path.open("rb") as handle:
            if not stat_module.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise AgentError("Il percorso non è un file regolare")
            while True:
                chunk = handle.read(1 << 20)
                if not chunk:
                    break
                total_bytes += len(chunk)
                digest.update(chunk)
                if len(prefix) <= MAX_TEXT_BYTES:
                    prefix.extend(
                        chunk[:MAX_TEXT_BYTES + 1 - len(prefix)])
        data = bytes(prefix)
        shown_bytes = min(len(data), MAX_TEXT_BYTES)
        truncated = total_bytes > MAX_TEXT_BYTES
        # desktop.ini UTF-16 (BOM FF FE o NUL euristici) e' testo;
        # binario vero resta rifiutato. UTF-8 invalido: replace
        # dichiarato lossy (salvare corromperebbe i byte).
        decoded = self._decode_text_bytes(
            data[:MAX_TEXT_BYTES], allow_lossy_utf8=True,
            truncated=truncated)
        if decoded is None:
            raise AgentError("Il file sembra binario")
        text, encoding, lossy_decode = decoded
        return {
            "path": str(path), **meta,
            "text": text,
            # Non UTF-8: l'editor scrive UTF-8, salvare convertirebbe
            # in silenzio (desktop.ini) -> non editabile, dichiarato.
            "editable": bool(not truncated and not lossy_decode
                             and encoding == "utf-8"),
            "lossy_decode": lossy_decode,
            "encoding": encoding,
            **self._newline_fields(text),
            "sha256_scope": "full-file",
            "total_bytes": total_bytes, "shown_bytes": shown_bytes,
            "omitted_bytes": max(0, total_bytes - shown_bytes),
            "total_chars": None if truncated else len(text),
            "shown_chars": len(text), "cap_bytes": MAX_TEXT_BYTES,
            "complete": not truncated,
            "truncated": truncated,
            "truncated_reason": (f"limite {MAX_TEXT_BYTES} byte"
                                 if truncated else ""),
            "sha256": digest.hexdigest(),
        }

    @staticmethod
    def _hash_file_stream(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _make_backup(self, path: Path) -> Path:
        """Backup streaming esclusivo, mai read_bytes integrale."""
        while True:
            backup_path = self._unique_backup_path(path)
            try:
                with backup_path.open("xb") as dst, \
                        path.open("rb") as src:
                    shutil.copyfileobj(src, dst, 1 << 20)
                return backup_path
            except FileExistsError:
                continue

    @staticmethod
    def _unique_backup_path(path: Path) -> Path:
        """Backup mai in sovrascrittura: timestamp + contatore se serve
        (due salvataggi nello stesso secondo non si cancellano)."""
        stamp = time.strftime("%Y%m%d-%H%M%S")
        candidate = path.with_name(path.name + f".muse-control-backup-{stamp}")
        counter = 2
        while candidate.exists():
            candidate = path.with_name(
                path.name + f".muse-control-backup-{stamp}-{counter}")
            counter += 1
        return candidate

    def _require_write(self) -> None:
        if not self.config.enable_write:
            raise AgentError(
                "File writing disabled. Restart with --enable-write.",
                403,
            )

    @staticmethod
    def _write_confirmation_token(path: Path, current_sha256: str,
                                  proposed_sha256: str) -> str:
        """Token di conferma legato a percorso+sha corrente+contenuto.

        Se nel frattempo cambia il file o il contenuto proposto, il
        token non vale piu': la conferma non e' un via libera generico.
        """
        payload = "\0".join((str(path), current_sha256, proposed_sha256))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _missing_sha_warning(self, path: Path, meta: dict[str, Any],
                             current_sha256: str,
                             proposed_sha256: str,
                             proposed_bytes: int) -> dict[str, Any]:
        token = self._write_confirmation_token(
            path, current_sha256, proposed_sha256)
        warning = {
            "code": "missing_expected_sha256",
            "message": (
                "Salvataggio NON eseguito: file esistente senza "
                "expected_sha256. Rileggi il file oppure conferma "
                "esattamente questo contenuto con confirmation_token "
                "(o expected_sha256=current_sha256)."),
            "path": str(path),
            "current_sha256": current_sha256,
            "proposed_sha256": proposed_sha256,
            "confirmation_token": token,
        }
        return {
            "path": str(path), **meta,
            "success": False, "written": False,
            "requires_confirmation": True,
            "warning": warning, "warnings": [warning],
            "warning_code": warning["code"],
            "current_sha256": current_sha256,
            "proposed_sha256": proposed_sha256,
            "confirmation_token": token,
            "confirm_with": {
                "expected_sha256": current_sha256,
                "confirmation_token": token,
            },
            # sha256 None di proposito: un valore qui farebbe credere
            # alla pagina che il salvataggio sia avvenuto.
            "sha256": None, "sha256_scope": "full-file",
            "bytes": proposed_bytes, "backup": None,
            "complete": False,
            "incomplete_reason": "conferma richiesta: niente scritto",
            "summary": "FAIL · salvataggio non eseguito: "
                       "expected_sha256 mancante, conferma richiesta",
        }

    def write_text(
        self,
        raw_path: str,
        text: str,
        expected_sha256: str | None = None,
        create_parent: bool = False,
        confirmation_token: str | None = None,
    ) -> dict[str, Any]:
        self._require_write()
        if not isinstance(text, str):
            raise AgentError("Testo da scrivere non valido")
        data_bytes = text.encode("utf-8")
        if len(data_bytes) > MAX_BODY_BYTES:
            raise AgentError("File troppo grande per una singola scrittura")
        expected = None
        if expected_sha256:
            expected = str(expected_sha256).strip().lower()
            if not re.fullmatch(r"[0-9a-f]{64}", expected):
                raise AgentError("expected_sha256 non valido")
        path, meta = self._resolve_with_meta(raw_path, write=True)
        if path.exists() and not path.is_file():
            raise AgentError("Il percorso esiste e non è un file")
        proposed_sha256 = hashlib.sha256(data_bytes).hexdigest()
        existed_at_start = path.is_file()
        if existed_at_start and expected is None:
            # v48: sovrascrivere un file esistente senza sha non e'
            # piu' silenzioso. Senza conferma legata a questo esatto
            # contenuto non si scrive nulla (niente backup, niente temp).
            current_sha256 = self._hash_file_stream(path)
            token = str(confirmation_token or "").strip().lower()
            if token and hmac.compare_digest(
                    token, self._write_confirmation_token(
                        path, current_sha256, proposed_sha256)):
                expected = current_sha256
            else:
                return self._missing_sha_warning(
                    path, meta, current_sha256, proposed_sha256,
                    len(data_bytes))

        def check_expected() -> None:
            if expected is None:
                # Creazione nuova: se il file compare in race, non
                # diventa una sovrascrittura senza sha.
                if not existed_at_start and path.exists():
                    raise AgentError(
                        "Il file è stato creato nel frattempo: "
                        "ricaricalo prima di salvare", 409)
                return
            current = self._hash_file_stream(path) if path.exists() else ""
            if not hmac.compare_digest(current, expected):
                raise AgentError(
                    "Il file è cambiato dall'ultima lettura: "
                    "ricaricalo prima di salvare", 409)

        check_expected()
        try:
            if create_parent:
                path.parent.mkdir(parents=True, exist_ok=True)
            elif not path.parent.is_dir():
                raise AgentError("La cartella di destinazione non esiste")
        except OSError as exc:
            raise AgentError(
                f"Cartella di destinazione non creabile: {exc}") from exc
        # Dopo mkdir ricontrolla la destinazione vera: un symlink
        # scambiato nella catella non deve deviare la scrittura in
        # una cartella di sistema o fuori dalle root.
        rechecked = self.resolve_allowed_path(str(path), write=True)
        if rechecked != path:
            path = rechecked
            check_expected()
        backup_path = self._make_backup(path) if path.exists() else None
        # Temp esclusivo imprevedibile nella stessa cartella: il nome
        # fisso ".muse-control-tmp" pre-piantar come symlink faceva
        # scrivere write_text sulla destinazione del link, fuori policy.
        fd, temp_name = tempfile.mkstemp(
            prefix=path.name + ".muse-control-tmp-",
            dir=str(path.parent))
        temporary = Path(temp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data_bytes)
                handle.flush()
                os.fsync(handle.fileno())
            check_expected()
            temporary.replace(path)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        return {
            "path": str(path), **meta,
            "success": True, "written": True,
            "requires_confirmation": False, "warning": None,
            "warnings": [],
            "bytes": len(data_bytes), "total_bytes": len(data_bytes),
            "shown_bytes": len(data_bytes), "omitted_bytes": 0,
            "total_chars": len(text), "shown_chars": len(text),
            "truncated": False, "truncated_reason": "",
            "complete": True, "editable": True,
            "sha256": hashlib.sha256(data_bytes).hexdigest(),
            "sha256_scope": "full-file",
            "backup": str(backup_path) if backup_path else None,
        }

    def replace_text(
        self, raw_path: str, old_text: str, new_text: str,
        expected_sha256: str | None = None,
        confirmation_token: str | None = None,
    ) -> dict[str, Any]:
        self._require_write()
        if not old_text:
            raise AgentError("Testo da sostituire mancante")
        path = self.resolve_allowed_path(raw_path, write=True)
        if not path.is_file():
            raise AgentError("Il file non esiste")
        with path.open("rb") as handle:
            current_bytes = handle.read(MAX_BODY_BYTES + 1)
        if len(current_bytes) > MAX_BODY_BYTES:
            raise AgentError(
                f"File oltre {MAX_BODY_BYTES} byte: sostituzione "
                "rifiutata senza caricarlo tutto in memoria", 413)
        decoded = self._decode_text_bytes(current_bytes)
        if decoded is not None and decoded[1].startswith("utf-16"):
            raise AgentError(
                f"File {decoded[1].upper()} non sostituibile: "
                "convertilo in UTF-8 prima (non è binario)")
        if b"\x00" in current_bytes:
            raise AgentError("Il file sembra binario")
        try:
            current = current_bytes.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise AgentError("Il file non è UTF-8 valido") from exc
        occurrences = current.count(old_text)
        if occurrences != 1:
            raise AgentError(
                f"Sostituzione non univoca: trovate {occurrences} occorrenze",
                409,
            )
        # v48: anche la sostituzione richiede sha (o conferma legata
        # al contenuto proposto): senza, write_text restituisce il
        # warning strutturato e non scrive. Lo sha calcolato qui da
        # soli NON basta come autorizzazione del chiamante.
        result = self.write_text(
            raw_path,
            current.replace(old_text, new_text, 1),
            expected_sha256=expected_sha256,
            confirmation_token=confirmation_token,
        )
        result["replacements"] = 1 if result.get("written") else 0
        return result

    def delete_file(self, raw_path: str) -> dict[str, Any]:
        """Move one file to the Windows Recycle Bin (never a directory)."""
        self._require_write()
        path, meta = self._resolve_with_meta(raw_path, write=True)
        if not path.is_file():
            raise AgentError("Il file da eliminare non esiste")
        if platform.system() == "Windows":
            script = (
                "$ProgressPreference='SilentlyContinue'; Add-Type -AssemblyName Microsoft.VisualBasic; "
                "[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile("
                "$env:MUSE_CONTROL_DELETE_PATH, 'OnlyErrorDialogs', 'SendToRecycleBin')"
            )
            env = child_env()
            env["MUSE_CONTROL_DELETE_PATH"] = str(path)
            completed = subprocess.run(
                _powershell_file_command(script, "delete"),
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, env=env, check=False,
            )
            if completed.returncode != 0:
                raise AgentError(
                    "Eliminazione nel Cestino non riuscita: "
                    + _clean_powershell_error(completed.stderr.strip() or completed.stdout.strip()),
                    500,
                )
            destination = "Cestino di Windows"
        else:
            path.unlink()
            destination = "eliminato"
        return {"path": str(path), **meta, "deleted": True,
                "destination": destination}

    @staticmethod
    def _kill_process_tree(process: subprocess.Popen) -> bool:
        """Uccide processo e figli: kill() del solo padre lasciava
        vivi i figli di npm/test dopo timeout o cancel.

        Ritorna True solo se il processo radice risulta terminato
        (poll non None) dopo il tentativo: il chiamante dichiara
        ``process_terminated`` verificato, mai presunto.
        """
        if process.poll() is not None:
            return True
        if platform.system() == "Windows":
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    capture_output=True, timeout=15, check=False)
            except (OSError, subprocess.TimeoutExpired):
                pass
            if process.poll() is None:
                try:
                    process.kill()
                except OSError:
                    pass
            return process.poll() is not None
        try:
            os.killpg(os.getpgid(process.pid), 9)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                process.kill()
            except OSError:
                pass
        return process.poll() is not None

    @staticmethod
    def _wait_process_terminated(process: subprocess.Popen,
                                 timeout: float = 5.0) -> bool:
        """Attesa limitata con poll (mai wait concorrente col runner)."""
        deadline = time.monotonic() + max(0.0, timeout)
        while process.poll() is None:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)
        return True

    def command_progress(self) -> dict[str, Any]:
        """Stato leggibile del comando lungo in corso (o ultimo)."""
        state = getattr(self, "_current_command_state", None)
        if not isinstance(state, dict):
            return {"running": False, "terminal_state": "idle",
                    "elapsed_seconds": 0.0, "timeout_seconds": None,
                    "progress_percent": None}
        result = dict(state)
        started = result.pop("_started_monotonic", None)
        if result.get("running") and started is not None:
            result["elapsed_seconds"] = round(
                time.monotonic() - started, 3)
        timeout = result.get("timeout_seconds")
        if timeout:
            result["progress_percent"] = min(
                100.0, round(
                    100.0 * float(result.get("elapsed_seconds") or 0.0)
                    / float(timeout), 1))
        return result

    @staticmethod
    def _output_fields(stdout: str, stderr: str,
                       stdout_total: int | None = None,
                       stderr_total: int | None = None) -> dict[str, Any]:
        """Schema output unico: totali/mostrati/omessi/cap per stream.

        I totali possono venire dal collettore cappato: il testo
        trattenuto è solo la coda, il totale resta quello vero.
        """
        def fields(name: str, text: str,
                   total: int | None) -> dict[str, Any]:
            shown = min(len(text), MAX_OUTPUT_CHARS)
            total_chars = len(text) if total is None else max(total, shown)
            return {
                name: text[-MAX_OUTPUT_CHARS:],
                f"{name}_total_chars": total_chars,
                f"{name}_shown_chars": shown,
                f"{name}_omitted_chars": total_chars - shown,
                f"{name}_truncated": total_chars > MAX_OUTPUT_CHARS,
            }
        result = {**fields("stdout", stdout, stdout_total),
                  **fields("stderr", stderr, stderr_total)}
        reasons = [f"limite {MAX_OUTPUT_CHARS} caratteri {name}"
                   for name in ("stdout", "stderr")
                   if result[f"{name}_truncated"]]
        result.update({
            "cap_chars": MAX_OUTPUT_CHARS,
            "truncated": bool(reasons),
            "truncated_reason": "; ".join(reasons),
            "complete": not reasons,
        })
        return result

    def _run_cancellable(self, command: list[str], cwd: str,
                         timeout: float,
                         env: dict[str, str] | None = None
                         ) -> dict[str, Any]:
        """Processo lungo cancellabile da cancel_command (fuori lock).

        Output raccolto in streaming con coda cappata e totale vero:
        communicate() caricava in memoria tutto l'output di uno
        script che stampa per 180 s, il cap a valle arrivava tardi.
        Timeout/cancel uccidono l'albero, non solo il padre.
        """
        import codecs
        # cwd sempre assoluta: un relativo si risolve dalla base
        # dichiarata (root config), mai dalla cwd del server.
        cwd_absolute = str(self._absolute_declared(cwd))
        run_env = child_env(env) if env is not None else child_env()
        popen_kwargs: dict[str, Any] = {}
        if platform.system() == "Windows":
            popen_kwargs["creationflags"] = \
                subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True
        try:
            process = subprocess.Popen(
                command, cwd=cwd_absolute, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                env=run_env, **popen_kwargs)
        except OSError as exc:
            message = (f"eseguibile non avviabile "
                       f"({command[0] if command else '?'}): {exc}")
            self._current_command_state = {
                "running": False, "terminal_state": "start_failed",
                "elapsed_seconds": 0.0, "timeout_seconds": timeout,
                "process_terminated": True, "pid": None}
            return {"stdout": "", "stderr": message,
                    "stdout_total_chars": 0,
                    "stderr_total_chars": len(message),
                    "returncode": 127, "timed_out": False,
                    "cancelled": False,
                    "terminal_state": "start_failed",
                    "process_terminated": True,
                    "process_tree_killed": False,
                    "elapsed_seconds": 0.0,
                    "timeout_seconds": timeout, "pid": None}
        started = time.monotonic()
        self._current_process = process
        self._current_command_state = {
            "running": True, "terminal_state": "running",
            "elapsed_seconds": 0.0, "timeout_seconds": timeout,
            "process_terminated": False, "pid": process.pid,
            "stdout_total_chars": 0, "stderr_total_chars": 0,
            "_started_monotonic": started}
        captured: dict[str, dict[str, Any]] = {}

        def collect(name: str, stream: Any) -> None:
            decoder = codecs.getincrementaldecoder("utf-8")("replace")
            chunks: list[str] = []
            retained = 0
            total = 0
            try:
                while True:
                    raw = stream.read1(65_536) \
                        if hasattr(stream, "read1") else stream.read(65_536)
                    if not raw:
                        break
                    text = decoder.decode(raw)
                    total += len(text)
                    state = getattr(self, "_current_command_state", None)
                    if isinstance(state, dict):
                        state[name + "_total_chars"] = total
                    chunks.append(text)
                    retained += len(text)
                    while retained > MAX_OUTPUT_CHARS and chunks:
                        excess = retained - MAX_OUTPUT_CHARS
                        if len(chunks[0]) <= excess:
                            retained -= len(chunks.pop(0))
                        else:
                            chunks[0] = chunks[0][excess:]
                            retained -= excess
                tail = decoder.decode(b"", final=True)
                if tail:
                    total += len(tail)
                    chunks.append(tail)
            except (OSError, ValueError):
                pass
            finally:
                captured[name] = {"text": "".join(chunks)[-MAX_OUTPUT_CHARS:],
                                  "total": total}
                try:
                    stream.close()
                except Exception:
                    pass

        threads = [
            threading.Thread(target=collect,
                             args=("stdout", process.stdout), daemon=True),
            threading.Thread(target=collect,
                             args=("stderr", process.stderr), daemon=True),
        ]
        for thread in threads:
            thread.start()
        # Polling con prima causa vincente: cancel e timeout non
        # possono piu' risultare entrambi veri a fine corsa (stato
        # terminale ambiguo in batteria v47). Chi arriva prima
        # decide terminal_state; l'altro resta False.
        cause: str | None = None
        deadline = started + max(0.0, float(timeout))
        try:
            while process.poll() is None:
                if id(process) in self._cancelled_processes:
                    cause = "cancelled"
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    cause = "timed_out"
                    break
                time.sleep(min(0.05, remaining))
            if cause is None and \
                    id(process) in self._cancelled_processes:
                cause = "cancelled"
            tree_killed = False
            if cause is not None and process.poll() is None:
                tree_killed = self._kill_process_tree(process)
                if not self._wait_process_terminated(process, 10):
                    try:
                        process.kill()
                    except OSError:
                        pass
                    self._wait_process_terminated(process, 5)
                # _kill_process_tree polls immediately after killpg:
                # under load the root may not be reaped yet, so a
                # verified termination after the wait also proves
                # the tree kill landed.
                tree_killed = tree_killed or process.poll() is not None
            elif cause is not None:
                tree_killed = True
        finally:
            cancelled = cause == "cancelled"
            timed_out = cause == "timed_out"
            self._cancelled_processes.discard(id(process))
            if self._current_process is process:
                self._current_process = None
        for thread in threads:
            thread.join(timeout=2)
        stdout_info = captured.get("stdout", {"text": "", "total": 0})
        stderr_info = captured.get("stderr", {"text": "", "total": 0})
        terminated = process.poll() is not None
        if cause is not None:
            terminal_state = cause if terminated else \
                cause + "_unverified"
        elif terminated:
            terminal_state = "completed" if process.returncode == 0 \
                else "failed"
        else:  # pragma: no cover - difensivo
            terminal_state = "running_unverified"
        elapsed = round(time.monotonic() - started, 3)
        self._current_command_state = {
            "running": not terminated,
            "terminal_state": terminal_state,
            "elapsed_seconds": elapsed, "timeout_seconds": timeout,
            "process_terminated": terminated, "pid": process.pid,
            "returncode": process.returncode,
            "stdout_total_chars": stdout_info["total"],
            "stderr_total_chars": stderr_info["total"]}
        return {"stdout": stdout_info["text"],
                "stderr": stderr_info["text"],
                "stdout_total_chars": stdout_info["total"],
                "stderr_total_chars": stderr_info["total"],
                "returncode": process.returncode,
                "timed_out": timed_out, "cancelled": cancelled,
                "terminal_state": terminal_state,
                "process_terminated": terminated,
                "process_tree_killed": bool(tree_killed and terminated),
                "elapsed_seconds": elapsed,
                "timeout_seconds": timeout, "pid": process.pid}

    def _project_dir(self, raw_path: str) -> tuple[Path, dict[str, Any]]:
        """Cartella progetto: file esistente -> parent dichiarato."""
        path, meta = self._resolve_with_meta(raw_path)
        if path.is_file():
            meta = dict(meta)
            meta["resolved_from"] = "file_parent"
            meta["path_input"] = raw_path
            meta["path_absolute"] = str(path.parent)
            meta["path"] = str(path.parent)
            return path.parent, meta
        if not path.is_dir():
            raise AgentError(f"Percorso progetto non esiste: {path}")
        return path, meta

    @staticmethod
    def _find_ancestor_file(path: Path, name: str,
                            max_parents: int = 3) -> Path | None:
        current = path
        for _ in range(max_parents + 1):
            candidate = current / name
            if candidate.is_file():
                return candidate
            if current.parent == current:
                break
            current = current.parent
        return None

    def git_status(self, raw_path: str) -> dict[str, Any]:
        """Stato git strutturato: branch, conteggi, entries.

        Mai stdout grezzo come unico contenuto; stessa schema di
        run_project_command git_status e snapshot.git.
        """
        path, meta = self._project_dir(raw_path)
        if self.workspace_service is not None:
            result = self._workspace_call("git_status", str(path))
            result.update(meta)
            result.setdefault("path", str(path))
            result.setdefault("exit_code", result.get("returncode"))
            result["success"] = bool(
                result.get("is_repository") is True
                and result.get("returncode") in (0, None)
                and not result.get("error_code"))
            result.setdefault("project_configured",
                              result.get("is_repository") is True)
            if not result["success"] and result.get("summary"):
                result["summary"] = "FAIL · " + str(result["summary"])
            return result
        git_exe = resolve_tool_executable("git", cwd=path) \
            if resolve_tool_executable else shutil.which("git")
        if not git_exe:
            return {"path": str(path), **meta, "is_repository": None,
                    "error": "git non trovato nel PATH",
                    "summary": "git non trovato nel PATH",
                    "branch": "", "clean": None, "entries": [],
                    "changed": [], "changed_total": None, "total": None,
                    "changed_shown": 0, "shown": 0,
                    "truncated": False, "truncated_reason": "",
                    "returncode": 127, "exit_code": 127,
                    "success": False, "project_configured": False}
        try:
            completed = subprocess.run(
                [git_exe, "--no-optional-locks",
                 "-c", "core.fsmonitor=false", "-c", "core.pager=cat",
                 "-C", str(path), "status",
                 "--porcelain=v1", "-z", "--branch",
                 "--ignore-submodules=dirty"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, check=False,
                env=child_env({"GIT_CONFIG_NOSYSTEM": "1",
                               "GIT_TERMINAL_PROMPT": "0",
                               "LANGUAGE": "C"}))
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {"path": str(path), **meta, "is_repository": None,
                    "error_code": "timeout" if isinstance(
                        exc, subprocess.TimeoutExpired) else "unknown",
                    "diagnosis": f"git non risponde: {exc}",
                    "summary": f"git non risponde: {exc}",
                    "error": f"git non risponde: {exc}",
                    "branch": "", "clean": None, "entries": [],
                    "changed": [], "changed_total": None, "total": None,
                    "changed_shown": 0, "shown": 0, "complete": False,
                    "git_complete": False,
                    "truncated": False, "truncated_reason": "",
                    "returncode": None, "exit_code": None,
                    "success": False, "project_configured": False}
        if completed.returncode != 0:
            # Classificatore unico EN+IT (muse_workspace): fallback
            # e workspace non devono divergere sulla diagnosi.
            if git_diagnosis is not None:
                classified = git_diagnosis(
                    completed.stderr, completed.returncode, str(path))
                code = classified["error_code"]
                diag = classified["diagnosis"]
                is_repo = classified["is_repository"]
                remediation = classified.get("remediation")
            else:  # pragma: no cover - workspace assente
                code, diag, is_repo, remediation = (
                    "unknown",
                    f"Git fallito (codice {completed.returncode}): "
                    "stato non determinato", None, None)
            return {"path": str(path), **meta, "is_repository": is_repo,
                    "error_code": code, "diagnosis": diag,
                    "remediation": remediation,
                    "message": diag, "summary": diag,
                    "detail": completed.stderr.strip()[:600],
                    "branch": "", "clean": None, "entries": [],
                    "changed": [], "changed_total": None, "total": None,
                    "changed_shown": 0, "shown": 0,
                    "complete": code == "not_a_repository",
                    "git_complete": code == "not_a_repository",
                    "truncated": False, "truncated_reason": "",
                    "returncode": completed.returncode,
                    "exit_code": completed.returncode,
                    "success": False,
                    "project_configured": is_repo is True}
        if parse_git_status_porcelain is not None:
            result = parse_git_status_porcelain(completed.stdout)
        else:  # pragma: no cover - modulo workspace assente
            result = {"is_repository": True, "entries": [],
                      "changed": [], "summary": "stato git non parsato"}
        result["path"] = str(path)
        result.update(meta)
        result["returncode"] = completed.returncode
        result["exit_code"] = completed.returncode
        result["success"] = completed.returncode == 0
        result["project_configured"] = True
        return result

    def run_script(self, raw_path: str, args: list[Any],
                   text: str = "", language: str = "") -> dict[str, Any]:
        self._require_scripts()
        temporary = None
        if text:
            # Contenuto editor: file temporaneo dichiarato, mai
            # interpretare il codice come percorso (batteria v33).
            if len(text) > 200_000:
                raise AgentError("Script editor troppo lungo")
            lang = (language or "").strip().lower()
            lang = {"ps": "powershell", "pwsh": "powershell",
                    "shell": "cmd", "batch": "cmd"}.get(lang, lang)
            if lang in {"ps1", "powershell"} or (
                    not lang and platform.system() == "Windows"):
                suffix = ".ps1"
            elif lang in {"bat", "cmd"}:
                suffix = ".bat"
            elif lang in {"sh", "bash"}:
                suffix = ".sh"
            elif lang in {"py", "python", ""}:
                suffix = ".py"
            else:
                raise AgentError(
                    f"Linguaggio script editor non supportato: {language}",
                    details={"kind": "script_language_unsupported",
                             "supported": ["powershell", "cmd", "bat",
                                           "bash", "python"]})
            # runtime_dir relativo: base dichiarata (root config),
            # mai cwd server; cwd script = questa directory assoluta.
            runtime = self._absolute_declared(
                getattr(self.config, "runtime_dir", ".") or ".")
            runtime.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(
                prefix="editor-script-", suffix=suffix, dir=str(runtime))
            temporary = Path(temp_name).resolve()
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                    handle.write(text)
            except BaseException:
                temporary.unlink(missing_ok=True)
                raise
            path, meta = temporary, {
                "path_input": "<editor>",
                "path_absolute": str(temporary),
                "resolved_from": "editor_text",
                "base_root": str(runtime),
                "is_relative_input": False}
        else:
            path, meta = self._resolve_with_meta(raw_path)
            if not path.is_file():
                raise AgentError(
                    "Lo script non esiste: indica un file script o "
                    "metti il codice in editor")
        result = None
        try:
            result = self._run_script_file(path, args, meta,
                                           temporary=temporary)
            return result
        finally:
            if temporary is not None:
                cleanup_failed = False
                for _attempt in range(3):
                    try:
                        temporary.unlink(missing_ok=True)
                        break
                    except OSError:
                        cleanup_failed = True
                        time.sleep(0.05)
                else:
                    cleanup_failed = temporary.exists()
                if result is not None:
                    result["temporary_cleanup_failed"] = cleanup_failed

    def _run_script_file(self, path: Path, args: list[Any],
                         meta: dict[str, Any],
                         temporary: Path | None = None) -> dict[str, Any]:
        # Path script e cwd deterministici: assoluti, relativi dalla
        # base dichiarata; cwd = directory dello script, dichiarata
        # nel risultato. Mai dipendenza dalla cwd del server.
        path = self._absolute_declared(path)
        script_cwd = path.parent
        if not isinstance(args, list) or len(args) > 50:
            raise AgentError("Troppi argomenti script: massimo 50")
        clean_args = []
        for arg in args:
            if not isinstance(arg, (str, int, float)) or \
                    isinstance(arg, bool):
                raise AgentError("Argomento script non valido")
            text_arg = str(arg)
            if "\x00" in text_arg or len(text_arg) > 4_096:
                raise AgentError("Argomento script troppo lungo")
            clean_args.append(text_arg)
        # Scan streaming su tutto lo script (niente read integrale,
        # niente cap aggirabile con padding) + argomenti.
        if registry_reason_in_file is not None:
            try:
                hit = registry_reason_in_file(path)
            except OSError:
                hit = ""
        else:  # pragma: no cover
            try:
                hit = registry_touch_detected(path.read_bytes()[:262_144]
                                              .decode("utf-8", "ignore"))
            except OSError:
                hit = None
        if not hit:
            hit = registry_touch_detected(" ".join(clean_args))
        if hit:
            raise AgentError(
                "Script bloccato: modifica del registro di sistema "
                "rilevata (restrizione MUSE//CONTROL)", 403)
        suffix = path.suffix.lower()
        if suffix in {".bat", ".cmd"}:
            # cmd.exe riparsa la riga: metacaratteri in path/argomenti
            # (& | ^ %VAR% virgolette) sono iniezione, non argomenti.
            # Validazione prima del ramo piattaforma: stesso rifiuto
            # ovunque, testabile anche fuori Windows.
            if any(char in str(path) for char in '"&|<>^%\r\n') or \
                    any(any(char in arg for char in '"&|<>^%\r\n')
                        for arg in clean_args):
                raise AgentError(
                    "Argomenti .bat/.cmd con metacaratteri cmd "
                    "rifiutati (& | < > ^ % virgolette)")
        interpreter = ""
        if suffix == ".py":
            interpreter = sys.executable
            command = [interpreter, str(path), *clean_args]
        elif suffix == ".ps1":
            # v73: absolute resolver (System32/pwsh/PATH), never bare
            # powershell.exe WinError 2; pwsh also runs .ps1 off Windows.
            interpreter = powershell_executable() or ""
            if not interpreter:
                raise AgentError(
                    "PowerShell script not executed: no powershell.exe "
                    "(System32/WindowsPowerShell) or pwsh found",
                    500, details={"kind": "powershell_missing",
                                  "executed": False, "script": str(path)})
            command = [interpreter, "-NoProfile", "-NonInteractive",
                       "-ExecutionPolicy", "Bypass", "-File",
                       str(path), *clean_args]
        elif suffix in {".bat", ".cmd"}:
            if platform.system() == "Windows":
                system_root = os.environ.get("SystemRoot") or r"C:\Windows"
                cand = Path(system_root) / "System32" / "cmd.exe"
                interpreter = str(cand) if cand.is_file() else (
                    shutil.which("cmd.exe") or "")
            else:
                interpreter = shutil.which("wine") or ""
                if interpreter:
                    command = [interpreter, "cmd", "/c", str(path),
                               *clean_args]
            if not interpreter:
                raise AgentError(
                    "Batch script not executed: cmd.exe not available "
                    "on this platform (no silent no-op)",
                    501, details={"kind": "cmd_missing",
                                  "executed": False, "script": str(path),
                                  "platform": platform.system()})
            if platform.system() == "Windows":
                command = [interpreter, "/c", str(path), *clean_args]
        elif suffix == ".sh":
            interpreter = shutil.which("bash") or "/bin/bash"
            if not Path(interpreter).exists():
                raise AgentError("bash not found; script not executed",
                                 501, details={"kind": "bash_missing",
                                               "executed": False})
            command = [interpreter, str(path), *clean_args]
        else:
            raise AgentError(
                f"Tipo di script non supportato: {suffix or 'senza estensione'}",
                details={"kind": "script_type_unsupported",
                         "executed": False,
                         "supported": [".py", ".ps1", ".bat", ".cmd", ".sh"]})
        env = child_env({"PYTHONUNBUFFERED": "1",
                             "PYTHONIOENCODING": "utf-8"})
        outcome = self._run_cancellable(
            command, cwd=str(script_cwd),
            timeout=self._run_script_timeout, env=env)
        stdout, stderr = outcome["stdout"], outcome["stderr"]
        returncode = outcome["returncode"]
        empty = not stdout.strip() and not stderr.strip()
        if outcome["timed_out"]:
            summary = (f"Script {path.name}: timeout dopo "
                       f"{self._run_script_timeout:g} secondi, "
                       "output parziale restituito")
        elif outcome["cancelled"]:
            summary = f"Script {path.name}: annullato (codice {returncode})"
        else:
            summary = (f"Script {path.name}: codice {returncode}"
                       + (" (nessun output)" if empty else ""))
        fields = self._output_fields(
            stdout, stderr, outcome.get("stdout_total_chars"),
            outcome.get("stderr_total_chars"))
        if outcome["timed_out"] or outcome["cancelled"]:
            fields["complete"] = False
        success = bool(returncode == 0 and not outcome["timed_out"]
                       and not outcome["cancelled"])
        return {
            "path": str(path), **meta, "success": success,
            "executed": True, "interpreter": interpreter,
            "path_absolute": str(path),
            "script_path_absolute": str(path),
            "cwd": str(script_cwd),
            "cwd_absolute": str(script_cwd),
            "cwd_source": ("editor_runtime_directory"
                           if temporary is not None
                           else "script_directory"),
            "returncode": returncode, "exit_code": returncode,
            "summary": f"{'OK' if success else 'FAIL'} · exit {returncode} · {summary}",
            "empty_output": empty,
            "timed_out": outcome["timed_out"],
            "cancelled": outcome["cancelled"],
            "terminal_state": outcome.get("terminal_state"),
            "process_terminated": outcome.get("process_terminated"),
            "process_tree_killed": outcome.get("process_tree_killed"),
            "elapsed_seconds": outcome.get("elapsed_seconds"),
            "timeout_seconds": self._run_script_timeout,
            **fields,
        }

