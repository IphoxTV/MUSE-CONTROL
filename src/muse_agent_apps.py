"""Installed-app catalogue behaviour for LocalAgent.

Methods are moved verbatim from LocalAgent; the mixin is not usable
standalone and relies on LocalAgent state initialised in agent.py.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import json
import os
import platform
import re
import subprocess
import time
import unicodedata

from muse_agent_common import (
    APP_CATALOG_TTL_SECONDS, AgentError, LAUNCHABLE_SUFFIXES,
    _clean_powershell_error, _powershell_file_command, child_env,
    launch_working_directory,
)


class AppsMixin:
    @staticmethod
    def _canonical_app_path(raw_path: str) -> str:
        """Percorso app canonico per dedup: virgolette/argomenti/icona
        ``,0`` rimossi, variabili espanse, slash e case normalizzati."""
        text = os.path.expandvars(str(raw_path or "").strip())
        if text.startswith('"'):
            closing = text.find('"', 1)
            if closing > 0:
                text = text[1:closing]
        else:
            # "C:\app\app.exe /arg" -> solo eseguibile; gli spazi nei
            # percorsi senza virgolette restano se non c'è un suffisso.
            match = re.match(
                r"^(.*\.(?:exe|lnk|bat|cmd|url|msc|appref-ms))(?:\s+.*)?$",
                text, re.IGNORECASE)
            if match:
                text = match.group(1)
        text = text.strip().strip('"')
        # DisplayIcon: "C:\app\app.exe,0"
        text = re.sub(r"(\.(?:exe|dll|ico)),-?\d+$", r"\1", text,
                      flags=re.IGNORECASE)
        text = text.replace("/", "\\")
        if text.startswith("\\\\?\\"):
            text = text[4:]
        import ntpath as _nt
        text = _nt.normpath(text) if text else text
        return text.rstrip("\\").lower()

    @staticmethod
    def _clean_app_path(raw_path: str) -> str:
        text = os.path.expandvars(str(raw_path or "").strip())
        if text.startswith('"'):
            closing = text.find('"', 1)
            if closing > 0:
                text = text[1:closing]
        else:
            match = re.match(
                r"^(.*?\.(?:exe|lnk|bat|cmd|url|msc|appref-ms))(?:\s+.*)?$",
                text, re.IGNORECASE)
            if match:
                text = match.group(1)
        text = text.strip().strip('"')
        return re.sub(r"(\.(?:exe|dll|ico)),-?\d+$", r"\1", text,
                      flags=re.IGNORECASE)

    @staticmethod
    def _split_app_args(raw_path: str) -> tuple[str, str | None]:
        """(percorso, argomenti) da path con argomenti; None = ignoti."""
        text = os.path.expandvars(str(raw_path or "").strip())
        if text.startswith('"'):
            closing = text.find('"', 1)
            if closing > 0:
                return text[1:closing], text[closing + 1:].strip()
            return text.strip('"'), None
        match = re.match(
            r"^(.*?\.(?:exe|lnk|bat|cmd|url|msc|appref-ms))(?:\s+(.*))?$",
            text, re.IGNORECASE)
        if match:
            return match.group(1), (match.group(2) or "").strip()
        return text, None

    @staticmethod
    def _merge_app_metadata(existing: dict[str, Any],
                            incoming: dict[str, Any]) -> None:
        """Unisce metadata dichiarando i conflitti (mai silenziosi)."""
        for field_name in ("version", "publisher", "install_location",
                           "target_path", "target_arguments",
                           "target_working_directory", "uri", "app_id"):
            new_value = incoming.get(field_name)
            old_value = existing.get(field_name)
            if new_value and not old_value:
                existing[field_name] = new_value
            elif new_value and old_value and \
                    str(new_value).strip().lower() \
                    != str(old_value).strip().lower():
                conflicts = existing.setdefault("metadata_conflicts", {})
                values = conflicts.setdefault(field_name, [old_value])
                if new_value not in values:
                    values.append(new_value)
                existing["metadata_ambiguous"] = True

        aliases = list(existing.get("aliases") or [])
        for alias in incoming.get("aliases") or []:
            if alias and alias not in aliases:
                aliases.append(alias)
        if aliases:
            existing["aliases"] = aliases

    @staticmethod
    def search_apps(apps: list[dict[str, Any]],
                    query: str) -> list[dict[str, Any]]:
        """Ricerca app: nome prima, percorso dopo (mai falsi positivi
        da percorso davanti a un match sul nome).

        Rank: nome esatto < prefisso < inizio parola < sottostringa
        nome < sottostringa percorso. ``match_kind`` dichiara perché
        ogni app è in lista.
        """
        needle = AppsMixin._app_query_key(query)
        if not needle:
            return [dict(app, match_kind=None, match_rank=None)
                    for app in apps]
        ranked: list[tuple[int, str, str, dict[str, Any]]] = []
        for app in apps:
            name = AppsMixin._app_query_key(app.get("name"))
            label = AppsMixin._app_query_key(
                app.get("label") or app.get("display_name"))
            path = str(app.get("path") or "").lower()
            raw_aliases = app.get("aliases")
            aliases = [AppsMixin._app_query_key(a) for a in raw_aliases] \
                if isinstance(raw_aliases, (list, tuple)) else []
            identity = [str(app.get(k) or "").strip().lower() for k in
                        ("app_id", "uri", "target_path",
                         "install_location", "publisher")]
            raw_needle = str(query or "").strip().lower()
            if raw_needle and raw_needle in identity:
                rank, kind = 0, "identity_exact"
            elif name == needle or label == needle:
                rank, kind = 0, "name_exact"
            elif needle in aliases:
                rank, kind = 1, "alias_exact"
            elif name.startswith(needle) or label.startswith(needle):
                rank, kind = 2, "name_prefix"
            elif any(a.startswith(needle) for a in aliases):
                rank, kind = 3, "alias_prefix"
            elif any(word.startswith(needle)
                     for word in re.split(r"[\s\-_]+", name)):
                rank, kind = 4, "name_word"
            elif needle in name or needle in label:
                rank, kind = 5, "name"
            elif any(needle in a for a in aliases):
                rank, kind = 6, "alias"
            elif raw_needle in path or any(raw_needle in x for x in identity):
                rank, kind = 7, "path"
            else:
                continue
            ranked.append((rank, name, path,
                           dict(app, match_kind=kind, match_rank=rank)))
        ranked.sort(key=lambda item: item[:3])
        return [item[3] for item in ranked]

    @staticmethod
    def _app_query_key(value: Any) -> str:
        text = unicodedata.normalize("NFKD", str(value or ""))
        text = "".join(c for c in text if not unicodedata.combining(c))
        return re.sub(r"\s+", " ", text).strip().casefold()

    @staticmethod
    def app_entry_launchable(app: dict[str, Any]) -> bool:
        if "launchable" in app:
            return bool(app.get("launchable"))
        return bool(str(app.get("uri") or "").strip()) or str(
            app.get("path") or "").lower().endswith(LAUNCHABLE_SUFFIXES)

    @staticmethod
    def app_entry_summary(app: dict[str, Any]) -> dict[str, Any]:
        return {key: app.get(key) for key in (
            "name", "label", "display_name", "aliases", "path",
            "path_absolute", "target_path", "target_arguments", "uri",
            "app_id", "sources", "source", "launchable",
            "duplicate_name", "match_kind", "match_rank")}

    @staticmethod
    def app_launch_target(app: dict[str, Any]) -> dict[str, str]:
        path = str(app.get("path") or app.get("path_absolute") or "")
        uri = str(app.get("uri") or "")
        # .lnk/.bat ecc. conservano argomenti/variante; per UWP/exe
        # l'URI/AUMID è l'identità verificata del catalogo.
        if path.lower().endswith(
                (".lnk", ".bat", ".cmd", ".url", ".msc", ".appref-ms")):
            return {"path": path, "uri": ""}
        if uri:
            return {"path": path, "uri": uri}
        return {"path": path, "uri": ""}

    @staticmethod
    def resolve_app_entry(apps: list[dict[str, Any]], query: str = "",
                          app_id: str = "", path: str = "",
                          uri: str = "", label: str = "") -> dict[str, Any]:
        """Risolvi UNA entry catalogo verificata o errore con candidati.

        v63: `apps blocco note` mostrava launchable=true, poi launch
        cadeva in una vecchia allowlist inglese. Qui nome italiano,
        alias, label, AUMID, URI e path puntano alla stessa entry.
        """
        query = str(query or "").strip()
        app_id = str(app_id or "").strip()
        path = str(path or "").strip()
        uri = str(uri or "").strip()
        label = str(label or "").strip()
        wanted = app_id or uri or path or label or query
        if not wanted:
            raise AgentError("launch requires app/query/app_id/path/uri",
                             400, details={"kind": "app_query_missing",
                                           "candidates": [],
                                           "hint": "apps <query> then "
                                                   "launch <name>"})
        scored: list[tuple[int, str, dict[str, Any]]] = []
        qkey = AppsMixin._app_query_key(wanted)
        for app in apps or []:
            name = AppsMixin._app_query_key(app.get("name"))
            lab = AppsMixin._app_query_key(
                app.get("label") or app.get("display_name"))
            aliases = [AppsMixin._app_query_key(a)
                       for a in (app.get("aliases") or [])
                       if isinstance(app.get("aliases"), (list, tuple))]
            entry_id = str(app.get("app_id") or "").strip()
            entry_uri = str(app.get("uri") or "").strip()
            entry_path = str(app.get("path") or
                             app.get("path_absolute") or "").strip()
            target_path = str(app.get("target_path") or "").strip()
            score = kind = None
            if app_id:
                if entry_id.casefold() == app_id.casefold() or \
                        entry_uri.casefold() == (
                            "shell:appsfolder\\" + app_id).casefold():
                    score, kind = 0, "app_id_exact"
            elif uri:
                if entry_uri.casefold() == uri.casefold():
                    score, kind = 0, "uri_exact"
            elif path:
                canon = AppsMixin._canonical_app_path(path)
                if canon and canon in {
                        AppsMixin._canonical_app_path(entry_path),
                        AppsMixin._canonical_app_path(target_path)}:
                    score, kind = 0, "path_exact"
            elif label:
                if lab == qkey:
                    score, kind = 0, "label_exact"
            elif entry_id.casefold() == qkey or \
                    entry_uri.casefold() == qkey:
                score, kind = 0, "identity_exact"
            elif name == qkey or lab == qkey:
                score, kind = 1, "name_exact"
            elif qkey in aliases:
                score, kind = 2, "alias_exact"
            elif name.startswith(qkey) or lab.startswith(qkey):
                score, kind = 3, "name_prefix"
            elif any(a.startswith(qkey) for a in aliases):
                score, kind = 4, "alias_prefix"
            elif any(w.startswith(qkey)
                     for w in re.split(r"[\s\-_]+", name)):
                score, kind = 5, "name_word"
            elif qkey in name or qkey in lab:
                score, kind = 6, "name"
            elif any(qkey in a for a in aliases):
                score, kind = 7, "alias"
            elif qkey in AppsMixin._app_query_key(entry_path) or \
                    qkey in AppsMixin._app_query_key(target_path):
                score, kind = 8, "path"
            if score is not None:
                entry = dict(app)
                entry["launchable"] = AppsMixin.app_entry_launchable(app)
                entry["match_kind"] = kind
                entry["match_rank"] = score
                scored.append((score, kind, entry))
        scored.sort(key=lambda x: (x[0], not x[2]["launchable"],
                                   str(x[2].get("name") or "").casefold(),
                                   str(x[2].get("path") or "").casefold()))
        candidates = [AppsMixin.app_entry_summary(x[2])
                      for x in scored[:10]]
        if not scored:
            # Candidati vicini per nome, mai lancio silenzioso.
            names = [str(a.get("name") or "") for a in apps or []]
            import difflib
            close = difflib.get_close_matches(
                wanted, names, n=5, cutoff=0.45)
            near = [AppsMixin.app_entry_summary(a) for a in apps or []
                    if str(a.get("name") or "") in close]
            raise AgentError(
                f"App not found in the catalogue: {wanted}", 404,
                details={"kind": "app_not_found", "query": wanted,
                         "candidates": near[:10],
                         "hint": "apps <query> lists launchable "
                                 "name/label/app_id"})
        best_score = scored[0][0]
        best = [x for x in scored if x[0] == best_score]
        launchable = [x for x in best if x[2]["launchable"]]
        if not launchable:
            raise AgentError(
                f"App in the catalogue but not launchable: {wanted}", 409,
                details={"kind": "app_not_launchable", "query": wanted,
                         "candidates": candidates,
                         "hint": "pick a launchable=true entry from "
                                 "apps <query>"})
        # Omonimi con stesso target = stessa app; target diversi =
        # ambiguo, candidati espliciti (label/app_id/path disambigua).
        targets = {json.dumps(AppsMixin.app_launch_target(x[2]),
                              sort_keys=True) for x in launchable}
        if len(targets) > 1:
            raise AgentError(
                f"Ambiguous app in the catalogue: {wanted} "
                f"({len(launchable)} launchable entries)", 409,
                details={"kind": "app_ambiguous", "query": wanted,
                         "candidates": candidates,
                         "hint": "launch with the exact label, app_id "
                                 "or path from the candidates"})
        chosen = max(launchable,
                     key=lambda x: len(x[2].get("sources") or []))
        return {"entry": chosen[2], "match_kind": chosen[1],
                "match_rank": chosen[0], "candidates": candidates,
                "target": AppsMixin.app_launch_target(chosen[2])}

    def app_catalog(self, refresh: bool = False,
                    query: str = "") -> dict[str, Any]:
        # Build fuori dal lock cache: una scansione lenta (PowerShell
        # Get-StartApps + risoluzione .lnk a chunk) non deve bloccare
        # ogni query sul catalogo già in cache. Il build lock evita
        # scansioni doppie concorrenti; chi arriva durante un refresh
        # con cache presente riceve la cache con età dichiarata.
        with self._app_catalog_lock:
            cache = self._app_catalog_cache
            age = (time.monotonic() - self._app_catalog_cached_at
                   if cache is not None and self._app_catalog_cached_at
                   else None)
            fresh = cache is not None and age is not None \
                and age <= APP_CATALOG_TTL_SECONDS
            if fresh and not refresh:
                return self._app_catalog_locked(refresh=False, query=query)
            if cache is not None and not self._app_catalog_build_lock.acquire(
                    blocking=False):
                return self._app_catalog_locked(refresh=False, query=query)
        if cache is None:
            self._app_catalog_build_lock.acquire()
        try:
            with self._app_catalog_lock:
                cache = self._app_catalog_cache
                age = (time.monotonic() - self._app_catalog_cached_at
                       if cache is not None
                       and self._app_catalog_cached_at else None)
                if cache is not None and not refresh and age is not None \
                        and age <= APP_CATALOG_TTL_SECONDS:
                    return self._app_catalog_locked(
                        refresh=False, query=query)
            built = self._build_app_catalog()
            with self._app_catalog_lock:
                self._app_catalog_cache = built
                self._app_catalog_cached_at = time.monotonic()
                return self._app_catalog_locked(refresh=False, query=query)
        finally:
            self._app_catalog_build_lock.release()

    def _app_catalog_locked(self, refresh: bool = False,
                            query: str = "") -> dict[str, Any]:
        """Catalogo app completo: Start Menu, Desktop, registro
        uninstall (sola lettura).

        Dedup: duplicati identici (nome+percorso canonico) una volta
        sola; la voce registro della stessa app già lanciabile da
        Start/Desktop viene fusa in quella (niente doppione); varianti
        reali (stesso nome, percorsi lanciabili diversi) restano e
        sono etichettate. Con ``query``: nome prima del percorso.
        Totali: ``total`` catalogo, ``shown`` restituite.
        """
        now = time.monotonic()
        cache_age = (now - self._app_catalog_cached_at
                     if self._app_catalog_cache is not None
                     and self._app_catalog_cached_at else None)
        if self._app_catalog_cache is None:
            # Solo fallback per chiamanti diretti: app_catalog()
            # costruisce fuori lock e poi presenta da qui.
            self._app_catalog_cache = self._build_app_catalog()
            self._app_catalog_cached_at = time.monotonic()
            cache_age = 0.0
        catalog = self._app_catalog_cache
        apps = self.search_apps(list(catalog["apps"]), query)
        sources_status = catalog.get("sources_status") or {}
        sources_complete = bool(catalog.get("sources_complete"))
        # total SEMPRE dalla lista reale, mai dal campo cachato: un
        # total stantio dava il conteggio app off-by-one in pagina
        # (totale != len(apps) senza query).
        total = len(catalog["apps"])
        raw_total = int(catalog.get("raw_total")
                        or sum(int(info.get("count") or 0)
                               for info in sources_status.values()))
        duplicates_removed = int(catalog["duplicates_removed"])
        return {
            "apps": apps,
            "query": str(query or ""),
            "total": total,
            "raw_total": raw_total,
            "filtered": bool(query),
            "duplicates_counted": int(
                catalog.get("duplicates_counted", duplicates_removed)),
            "sources_memberships": dict(
                catalog.get("sources_memberships") or catalog["sources"]),
            "sources_memberships_total": int(
                catalog.get("sources_memberships_total")
                or sum(catalog["sources"].values())),
            "duplicates_without_new_source": int(
                catalog.get("duplicates_without_new_source") or 0),
            "counts_consistent": bool(
                raw_total == total + duplicates_removed
                and int(catalog.get("duplicates_counted",
                                    duplicates_removed))
                == duplicates_removed
                and (bool(query) or len(apps) == total)),
            "total_matches": len(apps),
            "shown": len(apps),
            "omitted": max(0, total - len(apps)) if query else 0,
            "omitted_reason": ("filtro query" if query else ""),
            "cap": None,
            "complete": sources_complete,
            "sources_complete": sources_complete,
            "truncated": False,
            "truncated_reason": "",
            "incomplete_reason": ("" if sources_complete else
                                  "una o più fonti catalogo non lette"),
            "sources": dict(catalog["sources"]),
            "sources_raw": {
                name: int(info.get("count") or 0)
                for name, info in sources_status.items()},
            "sources_note": ("sources = appartenenze post-dedup (una app "
                             "può stare in più fonti: la somma può "
                             "superare total); sources_raw = voci grezze "
                             "per fonte prima del dedup"),
            "sources_status": sources_status,
            "duplicates_removed": duplicates_removed,
            "scanned_at": catalog["scanned_at"],
            "cache_age_ms": int((cache_age or 0.0) * 1000),
            "cache_ttl_seconds": APP_CATALOG_TTL_SECONDS,
            "cache_stale": bool(cache_age is not None
                                and cache_age > APP_CATALOG_TTL_SECONDS),
        }

    @staticmethod
    def _app_name_key(name: str) -> str:
        text = re.sub(r"\s*\((?:64|32)[- ]?bit\)\s*", " ", str(name or ""), flags=re.I)
        text = re.sub(r"\s+v?\d+(?:\.\d+)+\s*$", "", text.strip(), flags=re.I)
        return re.sub(r"\s+", " ", text).strip().lower()

    @staticmethod
    def _resolve_lnk_targets(apps: list[dict[str, Any]]) -> None:
        """Risolvi target .lnk con argomenti (identità = exe + args).

        Stesso exe con argomenti diversi (profilo/modo app) è una
        variante reale; argomenti non risolti restano ignoti e marcano
        l'identità come ambigua in fase di merge.
        """
        links = [a for a in apps if str(a.get("path") or "").lower().endswith(".lnk")]
        if not links or platform.system() != "Windows":
            return
        paths = [str(a["path"]) for a in links]
        script = ("$s=New-Object -ComObject WScript.Shell; $out=@{}; "
                  "foreach($p in ($env:MUSE_CONTROL_LNK_PATHS | ConvertFrom-Json)){"
                  "try{$sc=$s.CreateShortcut($p); "
                  "$out[$p]=@{target=[string]$sc.TargetPath; "
                  "arguments=[string]$sc.Arguments; "
                  "working_directory=[string]$sc.WorkingDirectory}}"
                  "catch{$out[$p]=@{target='';arguments='';"
                  "working_directory=''}}}; "
                  "$out | ConvertTo-Json -Compress")
        # Chunk da 40: l'env var con tutti i percorsi superava i limiti
        # e la risoluzione falliva in silenzio (Brave Start+Desktop
        # restavano duplicati con identità stem diversa).
        targets: dict[str, Any] = {}
        for start in range(0, len(paths), 40):
            env = child_env()
            env["MUSE_CONTROL_LNK_PATHS"] = json.dumps(paths[start:start + 40])
            try:
                done = subprocess.run(
                    _powershell_file_command(script, "lnk-targets"),
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=30, env=env, check=False)
                lines = [l.strip() for l in done.stdout.splitlines()
                         if l.strip().startswith("{")]
                if lines:
                    targets.update(json.loads(lines[-1]))
            except Exception:
                continue
        for app in links:
            info = targets.get(str(app["path"]))
            if isinstance(info, str):
                info = {"target": info}
            if not isinstance(info, dict):
                continue
            target = str(info.get("target") or "")
            if target:
                app["target_path"] = target
                # Presenza della chiave = argomenti noti (anche vuoti).
                app["target_arguments"] = str(info.get("arguments") or "")
                app["target_working_directory"] = str(
                    info.get("working_directory") or "")

    @staticmethod
    def _merge_app_entries(
            apps: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
        """Fonde la voce registro nella lanciabile omonima.

        Stessa app da registro + Start/Desktop = una voce sola con
        fonti/metadati uniti. Varianti lanciabili omonime restano.
        """
        launchable = LAUNCHABLE_SUFFIXES
        # Prima passata: stessa identità reale anche con nome leggermente
        # diverso (versione/architettura) o .lnk Start vs Desktop vs exe
        # registro: chiave = eseguibile canonico + argomenti noti,
        # oppure install_location + basename. Varianti con exe, cartella
        # o argomenti diversi restano.
        def identity(app: dict[str, Any]) -> str:
            path = AppsMixin._canonical_app_path(str(app.get("path") or ""))
            location = AppsMixin._canonical_app_path(
                str(app.get("install_location") or ""))
            target = AppsMixin._canonical_app_path(str(app.get("target_path") or ""))
            if "target_arguments" in app:
                arguments: str | None = str(
                    app.get("target_arguments") or "")
            else:
                _raw, arguments = AppsMixin._split_app_args(
                    str(app.get("path") or ""))
            args_key = ("|args:" + re.sub(r"\s+", " ", arguments)
                        .strip().lower()
                        if arguments is not None else "|args:unknown")
            # v43 chiave canonica app di sistema/URI: system +
            # start-apps (Blocco note/Impostazioni) sono la stessa app.
            _sys_names = {
                "blocco note": "notepad", "notepad": "notepad",
                "impostazioni": "settings", "settings": "settings",
                "calcolatrice": "calculator", "calculator": "calculator",
                "esplora file": "explorer", "explorer": "explorer",
                "file explorer": "explorer", "terminale": "terminal",
                "windows terminal": "terminal", "terminal": "terminal"}
            _name_key = AppsMixin._app_name_key(str(app.get("name") or ""))
            _uri = str(app.get("uri") or "").lower()
            _appid = str(app.get("app_id") or "").lower()
            _sys = _sys_names.get(_name_key, "")
            if "windowsnotepad" in _appid or "windowsnotepad" in _uri:
                _sys = "notepad"
            elif "immersivecontrolpanel" in _appid or _uri.startswith("ms-settings:"):
                _sys = "settings"
            elif _uri.startswith("calculator:"):
                _sys = "calculator"
            if _sys and (not arguments):
                _exe = (target or path).rsplit("\\", 1)[-1]
                if _sys == "notepad" and _exe not in ("", "notepad.exe"):
                    pass
                elif _sys == "explorer" and _exe not in ("", "explorer.exe"):
                    pass
                elif _sys == "terminal" and _exe not in ("", "wt.exe", "windowsterminal.exe"):
                    pass
                else:
                    return "sys:" + _sys
            if _appid:
                return "appid:" + _appid
            if _uri.startswith("shell:appsfolder\\"):
                return "appid:" + _uri.rsplit("\\", 1)[-1]
            if _uri and "://" not in _uri:
                return "uri:" + _uri.rstrip(":")
            def squirrel_key(exe_path: str, args: str | None) -> str:
                # Discord/Squirrel: Update.exe --processStart Discord.exe
                # e app-<versione>\Discord.exe sono la stessa app.
                folder, _, base = exe_path.rpartition("\\")
                folder = re.sub(r"\\app-\d+(?:\.\d+)*$", "", folder)
                if base == "update.exe" and args:
                    match = re.search(
                        r"--processStart(?:=|\s+)\"?([^\s\"]+\.exe)",
                        args, re.IGNORECASE)
                    if match:
                        return ("exe:" + folder + "\\"
                                + match.group(1).lower() + "|args:")
                return "exe:" + folder + "\\" + base + args_key
            if target.endswith(".exe"):
                return squirrel_key(target, arguments)
            basename = path.rsplit("\\", 1)[-1] if path else ""
            if path.endswith(".exe"):
                return squirrel_key(path, arguments)
            if location and basename:
                return "loc:" + location + "|" + basename + args_key
            if path and basename not in {"", "uninstall.exe", "unins000.exe"}:
                folder = path.rsplit("\\", 1)[0]
                stem = re.sub(
                    r"\.(lnk|url|bat|cmd|msc|appref-ms)$", "", basename)
                return "stem:" + folder + "|" + stem + args_key
            return ""
        by_identity: dict[str, dict[str, Any]] = {}
        deduped: list[dict[str, Any]] = []
        pre_removed = 0
        for app in apps:
            key = identity(app)
            existing = by_identity.get(key) if key else None
            if existing is not None:
                pre_removed += 1
                for source in app.get("sources") or []:
                    if source not in existing["sources"]:
                        existing["sources"].append(source)
                AppsMixin._merge_app_metadata(existing, app)
                if app.get("path") and not existing.get("path"):
                    existing["path"] = app["path"]
                # Argomenti .lnk ignoti da un lato: identità non certa.
                if str(existing.get("path") or "").lower().endswith(".lnk") \
                        and "target_arguments" not in existing \
                        or str(app.get("path") or "").lower().endswith(".lnk") \
                        and "target_arguments" not in app:
                    existing["identity_ambiguous"] = True
                    existing["metadata_ambiguous"] = True
                # Preferisci percorso .exe reale a .lnk omonimo.
                if str(app.get("path") or "").lower().endswith(".exe") and \
                        not str(existing.get("path") or "").lower().endswith(".exe"):
                    existing["path"] = app["path"]
                continue
            if key:
                by_identity[key] = app
            deduped.append(app)
        # .lnk non risolti con stesso nome normalizzato (Start vs
        # Desktop): stessa app, identità dichiarata ambigua.
        by_lnk_name: dict[str, dict[str, Any]] = {}
        lnk_deduped: list[dict[str, Any]] = []
        for app in deduped:
            path_text = str(app.get("path") or "")
            if path_text.lower().endswith(".lnk") and not app.get("target_path"):
                key = AppsMixin._app_name_key(app["name"])
                existing = by_lnk_name.get(key)
                # Solo cross-fonte (Start vs Desktop): varianti nella
                # stessa fonte restano varianti reali.
                if existing is not None and set(
                        existing.get("sources") or []) & set(
                        app.get("sources") or []):
                    existing = None
                if existing is not None:
                    pre_removed += 1
                    for source in app.get("sources") or []:
                        if source not in existing["sources"]:
                            existing["sources"].append(source)
                    existing["identity_ambiguous"] = True
                    existing["metadata_ambiguous"] = True
                    continue
                by_lnk_name[key] = app
            lnk_deduped.append(app)
        apps = lnk_deduped
        _alias = {"impostazioni": "settings", "settings": "settings",
                  "calcolatrice": "calculator", "calculator": "calculator",
                  "blocco note": "notepad", "notepad": "notepad",
                  "esplora file": "explorer", "explorer": "explorer",
                  "file explorer": "explorer", "terminale": "terminal",
                  "windows terminal": "terminal", "terminal": "terminal"}
        def name_key(app):
            key = AppsMixin._app_name_key(app["name"])
            return _alias.get(key, key)
        by_name: dict[str, list[dict[str, Any]]] = {}
        for app in apps:
            by_name.setdefault(name_key(app), []).append(app)
        merged: list[dict[str, Any]] = []
        removed = 0
        for app in apps:
            is_registry_only = app["sources"] in (
                ["uninstall"], ["system"], ["start-apps"])
            path_launchable = bool(app.get("uri")) or str(
                app.get("path") or "").lower().endswith(launchable)
            siblings = [other for other in by_name[name_key(app)]
                        if other is not app
                        and (bool(other.get("uri")) or str(
                            other.get("path") or "").lower().endswith(
                            launchable))
                        and other["sources"] not in (
                            ["uninstall"], ["system"], ["start-apps"])]
            # Solo candidato unico: metadata a tutte le varianti
            # omonime era attribuzione falsa (v40).
            if is_registry_only and len(siblings) == 1:
                removed += 1
                for sibling in siblings:
                    for source in app["sources"]:
                        if source not in sibling["sources"]:
                            sibling["sources"].append(source)
                    AppsMixin._merge_app_metadata(sibling, app)
                    if len(siblings) > 1:
                        # Metadata registro attribuiti a più varianti
                        # omonime: ambiguo, dichiarato.
                        sibling["metadata_ambiguous"] = True
                        sibling["identity_ambiguous"] = True
                continue
            app["launchable"] = bool(path_launchable)
            app.setdefault("metadata_ambiguous",
                           bool(app.get("metadata_conflicts")))
            merged.append(app)
        return merged, removed + pre_removed

    def _build_app_catalog(self) -> dict[str, Any]:
        found: dict[tuple, dict[str, Any]] = {}
        duplicates_removed = 0
        launchable = LAUNCHABLE_SUFFIXES
        sources_status: dict[str, dict[str, Any]] = {
            source: {"status": "unsupported", "count": 0, "error": None}
            for source in ("start-menu-user", "start-menu-all",
                           "desktop", "uninstall", "system",
                           "start-apps")}

        def add(name: str, path: str, source: str,
                extra: dict[str, Any] | None = None) -> None:
            nonlocal duplicates_removed
            name = (name or "").strip()
            _raw_path, split_args = self._split_app_args(path)
            path = self._clean_app_path(path)
            if not name:
                return
            sources_status[source]["count"] += 1
            extra = dict(extra or {})
            if split_args is not None and "target_arguments" not in extra:
                extra["target_arguments"] = split_args
            key = (name.lower(), self._canonical_app_path(path),
                   ("args:" + re.sub(r"\s+", " ", split_args).strip().lower()
                    if split_args is not None else "args:unknown"),
                   str(extra.get("uri") or extra.get("app_id") or ""))
            existing = found.get(key)
            if existing is not None:
                duplicates_removed += 1
                if source not in existing["sources"]:
                    existing["sources"].append(source)
                self._merge_app_metadata(existing, dict(extra or {}))
                return
            entry: dict[str, Any] = {"name": name, "path": path,
                                     "source": source, "sources": [source]}
            entry.update(extra or {})
            found[key] = entry

        if platform.system() == "Windows":
            # Niente root padre duplicata: Programs contiene già tutto;
            # la vecchia terza root riscansionava gli stessi .lnk.
            roots = [
                (Path(os.environ.get("APPDATA", ""))
                 / "Microsoft/Windows/Start Menu/Programs",
                 "start-menu-user"),
                (Path(os.environ.get("ProgramData", ""))
                 / "Microsoft/Windows/Start Menu/Programs",
                 "start-menu-all"),
            ]
            for root, source in roots:
                if not root.is_dir():
                    sources_status[source].update(
                        {"status": "missing", "path": str(root)})
                    continue
                sources_status[source].update(
                    {"status": "ok", "path": str(root)})
                for current, _dirs, files in os.walk(root):
                    for name in files:
                        if name.lower().endswith((".lnk", ".url", ".exe", ".appref-ms", ".bat", ".cmd", ".msc")):
                            path = Path(current) / name
                            add(path.stem, str(path), source)
            # Registro uninstall in SOLA LETTURA: app senza Start Menu.
            sources_status["uninstall"]["status"] = "ok"
            try:
                import winreg
                hives = [
                    (winreg.HKEY_LOCAL_MACHINE,
                     r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
                    (winreg.HKEY_LOCAL_MACHINE,
                     r"SOFTWARE\WOW6432Node\Microsoft\Windows"
                     r"\CurrentVersion\Uninstall"),
                    (winreg.HKEY_CURRENT_USER,
                     r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
                ]
                hives_opened = 0
                for hive, key_path in hives:
                    try:
                        base = winreg.OpenKey(hive, key_path)
                    except OSError as exc:
                        sources_status["uninstall"]["error"] = str(exc)
                        continue
                    hives_opened += 1
                    with base:
                        index = 0
                        while True:
                            try:
                                sub_name = winreg.EnumKey(base, index)
                            except OSError:
                                break
                            index += 1
                            try:
                                with winreg.OpenKey(base, sub_name) as sub:
                                    def _value(field: str) -> str:
                                        try:
                                            return str(winreg.QueryValueEx(
                                                sub, field)[0] or "")
                                        except OSError:
                                            return ""
                                    display = _value("DisplayName")
                                    if not display or \
                                            _value("SystemComponent") == "1":
                                        continue
                                    location = _value("InstallLocation")
                                    icon = self._clean_app_path(
                                        _value("DisplayIcon"))
                                    # Target lanciabile solo se è un
                                    # eseguibile/collegamento vero; una
                                    # cartella installazione non lo è.
                                    target = icon if icon.lower().endswith(
                                        launchable) else ""
                                    add(display, target, "uninstall",
                                        {"version":
                                             _value("DisplayVersion"),
                                         "publisher": _value("Publisher"),
                                         "install_location": location})
                            except OSError:
                                continue
                if not hives_opened:
                    sources_status["uninstall"]["status"] = "error"
            except ImportError as exc:
                sources_status["uninstall"].update(
                    {"status": "error", "error": str(exc)})
        try:
            desktop_items = self.desktop_files()
            sources_status["desktop"]["status"] = "ok"
        except Exception as exc:
            desktop_items = []
            sources_status["desktop"].update(
                {"status": "error", "error": str(exc)})
        for item in desktop_items:
            # Solo lanciabili: prova.txt/cartelle non sono app.
            if Path(item["name"]).suffix.lower() in {
                    ".lnk", ".url", ".exe", ".appref-ms", ".bat", ".cmd", ".msc"}:
                add(Path(item["name"]).stem, item["path"], "desktop")

        if platform.system() == "Windows":
            # Fonte generale UWP: Get-StartApps (Name/AppID), lancio
            # shell:AppsFolder\<AppID> allowlistato in open_app_path.
            sources_status["start-apps"] = {
                "status": "ok", "count": 0, "error": None}
            try:
                completed = subprocess.run(
                    _powershell_file_command(
                        "Get-StartApps | Select-Object Name,AppID | "
                        "ConvertTo-Json -Compress", "start-apps"),
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
                    check=False, env=child_env())
                if completed.returncode != 0:
                    raise RuntimeError(
                        "Get-StartApps fallito: "
                        + _clean_powershell_error(
                            completed.stderr.strip()
                            or completed.stdout.strip()))
                raw_apps = json.loads(completed.stdout or "[]")
                if isinstance(raw_apps, dict):
                    raw_apps = [raw_apps]
                for entry in raw_apps if isinstance(raw_apps, list) else []:
                    if not isinstance(entry, dict):
                        continue
                    app_id = str(entry.get("AppID") or "").strip()
                    name = str(entry.get("Name") or "").strip()
                    if not name or not re.fullmatch(
                            r"[A-Za-z0-9._!\-]+", app_id):
                        continue
                    add(name, "", "start-apps",
                        {"uri": "shell:AppsFolder\\" + app_id,
                         "app_id": app_id, "launchable": True})
            except Exception as exc:
                sources_status["start-apps"].update(
                    {"status": "error", "error": str(exc)})
            # App di sistema UWP senza .lnk/uninstall (Impostazioni
            # ricerca 0 in v34): URI ufficiali + alias IT/EN.
            sources_status["system"] = {"status": "ok", "count": 0,
                                         "error": None}
            system_root = os.environ.get("SystemRoot", r"C:\Windows")
            for name, uri, aliases in (
                ("Impostazioni", "ms-settings:",
                 ["Settings", "Impostazioni di Windows"]),
                ("Esplora file", "", ["Explorer", "File Explorer"]),
                ("Blocco note", "", ["Notepad"]),
                ("Calcolatrice", "calculator:", ["Calculator"]),
                ("Terminale", "", ["Windows Terminal", "Terminal"]),
            ):
                path = ""
                if name == "Esplora file":
                    path = system_root + r"\explorer.exe"
                elif name == "Blocco note":
                    path = system_root + r"\System32\notepad.exe"
                elif name == "Terminale":
                    local_app_data = os.environ.get("LOCALAPPDATA", "")
                    if local_app_data:
                        path = str(Path(local_app_data)
                                   / "Microsoft/WindowsApps/wt.exe")
                # launchable solo se URI o file esistente davvero:
                # un wt.exe relativo/inesistente dichiarato lanciabile
                # falliva poi in open_app_path.
                exists = bool(path) and Path(path).is_file()
                add(name, path if exists else "", "system",
                    {"uri": uri, "aliases": aliases,
                     "launchable": bool(uri or exists)})
        entries = list(found.values())
        self._resolve_lnk_targets(entries)
        merged_apps, merge_removed = self._merge_app_entries(entries)
        duplicates_removed += merge_removed

        # Etichette disambiguate per omonimi (varianti reali).
        name_counts: dict[str, int] = {}
        for app in merged_apps:
            name_counts[app["name"].lower()] = \
                name_counts.get(app["name"].lower(), 0) + 1
        for app in merged_apps:
            app["path_absolute"] = str(app.get("path") or "") or None
            if name_counts[app["name"].lower()] > 1:
                app["duplicate_name"] = True
                app["metadata_ambiguous"] = True
                parent = str(app.get("path") or "").replace(
                    "\\", "/").rstrip("/").rsplit("/", 2)
                detail = (app.get("version")
                          or (parent[-2] if len(parent) >= 2 else "")
                          or app["source"])
                app["label"] = f"{app['name']} ({detail})"
            else:
                app["duplicate_name"] = False
                app["label"] = app["name"]
            app["display_name"] = app["label"]
        seen_labels: dict[str, int] = {}
        for app in merged_apps:
            label = app["label"]
            seen_labels[label.lower()] = seen_labels.get(label.lower(), 0) + 1
            if seen_labels[label.lower()] > 1:
                app["label"] = f"{label} #{seen_labels[label.lower()]}"
                app["display_name"] = app["label"]
        merged_apps.sort(key=lambda a: (a["name"].lower(),
                                        a["path"].lower()))
        sources: dict[str, int] = {}
        for app in merged_apps:
            for source in app["sources"]:
                sources[source] = sources.get(source, 0) + 1
        sources_complete = all(
            info["status"] == "ok" for info in sources_status.values())
        # Invariante conteggi per costruzione: raw_total (somma voci
        # grezze per fonte) = total + duplicates_removed. Se il conteggio
        # incrementale dei duplicati diverge (off-by-one), vince il
        # derivato e la divergenza resta dichiarata.
        raw_total = sum(int(info.get("count") or 0)
                        for info in sources_status.values())
        # v43 invarianti fail-fast: niente correzione silenziosa dei
        # conti (253-44!=212 era membership vs raw non dichiarati).
        memberships_total = sum(len(a.get("sources") or [])
                                for a in merged_apps)
        if raw_total != len(merged_apps) + duplicates_removed or \
                memberships_total != sum(sources.values()):
            raise AgentError(
                "Conteggi catalogo app incoerenti: "
                f"raw={raw_total} total={len(merged_apps)} "
                f"duplicati={duplicates_removed} "
                f"membership={memberships_total}", 500)
        duplicates_counted = duplicates_removed
        return {"apps": merged_apps, "total": len(merged_apps),
                "raw_total": raw_total,
                "sources_memberships": dict(sources),
                "sources_memberships_total": memberships_total,
                "duplicates_without_new_source": max(
                    0, duplicates_removed
                    - (memberships_total - len(merged_apps))),
                "duplicates_counted": duplicates_counted,
                "sources": sources,
                "sources_status": sources_status,
                "sources_complete": sources_complete,
                "complete": sources_complete,
                "duplicates_removed": duplicates_removed,
                "scanned_at": time.time()}


    def open_app_path(self, raw_path: str, uri: str = "") -> dict[str, Any]:
        """Open an app from the catalogue: absolute path, input gate
        (+scripts gate and registry scan for .bat/.cmd/.url/.msc/
        .appref-ms and for .lnk files pointing at scripts).

        The process starts with cwd = the executable's folder (or the
        shortcut's WorkingDirectory when set): inheriting the server
        cwd broke apps that load data relative to their install
        folder, e.g. OBS Studio failing to find its locale files."""
        self._require_input()
        raw = str(raw_path or "").strip()
        uri = str(uri or "").strip()
        if uri:
            # Solo URI di sistema noti dal catalogo, mai arbitrari.
            if uri not in {"ms-settings:", "calculator:"} and not (
                    uri.startswith("shell:AppsFolder\\")
                    and re.fullmatch(r"[A-Za-z0-9._!\-]+",
                                     uri[len("shell:AppsFolder\\"):])):
                raise AgentError("App URI not allowed", 403)
            if platform.system() != "Windows":
                raise AgentError("App URI is only available on Windows")
            os.startfile(uri)  # type: ignore[attr-defined]
            return {"opened_app": uri, "uri": uri, "path": raw or None,
                    "working_directory": None}
        if not raw:
            raise AgentError("Missing app path")
        expanded = Path(self._expand_path_env(raw)).expanduser()
        is_windows_abs = bool(re.match(r"^[A-Za-z]:[\\/]", raw)
                              or raw.startswith("\\\\"))
        if not expanded.is_absolute() and not is_windows_abs:
            raise AgentError(
                "Relative app path blocked: use the catalogue "
                "path_absolute", 400,
                details={"path_input": raw, "resolved_from": "relative",
                         "base_root": str(self.config.roots[0])
                         if self.config.roots else None})
        path = expanded
        if path.suffix.lower() not in set(LAUNCHABLE_SUFFIXES):
            raise AgentError("Only shortcuts or executables from the app catalogue")
        if not path.exists() or path.is_dir():
            raise AgentError(
                "App not found or path not launchable "
                "(install folder without an executable)", 404)
        launch = self._check_launch_path(path)
        target_path = launch.get("target_path")
        target_arguments = launch.get("target_arguments")
        cwd = launch_working_directory(
            path, target_path, launch.get("working_directory"))
        if platform.system() == "Windows":
            # Positional cwd: keyword support is not documented for
            # os.startfile on every supported Python (3.10+).
            os.startfile(str(path), "open", "", cwd)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(
                ["xdg-open", str(path)],
                cwd=cwd if cwd and Path(cwd).is_dir() else None,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"opened_app": str(path), "path": str(path),
                "path_absolute": str(path), "path_input": raw,
                "resolved_from": "absolute", "base_root": None,
                "target_path": target_path,
                "target_arguments": target_arguments,
                "target_working_directory":
                    launch.get("working_directory"),
                "working_directory": cwd}

