"""UI-tree scan, merge and presentation behaviour for LocalAgent.

Methods are moved verbatim from LocalAgent; the mixin is not usable
standalone and relies on LocalAgent state initialised in agent.py.
"""

from __future__ import annotations

from typing import Any
import copy
import platform
import time

from muse_agent_common import (
    MODULE_ERRORS, annotate_windows, canonical_window_key,
)
import hashlib
import re


# Scan cache schema v48 (mirror of muse_uia.SCAN_SCHEMA_VERSION):
# a cached tree without this stamp, or stamped under another
# control-window identity, is never presented as controls.
_SCAN_SCHEMA_VERSION = 51


class UiTreeMixin:
    @staticmethod
    def _has_duplicate_marker(item: dict[str, Any]) -> bool:
        """Overlay re-import marker: ``voce 1/2``, recursive prefix."""
        for key in ("name", "display_name"):
            text = " ".join(str(item.get(key) or "").split())
            if re.search(r"\s+\d+\s*/\s*\d+\s*$", text):
                return True
            prefixes = re.findall(
                r"^((?:Button|Edit|MenuItem|ListItem|Custom|"
                r"SplitButton|ComboBox|Document|Text|Hyperlink|"
                r"TabItem|CheckBox|RadioButton|TreeItem|DataItem|"
                r"HeaderItem|Menu|List|Tree|Window|Pane|Group|"
                r"ToolBar|MenuBar|StatusBar|ProgressBar|Slider|"
                r"Image):\s+)+", text)
            if prefixes and text.count(": ") >= 1 and (
                    len(re.findall(r"[A-Za-z]+:\s+", text)) >= 2
                    or re.match(
                        r"^(Button|Edit|Custom|MenuItem|ListItem|"
                        r"SplitButton|ComboBox|Document|Text|"
                        r"Hyperlink|TabItem|CheckBox|RadioButton|"
                        r"TreeItem|DataItem):\s+", text)):
                return True
        return False

    @staticmethod
    def _clean_display_label(item: dict[str, Any]) -> str:
        """Display label without recursive prefixes / ``2/2``."""
        text = str(item.get("display_name") or item.get("name")
                   or "").replace("&", "").strip()
        if UiTreeMixin._has_duplicate_marker(item):
            role_re = re.compile(
                r"^(button|edit|menuitem|listitem|custom|"
                r"splitbutton|combobox|document|text|hyperlink|"
                r"tabitem|checkbox|radiobutton|treeitem|dataitem|"
                r"headeritem|menu|list|tree|window|pane|group|"
                r"toolbar|menubar|statusbar|progressbar|slider|"
                r"image|spinner|scrollbar|separator|titlebar|"
                r"thumb|calendar|datagrid|table|header|tooltip|"
                r"helptext|dialog|popup):\s+", re.IGNORECASE)
            while role_re.match(text):
                text = role_re.sub("", text, count=1)
            text = re.sub(r"\s+\d+\s*/\s*\d+\s*$", "", text)
        return re.sub(r"\s+", " ", text).strip()

    @staticmethod
    def _desktop_list_counts(
            elements: list[dict[str, Any]],
            declared: dict[str, Any]) -> tuple[int, int, int]:
        """Desktop UIA shown/omitted/total, single source (v48).

        Shown is counted on the final elements, omitted is the
        worker-declared never-emitted count (or derived once from
        declared total/shown), total = shown + omitted. Desktop
        files are a separate list with separate counts.
        """
        def safe_int(value: Any) -> int:
            try:
                return int(float(value)) if value is not None else 0
            except (TypeError, ValueError, OverflowError):
                return 0
        # Icone soltanto: il contenitore SysListView32/List non
        # e' un'icona (14 file + contenitore = falso 15/15).
        shown = sum(1 for e in elements
                    if isinstance(e, dict)
                    and e.get("source") == "desktop-list"
                    and str(e.get("class_name") or "") !=
                    "SysListView32"
                    and str(e.get("role") or "") != "List")
        omitted_counts = declared.get("omitted_counts")
        if not isinstance(omitted_counts, dict):
            omitted_counts = {}
        omitted = max(
            safe_int(declared.get("desktop_list_omitted")),
            safe_int(omitted_counts.get("desktop-list")), 0)
        # desktop_omitted legacy: in uno scan UIA e' l'alias degli
        # omessi Desktop UIA; in una presentazione agent e' degli
        # omessi file. Vale solo se i campi list sono assenti.
        if not omitted and "desktop_list_omitted" not in declared \
                and "desktop_list_total" not in declared:
            omitted = max(
                safe_int(declared.get("desktop_omitted")), 0)
        if not omitted:
            declared_total = safe_int(
                declared.get("desktop_list_total"))
            declared_shown = safe_int(
                declared.get("desktop_list_shown"))
            if declared_total > declared_shown:
                omitted = declared_total - declared_shown
        return shown, omitted, shown + omitted

    @staticmethod
    def _filter_self_elements(
            elements: list[dict[str, Any]],
            windows: list[dict[str, Any]] | None = None,
            *, pinned_handle: int = 0,
            foreground_is_control: bool = False,
            control_handles: Any = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """Pannello MUSE//CONTROL/Brave controllo fuori dagli
        elementi dello scan (v45), salvo handle pinnato esplicito.
        Rete di sicurezza agent sul filtro worker/Python UIA."""
        def safe_int(value: Any) -> int:
            try:
                return int(float(value)) if value is not None else 0
            except (TypeError, ValueError, OverflowError):
                return 0
        pinned_control_handles = list(control_handles or [])
        control_handles = {
            safe_int(w.get("native_handle")) for w in (windows or [])
            if isinstance(w, dict) and (
                w.get("is_control_window")
                or w.get("is_control_browser")
                or "muse//control" in str(
                    w.get("title") or w.get("name") or "").lower())}
        for value in pinned_control_handles:
            try:
                control_handles.add(int(float(value)))
            except (TypeError, ValueError, OverflowError):
                pass
        control_handles.discard(0)
        kept: list[dict[str, Any]] = []
        excluded = 0
        for item in elements or []:
            if not isinstance(item, dict):
                continue
            handle = safe_int(item.get("native_handle"))
            # Start mai self (v48): copia foreground mentre il
            # pannello e' foreground non e' DOM del pannello.
            aid_norm = "".join(
                ch for ch in str(
                    item.get("automation_id") or "").lower()
                if ch.isalnum())
            is_start = bool(
                aid_norm in ("start", "startbutton", "startmenu",
                             "startmenubutton")
                or (aid_norm.endswith("startbutton")
                    and "restart" not in aid_norm)
                or (str(item.get("name") or "").strip().lower()
                    in ("start", "avvio")
                    and str(item.get("role") or "") in (
                        "Button", "SplitButton", "Custom")))
            if is_start and handle not in control_handles and not (
                    item.get("is_control_window")
                    or item.get("is_control_browser")):
                kept.append(item)
                continue
            is_self = False
            if not (pinned_handle and handle == int(pinned_handle)):
                if item.get("is_control_window") or \
                        item.get("is_control_browser"):
                    is_self = True
                elif any("muse//control" in str(
                        item.get(key) or "").lower()
                        for key in ("name", "display_name",
                                    "help_text", "title")):
                    is_self = True
                elif handle and handle in control_handles:
                    is_self = True
                elif foreground_is_control and str(
                        item.get("source") or "") in (
                        "foreground", "focused", "window"):
                    is_self = True
                elif control_handles and str(
                        item.get("source") or "") in (
                        "foreground", "focused", "window") and \
                        re.match(r"^(ws[A-Za-z0-9]|moveHere$)",
                                 str(item.get("automation_id")
                                     or "")):
                    # DOM pannello da stale-cache senza flag
                    # foreground: aid ws*/moveHere + finestra
                    # controllo presente = self (v48).
                    is_self = True
            if is_self:
                excluded += 1
            else:
                kept.append(item)
        return kept, excluded

    @staticmethod
    def _dedup_semantic_elements(
            elements: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
        """Dedup esatto lato agent (rete di sicurezza sul worker UIA).

        Stesso nome+bounds = stesso controllo visto da più scope
        (es. orologio taskbar triplicato): una copia sola, con
        ``duplicate_count``. L'ordine di scansione è preservato (la
        lista semantica è l'ordine menu/pinnate, non un riordino per
        ruolo): la copia migliore aggiorna i campi in posizione.
        Automation_id o native_handle entrambi presenti e diversi
        sono controlli distinti anche se nome e bounds coincidono
        (pinnata Custom sopra l'icona taskbar omonima): mai fusi.
        Controlli omonimi in posizioni diverse restano varianti.
        """

        def safe_int(value: Any) -> int:
            try:
                return int(float(value)) if value is not None else 0
            except (TypeError, ValueError, OverflowError):
                return 0

        def label_of(item: dict[str, Any]) -> str:
            # v45 identita': prefissi ruolo ricorsivi di qualsiasi
            # ruolo e marcatore duplicato 1/2-2/2 non discriminano.
            text = str(item.get("display_name") or item.get("name")
                       or "").replace("&", "").strip().lower()
            role_re = re.compile(
                r"^(button|edit|menuitem|listitem|custom|splitbutton|"
                r"combobox|document|text|hyperlink|tabitem|checkbox|"
                r"radiobutton|treeitem|dataitem|headeritem|menu|list|"
                r"tree|window|pane|group|toolbar|menubar|statusbar|"
                r"progressbar|slider|image|spinner|scrollbar|"
                r"separator|titlebar|thumb|calendar|datagrid|table|"
                r"header|tooltip|helptext|dialog|popup):\s+")
            while role_re.match(text):
                text = role_re.sub("", text, count=1)
            text = re.sub(r"\s+\d+\s*/\s*\d+\s*$", "", text)
            return re.sub(r"\s+", " ", text).strip()

        def aid_of(item: dict[str, Any]) -> str:
            return "".join(
                ch for ch in str(item.get("automation_id") or "").lower()
                if ch.isalnum())

        def compatible(a: dict[str, Any], b: dict[str, Any]) -> bool:
            aid_a, aid_b = aid_of(a), aid_of(b)
            if aid_a and aid_b and aid_a != aid_b:
                return False
            handle_a = safe_int(a.get("native_handle"))
            handle_b = safe_int(b.get("native_handle"))
            if handle_a and handle_b and handle_a != handle_b:
                return False
            return True

        def role_rank_of(item: dict[str, Any]) -> int:
            return {"Edit": 6, "Document": 5, "ComboBox": 5,
                    "MenuItem": 4, "Button": 4, "SplitButton": 3,
                    "ListItem": 2, "TabItem": 1}.get(
                        str(item.get("role") or ""), 0)

        def quality(item: dict[str, Any]) -> tuple:
            role_rank = role_rank_of(item)
            patterns = item.get("patterns")
            return (
                bool(label_of(item)),
                safe_int(item.get("width")) > 0
                and safe_int(item.get("height")) > 0,
                not item.get("offscreen"),
                bool(item.get("enabled", True)),
                bool(aid_of(item)),
                len(patterns) if isinstance(patterns, list) else 0,
                role_rank,
            )

        deduped: list[dict[str, Any]] = []
        removed = 0
        for item in elements:
            if not isinstance(item, dict):
                continue
            label = label_of(item)
            x, y = safe_int(item.get("x")), safe_int(item.get("y"))
            width = safe_int(item.get("width"))
            height = safe_int(item.get("height"))
            if not label:
                deduped.append(dict(item))
                continue
            existing = None
            for candidate in deduped:
                if label_of(candidate) != label:
                    continue
                if not compatible(candidate, item):
                    continue
                # Identita' forte aid/handle + nome normalizzato:
                # fonde anche bounds zero (triplicazioni voce2).
                strong = bool(
                    (aid_of(item) and aid_of(item) == aid_of(candidate))
                    or (safe_int(item.get("native_handle"))
                        and safe_int(item.get("native_handle"))
                        == safe_int(candidate.get("native_handle"))))
                cw = safe_int(candidate.get("width"))
                ch = safe_int(candidate.get("height"))
                if strong and (not (width and height)
                               or not (cw and ch)):
                    existing = candidate
                    break
                # v48 marker identity: voce 1/2, voce 2/2 e
                # prefissi ricorsivi sono la stessa voce anche a
                # bounds zero; bounds validi lontani restano
                # controlli distinti (controllo centri sotto).
                if (UiTreeMixin._has_duplicate_marker(item)
                        or UiTreeMixin._has_duplicate_marker(
                            candidate)) and (
                        not (width and height)
                        or not (cw and ch)):
                    existing = candidate
                    break
                if not (width and height) or not (cw and ch):
                    continue
                cx = safe_int(candidate.get("x")) + cw // 2
                cy = safe_int(candidate.get("y")) + ch // 2
                # Esatti o tolleranza taskbar (copie sfasate di
                # pochi px tra scope MSAA/UIA).
                if (abs(x + width // 2 - cx) <= 24
                        and abs(y + height // 2 - cy) <= 24
                        and abs(width - cw) <= 48
                        and abs(height - ch) <= 32):
                    existing = candidate
                    break
            if existing is None:
                deduped.append(dict(item))
                continue
            removed += 1
            duplicate_count = (
                safe_int(existing.get("duplicate_count")) + 1
                + max(0, safe_int(item.get("duplicate_count"))))
            # Unione pattern/sources del perdente, davvero.
            patterns = list(existing.get("patterns") or []) \
                if isinstance(existing.get("patterns"), list) else []
            for pattern in (item.get("patterns") or []) \
                    if isinstance(item.get("patterns"), list) else []:
                if pattern not in patterns:
                    patterns.append(pattern)
            sources = list(existing.get("sources") or []) \
                if isinstance(existing.get("sources"), list) else []
            for source in [existing.get("source"), item.get("source")]:
                if source and source not in sources:
                    sources.append(source)
            for source in (item.get("sources") or []) \
                    if isinstance(item.get("sources"), list) else []:
                if source and source not in sources:
                    sources.append(source)
            keep_role = existing.get("role")
            if role_rank_of(item) > role_rank_of(existing):
                keep_role = item.get("role")
            if quality(item) > quality(existing):
                # Copia migliore (abilitata/onscreen/con pattern):
                # aggiorna i campi in posizione, ordine preservato;
                # ruolo specifico (Edit/Button) mai degradato.
                keep_source = existing.get("source")
                existing.update(dict(item))
                if keep_source:
                    existing["source"] = keep_source
            if keep_role:
                existing["role"] = keep_role
            if item.get("editable"):
                existing["editable"] = True
            existing["duplicate_count"] = duplicate_count
            existing["patterns"] = patterns
            if sources:
                existing["sources"] = sources
            cleaned = UiTreeMixin._clean_display_label(existing)
            if cleaned:
                existing["display_name"] = cleaned
        for item in deduped:
            cleaned = UiTreeMixin._clean_display_label(item)
            if cleaned and cleaned != str(
                    item.get("display_name") or ""):
                item["display_name"] = cleaned
        return deduped, removed

    def _merge_windows(
            self, uia_windows: list[dict[str, Any]],
            now: float | None = None) -> list[dict[str, Any]]:
        """Merge unico stato finestre + scan (v45).

        Registro persistente: uno scan fresco/transitorio (<1 s) non
        sostituisce Porta qui. Promozione con isteresi (2 avvistamenti
        con span >=0,8 s o 4 avvistamenti), rimozione con isteresi
        (2 assenze-evidenza con span >=0,8 s o 4 assenze, entro 15 s);
        nel frattempo la promossa assente resta presentata carried.
        Enumerazione fallita/troncata: assenza non e' evidenza e le
        finestre note non si azzerano. ``now`` iniettabile per fixture.
        """
        def safe_int(value: Any) -> int:
            try:
                return int(float(value)) if value is not None else 0
            except (TypeError, ValueError, OverflowError):
                return 0

        local_windows = self.list_windows()
        # Snapshot fresco per identita' controllo in presentazione:
        # le finestre promosse Porta qui possono essere pending al
        # primo avvistamento, l'identita' self no (v48).
        self._fresh_windows_snapshot = list(local_windows or [])
        if annotate_windows is not None:
            try:
                local_windows = annotate_windows(local_windows)
            except Exception:
                pass
        by_handle = {safe_int(w.get("native_handle")): w
                     for w in uia_windows
                     if isinstance(w, dict)
                     and safe_int(w.get("native_handle"))}
        merged: list[dict[str, Any]] = []
        seen_handles: set[int] = set()
        seen_shapes: set[tuple[Any, ...]] = set()
        for win in local_windows:
            handle = safe_int(win.get("native_handle"))
            if handle and handle in seen_handles:
                continue
            # Handle 0 = identità sconosciuta, non un'identità
            # condivisa: registrarlo faceva sparire ogni finestra
            # senza handle dopo la prima.
            if handle:
                seen_handles.add(handle)
            extra = by_handle.pop(handle, {})
            # v38: copia Win32 fresca autorita': carried/age/movable
            # dell'extra UIA non la rendono stale/non-movibile.
            # v44: campi freschi Win32/annotate vincono; extra UIA
            # solo per chiavi assenti nel fresco.
            item = {**extra, **win}
            if handle:
                item["window_key"] = canonical_window_key(handle)
            item["carried_over"] = False
            item["window_age_ms"] = 0
            merged.append(item)
            seen_shapes.add((
                str(item.get("title") or item.get("name") or "").lower(),
                safe_int(item.get("x")), safe_int(item.get("y")),
                safe_int(item.get("width")),
                safe_int(item.get("height"))))
        for win in uia_windows:
            if not isinstance(win, dict):
                continue
            handle = safe_int(win.get("native_handle"))
            if handle and handle in seen_handles:
                continue
            if not handle and getattr(
                    self, "_windows_enumeration_ok", bool(local_windows)):
                # Enumerazione Win32 riuscita = autorita' esistenza:
                # extra UIA senza handle sono ghost Porta qui (v43).
                continue
            if handle and getattr(
                    self, "_windows_enumeration_ok", bool(local_windows)):
                # Win32 fresco = autorita' esistenza: handle UIA
                # assente = finestra chiusa, non rientra (Porta qui
                # stale v34). Senza handle resta dedup forma sotto.
                continue
            shape = (str(win.get("title") or win.get("name") or "").lower(),
                     safe_int(win.get("x")), safe_int(win.get("y")),
                     safe_int(win.get("width")),
                     safe_int(win.get("height")))
            if shape in seen_shapes:
                continue
            # Frame UWP + CoreWindow figlio: handle diversi, stesso
            # titolo e rettangoli quasi coincidenti/contenuti = stessa
            # finestra (duplicati Porta qui Impostazioni v33).
            title_key = shape[0]
            duplicate = False
            for other in merged:
                if str(other.get("title") or other.get("name")
                       or "").lower() != title_key or not title_key:
                    continue
                ox, oy = safe_int(other.get("x")), safe_int(other.get("y"))
                ow = safe_int(other.get("width"))
                oh = safe_int(other.get("height"))
                ix = max(0, min(shape[1] + shape[3], ox + ow)
                         - max(shape[1], ox))
                iy = max(0, min(shape[2] + shape[4], oy + oh)
                         - max(shape[2], oy))
                smaller = max(1, min(shape[3] * shape[4], ow * oh))
                if ix * iy >= 0.5 * smaller:
                    duplicate = True
                    break
            if duplicate:
                continue
            if handle:
                seen_handles.add(handle)
            seen_shapes.add(shape)
            item = dict(win)
            if handle:
                item["window_key"] = canonical_window_key(handle)
            merged.append(item)
        now_s = time.monotonic() if now is None else float(now)
        registry = getattr(self, "_window_registry", None)
        if registry is None:
            registry = self._window_registry = {}
        enumeration_ok = bool(getattr(
            self, "_windows_enumeration_ok", False))
        truncated = (getattr(self, "_windows_total_seen", 0) or 0) > 80
        present: dict[int, dict[str, Any]] = {}
        handle_less: list[dict[str, Any]] = []
        for win in merged:
            h = safe_int(win.get("native_handle"))
            if h:
                present[h] = win
            else:
                handle_less.append(win)
        if enumeration_ok:
            for h, win in present.items():
                entry = registry.get(h)
                if entry is None or (
                        entry.get("absent", 0) > 0
                        and not entry.get("promoted")):
                    entry = {"seen": 0, "absent": 0, "promoted": False,
                             "first_seen_at": now_s,
                             "absent_since": None}
                entry["seen"] = entry.get("seen", 0) + 1
                entry["absent"] = 0
                entry["absent_since"] = None
                entry["last_seen_at"] = now_s
                entry.setdefault("first_seen_at", now_s)
                if not entry.get("promoted") and (
                        (entry["seen"] >= 2
                         and now_s - entry["first_seen_at"] >= 0.8)
                        or entry["seen"] >= 4):
                    entry["promoted"] = True
                    entry["promoted_at"] = now_s
                entry["win"] = win
                registry[h] = entry
                win["registry_seen"] = entry["seen"]
                win["registry_promoted"] = bool(entry["promoted"])
                win["registry_absent"] = 0
        output: list[dict[str, Any]] = []
        carried = 0
        pending = 0
        for h, entry in list(registry.items()):
            if h in present and enumeration_ok:
                if entry.get("promoted"):
                    output.append(present[h])
                else:
                    pending += 1
                continue
            if not entry.get("promoted"):
                if enumeration_ok and not truncated:
                    del registry[h]  # transitoria mai promossa
                else:
                    pending += 1
                continue
            # Promossa assente: isteresi di rimozione.
            if enumeration_ok and not truncated:
                if entry.get("absent", 0) == 0:
                    entry["absent_since"] = now_s
                entry["absent"] = entry.get("absent", 0) + 1
            absent_since = entry.get("absent_since")
            absent_span = (now_s - absent_since
                           if absent_since is not None else 0.0)
            last_seen = entry.get("last_seen_at", now_s)
            if enumeration_ok and not truncated and (
                    (entry.get("absent", 0) >= 2 and absent_span >= 0.8)
                    or entry.get("absent", 0) >= 4
                    or now_s - last_seen > 15.0):
                del registry[h]
                continue
            ghost = dict(entry.get("win") or {})
            if not ghost:
                continue
            ghost["carried_over"] = True
            ghost["window_age_ms"] = int(
                max(0.0, now_s - last_seen) * 1000)
            ghost["foreground"] = False
            ghost["registry_promoted"] = True
            ghost["registry_absent"] = entry.get("absent", 0)
            output.append(ghost)
            carried += 1
        if not enumeration_ok:
            # Scan/enumerazione fallita: finestre fresche UIA senza
            # registro restano visibili, le note carried sopra.
            known = {safe_int(w.get("native_handle")) for w in output}
            for h, win in present.items():
                if h not in known:
                    output.append(win)
        output.extend(handle_less)
        output.sort(key=lambda w: (
            not str(w.get("title") or w.get("name") or "").strip(),
            str(w.get("title") or w.get("name") or "").lower(),
            safe_int(w.get("native_handle"))))
        total_seen = getattr(self, "_windows_total_seen", None)
        self._windows_registry_stats = {
            "windows_presented": len(output),
            "windows_pending": pending,
            "windows_carried": carried,
            "windows_registry": len(registry),
            "windows_cap_omitted": (
                max(0, int(total_seen) - 80)
                if isinstance(total_seen, int) and total_seen > 80
                else 0),
        }
        return output

    def _present_ui_tree(self, cached: dict[str, Any], *,
                         stale: bool,
                         from_cache: bool = False) -> dict[str, Any]:
        """Cache semantica + finestre/Desktop SEMPRE freschi.

        Lo scan UIA può essere in cache (dichiarato con età/stale), ma
        "Porta qui" e i file Desktop non devono mostrare finestre
        chiuse/spostate da secondi: list_windows/desktop sono economici
        e vengono riletti a ogni presentazione.

        v48: nessuna presentazione bypassa esclusione self/dedup.
        Una cache con schema/identita' controllo non correnti viene
        invalidata: elementi vuoti, restano solo finestre Porta qui
        fresche, file Desktop freschi e metadati dichiarati. Una
        cache corrente viene ri-filtrata, deduplicata e ricontata
        (Desktop fonte unica) a ogni presentazione.
        """
        result = copy.deepcopy(cached)
        agent_age_ms = int(max(0.0, time.monotonic()
                               - self._ui_tree_cached_at) * 1000) \
            if self._ui_tree_cached_at else None
        # Età dichiarata dallo scan UIA: mai azzerata dalla presentazione
        # agent (cache hit client ≠ scan appena fatto).
        declared_ages = [result[key] for key in (
            "data_age_ms", "scan_age_ms", "cache_age_ms", "age_ms")
            if isinstance(result.get(key), (int, float))]
        declared_age = max(declared_ages) if declared_ages else None
        candidates = [value for value in (agent_age_ms, declared_age)
                      if isinstance(value, (int, float))]
        age_ms = int(max(candidates)) if candidates else None
        result["stale"] = bool(stale or result.get("stale")
                                or result.get("freshness") in ("stale", "stale-partial")
                                or (age_ms is not None and age_ms > 2500))
        result["cache_age_ms"] = age_ms
        result["scan_age_ms"] = age_ms
        result["age_ms"] = age_ms
        scanned_at_ms = result.get("scanned_at_ms")
        result["scanned_at"] = (
            scanned_at_ms / 1000.0
            if isinstance(scanned_at_ms, (int, float)) and scanned_at_ms
            else (self._ui_scanned_at or None))
        # Finestre fresche prima del filtro self: l'identita' del
        # pannello corrente e' quella Win32 appena letta.
        uia_windows = result.get("_uia_windows") or result.get(
            "windows") or []
        result["windows"] = self._merge_windows(list(uia_windows))
        stats = getattr(self, "_windows_registry_stats", {}) or {}
        result["windows_shown"] = len(result["windows"])
        result["windows_pending"] = int(stats.get("windows_pending") or 0)
        result["windows_carried"] = int(stats.get("windows_carried") or 0)
        result["windows_cap_omitted"] = int(
            stats.get("windows_cap_omitted") or 0)
        result["windows_total"] = (
            result["windows_shown"] + result["windows_pending"]
            + result["windows_cap_omitted"])
        result["windows_omitted"] = (
            result["windows_pending"] + result["windows_cap_omitted"])
        result["windows_cap"] = getattr(self, "_windows_cap", 80)
        result["windows_truncated"] = bool(
            result["windows_cap_omitted"])
        result["windows_scanned_at"] = time.time()
        result["windows_fresh"] = True  # list_windows appena letto
        enum_ok = bool(getattr(self, "_windows_enumeration_ok", True))
        result["windows_complete"] = enum_ok
        result["windows_enumeration_ok"] = enum_ok
        result["windows_authority"] = "win32-fresh" if enum_ok else "unavailable"
        result.pop("_uia_windows", None)
        # --- sanitize / invalidazione cache v48 -------------------
        def safe_int(value: Any) -> int:
            try:
                return int(float(value)) if value is not None else 0
            except (TypeError, ValueError, OverflowError):
                return 0
        fresh_windows = list(
            getattr(self, "_fresh_windows_snapshot", []) or []) \
            + list(result["windows"])
        fresh_control = {
            safe_int(w.get("native_handle"))
            for w in fresh_windows if isinstance(w, dict) and (
                w.get("is_control_window")
                or w.get("is_control_browser")
                or "muse//control" in str(
                    w.get("title") or w.get("name") or "").lower())}
        fresh_control.discard(0)
        identity = result.get("scan_identity")
        cached_control = set()
        if isinstance(identity, dict):
            for value in identity.get("control_handles") or []:
                cached_control.add(safe_int(value))
            cached_control.discard(0)
        invalid_reason = ""
        if from_cache and result.get("scan_schema") != \
                _SCAN_SCHEMA_VERSION:
            invalid_reason = (
                "scan cache schema non corrente "
                f"({result.get('scan_schema')!r} != "
                f"{_SCAN_SCHEMA_VERSION}): elementi scartati")
        elif from_cache and cached_control and \
                fresh_control != cached_control:
            invalid_reason = (
                "identita' finestra controllo cambiata: "
                "cache scan invalidata, elementi scartati")
        raw_elements = [e for e in (result.get("elements") or [])
                        if isinstance(e, dict)]
        if invalid_reason:
            result["cache_invalidated"] = True
            result["cache_invalidated_reason"] = invalid_reason
            result["cache_invalidated_dropped"] = len(raw_elements)
            elements = []
            extra_self = 0
            extra_dup = 0
            with self.state_lock:
                # Mai ripresentare la stessa cache vecchia: la
                # prossima richiesta riscansiona.
                if getattr(self, "_ui_tree_cache", None) is cached:
                    self._ui_tree_cache = None
        else:
            # Filtro self con finestre fresche + handle dichiarati
            # dallo scan, poi dedup marker/prefissi: anche una
            # cache avvelenata non emette self/duplicati.
            control_handles = list(fresh_control) + list(
                result.get("control_handles") or [])
            kept, extra_self = self._filter_self_elements(
                raw_elements, result["windows"],
                foreground_is_control=bool(
                    result.get("foreground_is_control")),
                control_handles=control_handles)
            elements, extra_dup = self._dedup_semantic_elements(kept)
            # Start/Edit offscreen o zero-bounds da cache vecchia:
            # list-renderable e azionabili, mai not_visible (v48).
            for item in elements:
                label = self._clean_display_label(item)
                aid = "".join(
                    ch for ch in str(
                        item.get("automation_id") or "").lower()
                    if ch.isalnum())
                is_start = bool(
                    aid in ("start", "startbutton", "startmenu",
                            "startmenubutton")
                    or (aid.endswith("startbutton")
                        and "restart" not in aid)
                    or (label.lower() in ("start", "avvio")
                        and str(item.get("role") or "") in (
                            "Button", "SplitButton", "Custom")))
                is_edit = str(item.get("role") or "") in (
                    "Edit", "Document", "ComboBox")
                if (is_start or is_edit) and label and \
                        item.get("enabled", True) and \
                        not item.get("password") and \
                        not item.get("read_only"):
                    item["actionable"] = True
                    if not item.get("renderable"):
                        item["renderable"] = True
                        item["render_mode"] = "list"
                        warnings = list(
                            item.get("render_warnings") or [])
                        for blocker in item.get(
                                "render_blockers") or []:
                            if blocker not in warnings and blocker \
                                    in ("offscreen", "zero_bounds",
                                        "outside_virtual_screen"):
                                warnings.append(blocker)
                        item["render_warnings"] = warnings
                        item["render_blockers"] = []
        result["elements"] = elements
        # Conteggi ricontati dalle componenti presentate: invariante
        # raw = mostrati + duplicati + self + Desktop UIA omessi.
        duplicates_total = safe_int(
            result.get("duplicates_removed")) + extra_dup
        self_excluded = safe_int(
            result.get("self_excluded")) + extra_self
        desktop_shown, desktop_omitted, desktop_total = \
            self._desktop_list_counts(elements, result)
        result["duplicates_removed"] = duplicates_total
        result["agent_duplicates_removed"] = extra_dup
        result["self_excluded"] = self_excluded
        result["desktop_list_shown"] = desktop_shown
        result["desktop_list_omitted"] = desktop_omitted
        result["desktop_list_total"] = desktop_total
        result["element_count"] = len(elements)
        result["presented_count"] = len(elements)
        result["shown"] = len(elements)
        result["emitted_raw_count"] = (
            len(elements) + duplicates_total + self_excluded)
        result["raw_count"] = (
            result["emitted_raw_count"] + desktop_omitted)
        if not isinstance(result.get("scan_raw_count"),
                          (int, float)):
            result["scan_raw_count"] = result["raw_count"]
        result["omitted"] = (
            duplicates_total + self_excluded + desktop_omitted)
        result["omitted_total"] = result["omitted"]
        result["total"] = result["raw_count"]
        result["known_total"] = result["raw_count"]
        diagnostics = dict(result.get("diagnostics") or {})
        by_source: dict[str, int] = {}
        by_role: dict[str, int] = {}
        for item in elements:
            by_source[str(item.get("source") or "?")] = \
                by_source.get(str(item.get("source") or "?"), 0) + 1
            by_role[str(item.get("role") or "?")] = \
                by_role.get(str(item.get("role") or "?"), 0) + 1
        diagnostics.update({
            "by_source": by_source, "by_role": by_role,
            "presented": len(elements),
            "renderable": sum(
                1 for e in elements if e.get("renderable")),
            "duplicates_removed": duplicates_total,
            "self_excluded": self_excluded,
            "desktop_list_shown": desktop_shown,
            "desktop_list_omitted": desktop_omitted,
            "desktop_list_total": desktop_total,
            "omitted_total": result["omitted_total"],
            "known_total": result["known_total"],
            "raw_count": result["raw_count"],
            "emitted_raw_count": result["emitted_raw_count"],
        })
        if invalid_reason:
            diagnostics["cache_invalidated"] = True
            diagnostics["cache_invalidated_dropped"] = \
                result["cache_invalidated_dropped"]
        result["diagnostics"] = diagnostics
        # Desktop file freschi, conteggi separati e coerenti:
        # desktop_* legacy = file, desktop_list_* = UIA (v48).
        result["desktop_files"] = self.desktop_files()
        result["desktop_files_total"] = len(result["desktop_files"])
        result["desktop_files_shown"] = len(result["desktop_files"])
        result["desktop_files_omitted"] = 0
        result["desktop_total"] = result["desktop_files_total"]
        result["desktop_shown"] = result["desktop_files_shown"]
        result["desktop_omitted"] = result["desktop_files_omitted"]
        result["desktop_omitted_reason"] = ""
        result["desktop_list_omitted_reason"] = (
            "Desktop UIA omessi da budget/cap"
            if desktop_omitted else "")
        # v38: complete mai su stale/invalidated/data vecchia.
        if not elements:
            result["empty_scan"] = True
        if result.get("error") or result["stale"] or \
                result.get("empty_scan") or \
                result.get("invalidated_during_scan") or \
                invalid_reason or \
                (age_ms is not None and age_ms > 2500):
            result["complete"] = False
            result["scan_complete"] = False
            reasons = []
            if invalid_reason:
                reasons.append(invalid_reason)
            if age_ms is not None and age_ms > 2500:
                reasons.append(
                    f"scan UI vecchio/stale (eta' {age_ms} ms)")
            if result.get("empty_scan"):
                reasons.append(
                    "scan UIA vuoto 0/0: diagnosi nei dettagli")
            result["incomplete_reason"] = (
                str(result.get("error") or "")
                or "; ".join(reasons)
                or f"scan UI vecchio (eta' {age_ms} ms)")
        # last_external da finestra foreground fresca, se presente.
        for win in result["windows"]:
            title = str(win.get("title") or "")
            lowered = title.lower()
            if win.get("foreground") and title and \
                    "muse//control" not in lowered:
                with self.state_lock:
                    self._last_external_window = {
                        "title": title,
                        "native_handle": int(
                            win.get("native_handle") or 0),
                        "x": int(win.get("x") or 0),
                        "y": int(win.get("y") or 0),
                        "width": int(win.get("width") or 0),
                        "height": int(win.get("height") or 0),
                        "process_name": str(
                            win.get("process_name") or ""),
                        "remembered_at": time.time(),
                    }
                break
        with self.state_lock:
            result["last_external_window"] = self._last_external_window
        return result

    def ui_tree(self, force: bool = False,
                budget_ms: int | None = None) -> dict[str, Any]:
        """Return a compact semantic tree of visible Windows controls.

        This is the desktop equivalent of a web page DOM: names, roles,
        bounds, values and available patterns, without reading pixels.
        Lo scan UIA è cachato brevemente (età e stale dichiarati);
        finestre e Desktop sono sempre freschi a ogni risposta.
        """
        # Un solo livello di cache (UIAClient, fresh 0,6 s): il doppio
        # strato agent+UIA rendeva lo stale quasi permanente in pagina.
        if self.uia_client is not None:
            # Singleflight: agganciati allo scan in volo (budget ~2,2 s)
            # invece di servire stale forzato a 0,25 s.
            if not self._ui_scan_lock.acquire(timeout=max(0.8, min(2.0, ((budget_ms or 1500) / 1000.0) + 0.5))):
                # Scan gia' in corso: non accodare richieste per
                # secondi (RTT 9 s v33). Cache dichiarata stale e
                # complete=false, oppure errore incompleto onesto.
                with self.state_lock:
                    cache = self._ui_tree_cache
                if cache:
                    return self._present_ui_tree(
                        cache, stale=True, from_cache=True)
                return {"supported": True, "elements": [],
                        "complete": False, "scan_complete": False,
                        "stale": True, "truncated": True,
                        "incomplete_reason": "scan UI in corso",
                        "error": "scan UI in corso: riprova",
                        "raw_count": 0, "element_count": 0,
                        "duplicates_removed": 0,
                        "windows": self._merge_windows([]),
                        "desktop_files": self.desktop_files()}
            try:
                return self._scan_ui_tree_locked(force=force, budget_ms=budget_ms)
            finally:
                self._ui_scan_lock.release()
        now = time.monotonic()
        with self.state_lock:
            cache = self._ui_tree_cache; cached_at = self._ui_tree_cached_at
        # Cache schema vecchio: mai presentata, rescan subito (v48).
        if cache and cache.get("scan_schema") != _SCAN_SCHEMA_VERSION:
            with self.state_lock:
                if self._ui_tree_cache is cache:
                    self._ui_tree_cache = None
            cache = None
        if cache and not force and now - cached_at < 0.6:
            return self._present_ui_tree(
                cache, stale=False, from_cache=True)
        with self._ui_scan_lock:
            return self._scan_ui_tree_locked(force=force, budget_ms=budget_ms)

    def _scan_ui_tree_locked(self, force: bool = False,
                               budget_ms: int | None = None) -> dict[str, Any]:
        with self.state_lock:
            generation_at_start = getattr(self, "_ui_generation", 0)
        if self.uia_client is not None:
            try:
                try:
                    result = self.uia_client.tree(
                        force_refresh=force, budget_ms=budget_ms)
                except TypeError:
                    try:
                        result = self.uia_client.tree(
                            force_refresh=force)
                    except TypeError:
                        result = self.uia_client.tree()
            except Exception as exc:  # worker morto: dichiara, non 500
                result = {"supported": False, "platform": platform.system(),
                          "elements": [], "focused": None,
                          "error": f"{type(exc).__name__}: {exc}"}
        elif platform.system() != "Windows":
            result = {"supported": False, "platform": platform.system(),
                      "elements": [], "focused": None,
                      "error": "UI Automation disponibile solo su Windows"}
        else:
            module_error = str((MODULE_ERRORS or {}).get("muse_uia") or
                               "muse_uia non importato")
            result = {"supported": False, "platform": platform.system(),
                      "elements": [], "focused": None, "source": "none",
                      "error": "UIA non disponibile: " + module_error,
                      "error_full": module_error,
                      "error_kind": "unavailable",
                      "diagnosis": "modulo muse_uia non caricato; nessuna implementazione legacy usata",
                      "attempts": []}
        result = dict(result)
        raw_elements = [item for item in (result.get("elements") or [])
                        if isinstance(item, dict)]
        # Self-scan escluso sempre lato agent (salvo pin esplicito,
        # che lo scan non ha): pannello/Brave controllo mai elementi.
        raw_elements, agent_self_excluded = self._filter_self_elements(
            raw_elements, result.get("windows") or [],
            foreground_is_control=bool(
                result.get("foreground_is_control")),
            control_handles=result.get("control_handles"))
        elements, agent_removed = self._dedup_semantic_elements(raw_elements)
        # Monitor proprietario da centro bounds: shell/Volume/Start
        # dell'altro monitor non devono finire nella riserva lista
        # del monitor mostrato (collocazione sbagliata v41).
        monitors = result.get("monitors") or []
        if not monitors:
            try:
                monitors = self.list_monitors_action(refresh=False).get(
                    "monitors") or []
            except Exception:
                monitors = []
        for item in elements:
            try:
                cx = int(item.get("x") or 0) + int(item.get("width") or 0) // 2
                cy = int(item.get("y") or 0) + int(item.get("height") or 0) // 2
            except Exception:
                continue
            if not item.get("width") or not item.get("height"):
                item.setdefault("owner_monitor", None)
                continue
            owner = None
            for mon in monitors:
                if not isinstance(mon, dict):
                    continue
                left = int(mon.get("left") or 0); top = int(mon.get("top") or 0)
                width = int(mon.get("width") or 0); height = int(mon.get("height") or 0)
                if left <= cx < left + width and top <= cy < top + height:
                    owner = mon.get("number")
                    break
            item["owner_monitor"] = owner
        result["scan_budget_ms"] = budget_ms
        result["elements"] = elements
        # Conteggi coerenti: raw = prima di ogni dedup noto,
        # element_count = mostrati, duplicates_removed = raw - mostrati.
        # Invariante conteggi: raw_count = element_count +
        # duplicates_removed, sempre. diagnostics ricalcolata
        # sull'elenco finale presentato.
        duplicates_total = int(result.get("duplicates_removed") or 0) \
            + agent_removed
        self_excluded = int(result.get("self_excluded") or 0) \
            + agent_self_excluded
        # Desktop UIA fonte unica v48: shown sulla lista finale,
        # omitted dichiarato mai-emesso (o derivato da totale
        # dichiarato), totale = shown + omitted. Mai shown stale
        # con totale fresco (Desktop 0/14) ne' omitted perso.
        desktop_shown, desktop_omitted, desktop_total = \
            self._desktop_list_counts(elements, result)
        # Invariante v47 unica: raw noto = mostrati + duplicati +
        # self esclusi + Desktop UIA omessi. emitted_raw_count e'
        # il sottoinsieme emesso prima degli omessi mai emessi.
        emitted_raw_count = len(elements) + duplicates_total + self_excluded
        omitted_total = duplicates_total + self_excluded + desktop_omitted
        raw_count = len(elements) + omitted_total
        result["emitted_raw_count"] = emitted_raw_count
        result["raw_count"] = raw_count
        result["scan_raw_count"] = raw_count
        result["element_count"] = len(elements)
        result["presented_count"] = len(elements)
        result["shown"] = len(elements)
        result["total"] = len(elements) + omitted_total
        result["known_total"] = result["total"]
        result["self_excluded"] = self_excluded
        result["desktop_list_shown"] = desktop_shown
        result["desktop_list_omitted"] = desktop_omitted
        result["desktop_list_total"] = desktop_total
        result["omitted"] = omitted_total
        reasons_omitted = []
        if duplicates_total:
            reasons_omitted.append("duplicati rimossi")
        if self_excluded:
            reasons_omitted.append("pannello controllo escluso")
        if desktop_omitted:
            reasons_omitted.append("Desktop omessi da budget/cap")
        result["omitted_reason"] = "; ".join(reasons_omitted)
        empty_scan = bool(platform.system() == "Windows" and not elements)
        if empty_scan:
            result["empty_scan"] = True
            result["supported"] = False if not result.get("windows") else result.get("supported", True)
            result.setdefault("error_kind", "empty_scan")
            if not result.get("error"):
                result["error"] = ("Scan UIA vuoto 0/0 su desktop Windows: "
                                   "worker/one-shot non hanno prodotto controlli")
            result.setdefault("error_full", result.get("error"))
            result.setdefault("diagnosis",
                              "empty_scan: fallback worker/one-shot e attempts nei dettagli")
        truncated = bool(result.get("truncated")
                         or result.get("is_partial") or empty_scan)
        supported = result.get("supported") is not False
        result["truncated"] = truncated
        result["is_partial"] = truncated
        declared_age = None
        for _age_key in ("data_age_ms", "scan_age_ms", "cache_age_ms",
                         "age_ms"):
            if isinstance(result.get(_age_key), (int, float)):
                declared_age = result[_age_key]
                break
        hard_reasons = result.get("hard_truncation_reasons") or []
        result["scan_complete"] = bool(
            supported and not truncated and not hard_reasons
            and not result.get("error")
            and not result.get("stale")
            and not result.get("invalidated_during_scan")
            and not empty_scan
            and not (isinstance(declared_age, (int, float))
                     and declared_age > 2500)
            and result.get("scan_complete", True))
        result["complete"] = result["scan_complete"]
        if not result["complete"] and not result.get(
                "incomplete_reason"):
            result["incomplete_reason"] = (
                str(result.get("error") or "")
                or (", ".join(str(r) for r in hard_reasons)
                    if hard_reasons else "")
                or "scan UI parziale/troncato")
        elif result["complete"]:
            result["incomplete_reason"] = ""
        result["agent_duplicates_removed"] = agent_removed
        result["duplicates_removed"] = duplicates_total
        diagnostics = dict(result.get("diagnostics") or {})
        diagnostics["renderable"] = sum(
            1 for e in elements if e.get("renderable"))
        by_source: dict[str, int] = {}
        by_role: dict[str, int] = {}
        for e in elements:
            by_source[str(e.get("source") or "?")] = \
                by_source.get(str(e.get("source") or "?"), 0) + 1
            by_role[str(e.get("role") or "?")] = \
                by_role.get(str(e.get("role") or "?"), 0) + 1
        diagnostics["by_source"] = by_source
        diagnostics["by_role"] = by_role
        diagnostics["presented"] = len(elements)
        diagnostics["self_excluded"] = self_excluded
        diagnostics["desktop_list_shown"] = desktop_shown
        diagnostics["desktop_list_omitted"] = desktop_omitted
        diagnostics["desktop_list_total"] = desktop_total
        diagnostics["omitted_total"] = omitted_total
        diagnostics["known_total"] = result["known_total"]
        diagnostics["raw_count"] = raw_count
        diagnostics["emitted_raw_count"] = emitted_raw_count
        diagnostics["self_excluded"] = self_excluded
        diagnostics["duplicates_removed"] = duplicates_total
        result["diagnostics"] = diagnostics
        # Snapshot versionata: generazione/timestamp/vista dichiarati,
        # cache = snapshot, mai albero vivo spacciato per fresco.
        self._ui_snapshot_generation = getattr(
            self, "_ui_snapshot_generation", 0) + 1
        # Timbro cache v48: schema + identita' (monitor/controllo)
        # sotto cui questo snapshot puo' essere ripresentato.
        result["scan_schema"] = _SCAN_SCHEMA_VERSION
        identity = result.get("scan_identity")
        if not isinstance(identity, dict):
            identity = {}
        control_handles = set()
        for value in result.get("control_handles") or []:
            try:
                control_handles.add(int(float(value)))
            except (TypeError, ValueError, OverflowError):
                pass
        for win in result.get("windows") or []:
            if isinstance(win, dict) and (
                    win.get("is_control_window")
                    or win.get("is_control_browser")
                    or "muse//control" in str(
                        win.get("title") or "").lower()):
                try:
                    control_handles.add(
                        int(float(win.get("native_handle") or 0)))
                except (TypeError, ValueError, OverflowError):
                    pass
        control_handles.discard(0)
        identity = dict(identity)
        identity.setdefault("schema", _SCAN_SCHEMA_VERSION)
        if control_handles:
            identity["control_handles"] = sorted(control_handles)
        if monitors and not identity.get("monitors"):
            identity["monitors"] = [
                [int(m.get("left", m.get("x", 0)) or 0),
                 int(m.get("top", m.get("y", 0)) or 0),
                 int(m.get("width") or 0),
                 int(m.get("height") or 0)]
                for m in monitors if isinstance(m, dict)]
        result["scan_identity"] = identity
        result["snapshot"] = {
            "generation": self._ui_snapshot_generation,
            "scan_schema": _SCAN_SCHEMA_VERSION,
            "view": "raw+control (worker)",
            "scope": "desktop top-level + shell/menu/popup/foreground",
            "stale": bool(result.get("stale")),
            "scan_age_ms": result.get("scan_age_ms"),
        }
        result["_uia_windows"] = list(result.get("windows") or [])
        for item in elements:
            if item.get("source") == "foreground" and int(item.get("depth", 0)) == 0:
                title = str(item.get("name") or "")
                lowered = title.lower()
                if title and "muse//control" not in lowered:
                    with self.state_lock:
                        self._last_external_window = {
                            "title": title,
                            "native_handle": int(item.get("native_handle") or 0),
                            "x": int(item.get("x") or 0),
                            "y": int(item.get("y") or 0),
                            "width": int(item.get("width") or 0),
                            "height": int(item.get("height") or 0),
                            "remembered_at": time.time(),
                        }
                break
        # Timestamp scan dal client UIA se dichiarati: un cache hit
        # vecchio non diventa "appena scansionato" lato agent.
        declared_age_ms = result.get("cache_age_ms",
                                     result.get("age_ms"))
        scanned_at_ms = result.get("scanned_at_ms")
        if result.get("error") or empty_scan:
            digest = hashlib.sha256(str(result.get("error_full") or
                                        result.get("error") or "").encode(
                                            "utf-8", "replace")).hexdigest()
            now_audit = time.monotonic()
            if digest != getattr(self, "_last_uia_audit_hash", "") or \
                    now_audit - getattr(self, "_last_uia_audit_at", 0) > 60:
                self._last_uia_audit_hash = digest
                self._last_uia_audit_at = now_audit
                try:
                    self.audit("uia_scan_empty" if empty_scan else
                               "uia_scan_failed", {
                                   "error": result.get("error"),
                                   "error_full": result.get("error_full"),
                                   "error_kind": result.get("error_kind"),
                                   "source": result.get("source"),
                                   "attempts": result.get("attempts"),
                                   "diagnosis": result.get("diagnosis"),
                                   "diagnostics": result.get("diagnostics"),
                               })
                except Exception:
                    pass
        with self.state_lock:
            invalidated = getattr(self, "_ui_generation", 0) != \
                generation_at_start
            if invalidated:
                # Azione durante lo scan: albero pre-azione mai
                # ricacheato (ghost resurretati), dichiarato.
                result["invalidated_during_scan"] = True
                result["complete"] = False
                result["scan_complete"] = False
                result["incomplete_reason"] = (
                    "scan invalidato durante la lettura")
            elif not empty_scan and not result.get("error"):
                self._ui_tree_cache = result
            if isinstance(declared_age_ms, (int, float)) \
                    and declared_age_ms > 0:
                self._ui_tree_cached_at = time.monotonic() \
                    - declared_age_ms / 1000.0
            else:
                self._ui_tree_cached_at = time.monotonic()
            self._ui_scanned_at = (
                scanned_at_ms / 1000.0
                if isinstance(scanned_at_ms, (int, float))
                and scanned_at_ms else time.time())
        return self._present_ui_tree(
            result, stale=bool(result.get("stale")))

    def _refresh_ui_tree(self) -> None:
        try:
            with self._ui_scan_lock:
                self._scan_ui_tree_locked()
        except Exception:
            pass
        finally:
            with self.state_lock:
                self._ui_refreshing = False

    def _invalidate_ui_cache(self) -> None:
        """Invalida cache agent E client UIA, preservando l'età scan.

        ``_ui_tree_cached_at``/``_ui_scanned_at`` NON si azzerano: sono
        l'età dell'ultimo scan reale e devono restare dichiarabili finché
        un nuovo scan non li sostituisce.
        """
        with self.state_lock:
            self._ui_generation = getattr(
                self, "_ui_generation", 0) + 1
            self._ui_tree_cache = None
            self._desktop_cache = None
        client = getattr(self, "uia_client", None)
        invalidate = getattr(client, "invalidate_cache", None)
        if callable(invalidate):
            try:
                invalidate()
            except Exception:
                pass
