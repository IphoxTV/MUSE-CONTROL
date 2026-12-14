"""Registro esatto dei payload PowerShell generati a runtime (v46).

Ogni script che il processo consegna a powershell.exe passa da qui:
nome logico, sorgente, byte esatti (UTF-8 con BOM, come il file .ps1
runtime) e hash. Con MUSE_CONTROL_PS_DUMP_DIR impostata i payload
vengono dumpati su disco con manifest.jsonl: è il gate CI che li
parsa con Windows PowerShell 5.1 (Parser::ParseFile), non un'estrazione
AST di costanti che può divergere da ciò che gira davvero.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from pathlib import Path
from typing import Any

_LOCK = threading.Lock()
_RECORDS: dict[tuple[str, str], dict[str, Any]] = {}
DUMP_ENV = "MUSE_CONTROL_PS_DUMP_DIR"


def _safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", str(name or "payload"))[:60] \
        or "payload"


def record_powershell_payload(script: str, name: str,
                              source: str = "") -> dict[str, Any]:
    """Registra (e opzionalmente dumpa) il payload esatto runtime."""
    data = script.encode("utf-8-sig")
    digest = hashlib.sha256(data).hexdigest()
    safe = _safe_name(name)
    record = {
        "name": safe,
        "source": str(source or ""),
        "sha256": digest,
        "bytes": len(data),
        "lines": script.count("\n") + 1,
        "file": f"{safe}-{digest[:16]}.ps1",
    }
    with _LOCK:
        _RECORDS[(safe, digest)] = record
        dump = os.environ.get(DUMP_ENV, "").strip()
        if dump:
            folder = Path(dump)
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / record["file"]
            if not target.is_file() or \
                    hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                target.write_bytes(data)
            manifest = folder / "manifest.jsonl"
            known = set()
            if manifest.is_file():
                for line in manifest.read_text(
                        encoding="utf-8", errors="replace").splitlines():
                    try:
                        entry = json.loads(line)
                        known.add((entry.get("name"), entry.get("sha256")))
                    except ValueError:
                        continue
            if (safe, digest) not in known:
                with manifest.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(record, sort_keys=True) + "\n")
    return dict(record)


def recorded_payloads() -> list[dict[str, Any]]:
    with _LOCK:
        return [dict(record) for record in _RECORDS.values()]


def clear_recorded_payloads() -> None:
    with _LOCK:
        _RECORDS.clear()
