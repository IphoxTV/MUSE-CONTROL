#!/usr/bin/env python3
"""Persistent Windows UI Automation client for MUSE//CONTROL.

This module is deliberately standalone and importable on Linux. It does not
open ports, take screenshots, scroll, or delete anything (its worker
script is cached as a temp .ps1: -EncodedCommand would exceed the
Windows command-line limit, WinError 206). On
Windows it keeps one PowerShell worker alive and talks to it over
stdin/stdout using one JSON object per line, instead of paying PowerShell
startup + ``Add-Type`` compilation for every tree poll and every invoke.

Public API
----------
``UIAClient.tree()``
    Return the semantic UI tree (menus, primary *and secondary* taskbars,
    shell, foreground window, desktop list, other top-level windows).
    Cached stale-while-revalidate: fresh for ``fresh_ttl`` seconds, then
    served stale while one background refresh runs, up to ``stale_ttl``.
    Never raises for platform/transport problems; it returns a dict with
    ``supported=False`` and ``error`` (same shape the agent already uses).

``UIAClient.invoke(name, role, automation_id, ...)``
    Semantically activate one control (Invoke / ExpandCollapse /
    SelectionItem / Toggle / LegacyIAccessible default action, focus only
    as a declared last resort). Raises :class:`UIAError` on failure.
    Ambiguous matches are refused with the candidate list instead of
    blindly activating the first same-named control.

``UIAClient.ping()`` / ``status()`` / ``invalidate_cache()`` / ``close()``
    Health, introspection, cache control, worker shutdown. ``close()``
    stops the worker; the client stays reusable and restarts it on demand.

``find_elements(tree, name=..., role=..., automation_id=...)``
    Pure-Python filtering of a tree dict; works (and is tested) on Linux.

Safety rules baked in
---------------------
* ``tree`` is idempotent: transport failure -> restart worker -> retry
  once -> one-shot PowerShell fallback, all inside one total deadline.
  A tree timeout is not retried and does not fall back (the rescan
  would be slower than the scan that timed out); stale cache is served
  instead when available.
* ``invoke`` is *not* idempotent: once the request has been written to a
  worker (or a one-shot process has started), a timeout/EOF is reported
  as ambiguous and is **never** retried or sent to the fallback, because
  the action may already have fired (a toggle or a destructive button
  must not fire twice). The one-shot fallback is used only when the
  worker could not be started at all, i.e. provably before sending.
* Deterministic worker errors (not found, ambiguous, disabled) never
  trigger the fallback either: a second process would find the same UI.
* Password field values are redacted in the tree; other values are
  truncated. VirtualizedItem.Realize is used for shell/menu items; ``ScrollItemPattern`` is intentionally not used.
* Repeated worker failures open a cooldown window during which requests
  go straight to the one-shot fallback instead of respawning PowerShell
  on every poll.

Tree results are post-processed in Python, by construction:

* semantic duplicates (same role, name, bounds and automation_id, as
  produced when the MSAA and UIA proxies or overlapping scopes report
  the same control) are merged, keeping the highest-priority scope but
  upgrading its geometry/state from any better copy (the first copy of
  an opening menu is often the offscreen/zero-bounds one). Distinct
  runtime ids inside the same scope are distinct controls and are
  never merged, even on identical placeholder bounds. The survivor
  declares ``duplicate_count`` and every ``sources`` entry;
  ``raw_count`` is the pre-dedup count, ``duplicates_removed`` the
  difference, and ``diagnostics`` explains renderability.
* renderability is two-mode: ``render_mode="overlay"`` needs a label,
  valid bounds and an on-screen rectangle inside the virtual screen;
  ``render_mode="list"`` is for labelled, actionable menu/popup/shell
  controls whose geometry is missing/offscreen/outside the shown
  monitor -- semantic invoke does not need geometry, so an open
  desktop/Start menu must not vanish from the page just because XAML
  reported ``offscreen`` or an empty rectangle. Hard failures stay in
  ``render_blockers``; geometry problems that list mode survives are
  ``render_warnings``. Elements also carry ``bounds_valid``,
  ``center_x``/``center_y``, ``inside_virtual_screen`` and
  ``monitor_index`` (from the worker's monitor enumeration), and the
  tree carries ``monitors``/``virtual_screen``.
* a partial/degraded scan (truncated, collapsed renderable count, or
  an empty window list after a good scan) never zeroes the UI: it is
  merged over the last good tree with hysteresis -- missing elements
  and windows are carried for a few seconds, flagged
  ``carried_over`` with their age -- while a complete scan is trusted
  immediately (a closed menu really disappears). Every presented tree
  declares ``scanned_at_ms``, ``age_ms``, ``data_age_ms``,
  ``freshness`` (fresh/partial/stale/stale-partial/none),
  ``is_partial`` and ``scan_seq`` so the page can show data age
  instead of presenting stale scans as live.
* ``windows`` lists every top-level window, Brave included: the
  control browser is flagged (``is_control_browser`` /
  ``is_control_window``, ``movable=False`` by default, ``external``
  kept for compatibility) instead of being silently dropped, so the
  "Porta qui" list can show it as non-movable. :func:`annotate_windows`
  applies the same flags to window dicts from any source.
* collection is budget-bound: the worker receives ``budget_ms`` and
  truncates phases with declared ``truncation_reasons`` instead of
  blocking for seconds; Python enforces one total deadline across
  worker retry and one-shot fallback, and never retries a tree
  timeout (a one-shot rescan is slower, not faster).

v30 audit hardening: password redaction is checked before any
value/text pattern (and again in Python); coordinate clicks are one
atomic ``SendInput`` with a compensative LEFTUP only if the down
landed without the up; walker/root are recreated every scan/invoke
and on empty root; every sibling/cap truncation is declared and
stops the sibling walk; PowerShell runs ``-STA`` (worker and
one-shot) with the DPI-awareness outcome in tree debug; PS dedup
keeps the best copy in place and Python never merges distinct
runtime ids on empty bounds, even across scopes; labelled
MenuItem/ListItem and label+id Custom/SplitButton shell controls
render in list mode without patterns, and Start identity is not
only the exact ``StartButton`` id; shell surfaces have per-surface
caps with reserves for later surfaces and top-level enumeration is
deadline-bound; Win11 SearchHost/Widgets shell surfaces and
basename-normalized process names (Brave included) are recognized,
with name/title caps at the source; invoke uses selective FindAll,
rescans on ``found == 0``, tries later scopes on disabled/throw,
bounds every phase by its deadline, and detects Start via
foreground/focus as well as visibility; worker startup/stop are
deadline-bound with all pipes closed and a bounded line queue; one
refresh flag single-flights background and force refreshes;
timeouts must be finite; carried-window age accumulates coherently;
the temp worker script is staged under a unique name and reused
only after hash verification.

v33 battery fixes: expandable menu items (``Nuovo`` and friends) are
expanded semantically before any Invoke/coordinate click, and a new
``hover()`` operation opens submenus without clicking at all -- a
covered item or a stale rectangle can no longer fire the adjacent
entry, because the coordinate fallback now hit-tests the *element*
under each candidate point (``AutomationElement.FromPoint``), not
just its root window. Start recovery treats a stale runtime id /
reclassified role (Button vs Custom) as a hint to re-resolve, retries
once on a fresh root when nothing has acted yet, verifies the toggle
with foreground/focus process signals and a minimum wait before any
fallback click, and tries the next pattern only while the state is
provably unchanged. Closed/cloaked shell hosts are not walked (no
ghost Start items), shell/menu surfaces missing from the UIA root
children are recovered from EnumWindows, unnamed Custom/ListItem
shell entries take their label from a bounded child-text peek, and
planned bulk limits (foreground/desktop-list/reserves) are declared
as soft truncation instead of marking every scan incomplete -- which
also stops partial-scan hysteresis from carrying stale menu/window
ghosts for truncations that never touched those surfaces. Dedup is
stable under bounds jitter and zero-bounds twins (strong-identity or
unique cross-scope merge, overlap-based family merge), and carried
ghosts are matched by identity counts, not exact bounds.

Integration note: ``agent.py`` owns one long-lived ``UIAClient``,
``tree()`` behind ``/api/ui-tree`` and ``invoke()`` behind
``semantic_invoke``, mapping :class:`UIAError` to ``AgentError``.
``hover()``/``semantic_hover`` share the invoke transport with
``mode="hover"`` so the agent can open submenus semantically.
"""

from __future__ import annotations

import copy
import hashlib
import math
import tempfile
import json
import os
import platform
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from muse_ps_registry import record_powershell_payload

__all__ = [
    "UIAClient",
    "UIAError",
    "UIATimeoutError",
    "UIAUnavailableError",
    "find_elements",
    "dedupe_elements",
    "filter_self_elements",
    "annotate_windows",
    "classify_window",
    "merge_partial_tree",
    "build_worker_script",
    "SCAN_SCHEMA_VERSION",
]

#: Machine-readable error kinds, shared by the worker script and Python.
#: Anything outside this set is coerced to ``"error"`` with the original
#: message preserved, so a stray ``kind|message``-looking exception text
#: can never invent a new kind.
ERROR_KINDS = frozenset({
    "error", "not_found", "ambiguous", "not_enabled", "no_pattern",
    "invalid_request", "transport", "timeout", "unavailable", "closed",
    # The pinned runtime id no longer resolves and no name/aid was
    # given to re-resolve by: caller should re-scan, not re-click.
    "stale_reference", "empty_scan", "physical_not_armed",
    "password", "read_only", "verify_failed",
})

#: Roles the page can render as semantic controls (mirror of page.html
#: ``SEMANTIC_ROLES``); used only for the renderable diagnostics.
RENDERABLE_ROLES = frozenset({
    "Menu", "MenuItem", "MenuBar", "Button", "SplitButton", "Edit",
    "Document", "List", "ListItem", "Tree", "TreeItem", "Tab",
    "TabItem", "CheckBox", "RadioButton", "ComboBox", "Hyperlink",
    "Text", "DataItem", "Custom",
})

#: Patterns that make a control semantically activatable without geometry.
ACTIONABLE_PATTERNS = frozenset({
    "Invoke", "ExpandCollapse", "SelectionItem", "Toggle",
    "LegacyIAccessible",
})
#: Editable roles are actionable via Value/Text (semantic_set_value /
#: focus), not via Invoke: excluding them made every Edit vanish from
#: the page overlay (v42: Edit spariscono).
EDITABLE_ROLES = frozenset({"Edit", "Document", "ComboBox"})

#: Scopes whose labelled actionable controls stay renderable in list
#: mode even with broken geometry: open menus/popups, the shell
#: (taskbar/Start), the focused element and the next-foreground app
#: (foreground is the control panel: its Edit/Start copies live in
#: next-foreground and must not vanish as not_visible, v48).
#: Foreground/desktop-list offscreen items are usually virtualized
#: rows and stay hidden.
LIST_RENDER_SOURCES = frozenset({
    "menu", "popup", "shell", "focused", "next-foreground"})

#: Scan cache schema (v48). A cached tree is only servable when it
#: carries this schema AND a scan identity (worker script hash,
#: monitor geometry, control-window identity) matching the current
#: build: a pre-v48 cache bypassed the self-scan exclusion and the
#: dedup, resurrecting panel controls and recursive-prefix
#: duplicates (``Button: voce 2/2``) from stale-cache. Old caches
#: are invalidated wholesale: elements are dropped, only the
#: declared windows (Porta qui) / metadata survive.
SCAN_SCHEMA_VERSION = 51

#: Carry-over (hysteresis) windows for partial scans, in seconds.
CARRY_ELEMENTS_S = 8.0
CARRY_MENU_S = 4.0
CARRY_WINDOWS_S = 15.0

# A worker factory receives (command, script) and returns a Popen-like
# object with stdin/stdout/stderr text streams, poll(), terminate(),
# kill(), wait() and pid. Tests inject a fake Python worker through it.
WorkerFactory = Callable[[list[str], str], Any]
# A one-shot runner receives (request dict, timeout seconds) and returns
# the result dict, raising UIAError on failure.
OneShotRunner = Callable[[dict[str, Any], float], dict[str, Any]]


class UIAError(Exception):
    """UI Automation failure.

    ``kind`` is machine-readable: ``not_found``, ``ambiguous``,
    ``not_enabled``, ``no_pattern``, ``invalid_request``,
    ``transport``, ``timeout``, ``unavailable``, ``closed``.
    ``ambiguous_action`` is True when an invoke may already have fired
    and must not be retried. ``candidates`` lists the matching controls
    for ``kind="ambiguous"``.
    """

    def __init__(
        self,
        message: str,
        *,
        kind: str = "error",
        candidates: list[dict[str, Any]] | None = None,
        ambiguous_action: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.candidates = candidates or []
        self.ambiguous_action = ambiguous_action
        self.details = dict(details or {})
        self.error_full = str(self.details.get("error_full") or message)


class UIATimeoutError(UIAError):
    def __init__(self, message: str, *, ambiguous_action: bool = False) -> None:
        super().__init__(message, kind="timeout", ambiguous_action=ambiguous_action)


class UIAUnavailableError(UIAError):
    def __init__(self, message: str) -> None:
        super().__init__(message, kind="unavailable")


def find_elements(
    tree: dict[str, Any] | list[dict[str, Any]],
    *,
    name: str = "",
    role: str = "",
    automation_id: str = "",
    source: str = "",
    contains: bool = False,
) -> list[dict[str, Any]]:
    """Filter tree elements by name/role/automation_id/source.

    Exact match by default (case-insensitive); ``contains=True`` makes the
    name check a substring check. Empty filters match everything.
    """
    elements = tree.get("elements", []) if isinstance(tree, dict) else tree
    wanted_name = name.strip().lower()
    wanted_role = role.strip().lower()
    wanted_aid = automation_id.strip().lower()
    wanted_source = source.strip().lower()
    matches: list[dict[str, Any]] = []
    for item in elements or []:
        if not isinstance(item, dict):
            continue
        if wanted_role and str(item.get("role", "")).lower() != wanted_role:
            continue
        if wanted_aid and str(item.get("automation_id", "")).lower() != wanted_aid:
            continue
        if wanted_source and str(item.get("source", "")).lower() != wanted_source:
            continue
        if wanted_name:
            # Match the raw name and the display name: a caller asking
            # for "Apri" must find the "&Apri" menu item it rendered.
            names = {
                str(item.get("name", "")).lower(),
                _display_name(item.get("name")).lower(),
                str(item.get("display_name", "")).lower(),
            }
            if contains:
                if not any(wanted_name in n for n in names):
                    continue
            elif wanted_name not in names:
                continue
        matches.append(item)
    return matches


_ROLE_PREFIXES = (
    "Button", "Edit", "MenuItem", "ListItem", "Custom", "SplitButton",
    "ComboBox", "Document", "Text", "Hyperlink", "TabItem", "CheckBox",
    "RadioButton", "TreeItem", "DataItem", "HeaderItem", "Image",
    "Pane", "Window", "Group", "ToolBar", "MenuBar", "StatusBar",
    "ProgressBar", "Slider", "Spinner", "ScrollBar", "Separator",
    "TitleBar", "Thumb", "Calendar", "DataGrid", "List", "Menu",
    "Tree", "Table", "Header", "ToolTip", "HelpText")


def strip_role_prefixes(text: str, role: str = "") -> str:
    """Strip recursive ``Role:`` prefixes (overlay re-import, v44)."""
    out = str(text or "")
    while True:
        m = re.match(r"^([A-Za-z]+):\s+", out)
        if not m or m.group(1) not in _ROLE_PREFIXES:
            return out
        if role and role != "*" and m.group(1).lower() != role.lower():
            return out
        out = out[m.end():]


def _display_name(name: Any, role: str = "") -> str:
    """Human label: strip Win32 ``&`` mnemonics, collapse whitespace."""
    text = " ".join(str(name or "").split())
    text = text.replace("&&", "\0").replace("&", "").replace("\0", "&")
    return strip_role_prefixes(text, role)


def _normalized_label(value: Any) -> str:
    """Identity label (v45): recursive role prefixes of ANY role and
    a trailing duplicate marker (``voce 1/2`` / ``voce 2/2``) are not
    identity. Display keeps them; dedup/selection matching does not,
    so the same control re-imported as ``Button: MenuItem: Apri``,
    ``MenuItem: Apri`` and ``Apri 2/2`` is one identity."""
    text = _display_name(value, "*").lower()
    text = re.sub(r"\s+\d+\s*/\s*\d+\s*$", "", text).strip()
    return re.sub(r"\s+", " ", text)


def _is_self_element(item: dict[str, Any],
                     control_handles: set[int] | None = None,
                     pinned_handle: int = 0,
                     foreground_is_control: bool = False) -> bool:
    """Pannello MUSE//CONTROL / Brave controllo (v45): mai un elemento
    dello scan, salvo handle pinnato esplicitamente dal chiamante.
    Identita' da flag, titolo, handle finestra di controllo, o
    sorgente foreground/focused mentre il foreground e' il pannello
    (il suo DOM non e' semantica desktop)."""
    handle = _int_field(item, "native_handle")
    if pinned_handle and handle == int(pinned_handle):
        return False
    # Start non e' mai self (v48): una copia misclassificata
    # foreground mentre il pannello e' foreground veniva esclusa
    # come DOM del pannello e il fallback restava not_visible.
    if _is_start_element(item) and not (
            handle and control_handles
            and handle in control_handles) and not (
            item.get("is_control_window")
            or item.get("is_control_browser")):
        return False
    if item.get("is_control_window") or item.get("is_control_browser"):
        return True
    for key in ("name", "display_name", "help_text", "title"):
        if "muse//control" in str(item.get(key) or "").lower():
            return True
    if handle and control_handles and handle in control_handles:
        return True
    if foreground_is_control and str(item.get("source") or "") in (
            "foreground", "focused", "window"):
        return True
    # Panel DOM automation ids (``ws0``..``wsN``, ``moveHere``) seen
    # through a stale cache whose foreground flag was lost: with a
    # control window present, a foreground/focused copy carrying
    # one is the panel, never a desktop control (v48).
    if control_handles and str(item.get("source") or "") in (
            "foreground", "focused", "window") and re.match(
            r"^(ws[A-Za-z0-9]|moveHere$)",
            str(item.get("automation_id") or "")):
        return True
    return False


def filter_self_elements(
        elements: list[dict[str, Any]],
        windows: list[dict[str, Any]] | None = None,
        *, pinned_handle: int = 0,
        foreground_is_control: bool = False,
        control_handles: Any = None,
) -> tuple[list[dict[str, Any]], int]:
    """Drop self-panel elements; returns ``(kept, excluded_count)``."""
    handles = {
        _int_field(w, "native_handle") for w in (windows or [])
        if isinstance(w, dict) and (
            w.get("is_control_window") or w.get("is_control_browser")
            or "muse//control" in str(
                w.get("title") or w.get("name") or "").lower())}
    for value in control_handles or []:
        try:
            handles.add(int(float(value)))
        except (TypeError, ValueError, OverflowError):
            pass
    handles.discard(0)
    control_handles = handles
    kept: list[dict[str, Any]] = []
    excluded = 0
    for item in elements or []:
        if isinstance(item, dict) and _is_self_element(
                item, control_handles, pinned_handle,
                foreground_is_control):
            excluded += 1
            continue
        kept.append(item)
    return kept, excluded


def _int_field(item: dict[str, Any], key: str) -> int:
    try:
        return int(item.get(key) or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def _as_list(value: Any) -> list[Any]:
    """Normalize a worker field that PowerShell may unwrap to a scalar.

    ``ConvertTo-Json`` collapses single-element arrays in some shapes:
    ``patterns: "Invoke"`` iterated as characters made every pattern
    check silently false, and ``truncation_reasons: "budget:shell"``
    listed as single characters. A string is one item, never iterable
    payload; dicts are one item too (single element/window/candidate).
    """
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _patterns_of(item: dict[str, Any]) -> list[str]:
    return [str(p) for p in _as_list(item.get("patterns")) if str(p)]


def _aid_norm(value: Any) -> str:
    """Automation id identity: case/punctuation-insensitive."""
    return "".join(
        ch for ch in str(value or "").lower() if ch.isalnum())


def _bounds(item: dict[str, Any]) -> tuple[int, int, int, int]:
    return tuple(_int_field(item, k) for k in ("x", "y", "width", "height"))  # type: ignore[return-value]


def _bounds_valid(item: dict[str, Any]) -> bool:
    _x, _y, width, height = _bounds(item)
    # XAML/virtualized controls report empty, NaN (-> 0) or absurd
    # rectangles; a real control is never 30000px wide on one desktop.
    return 0 < width <= 30000 and 0 < height <= 30000


def _semantic_key(item: dict[str, Any]) -> tuple:
    """Identity of a semantic control: (role, name, automation_id, bounds).

    Invalid bounds do not discriminate (several distinct menu items can
    report an empty rectangle, and the placeholder x/y is meaningless),
    so they collapse to zeros; whether two such items may actually
    merge is decided in :func:`dedupe_elements` from runtime ids and
    scopes, never from this key alone.
    """
    role = str(item.get("role", "")).strip().lower()
    name = _normalized_label(item.get("name"))
    aid = _aid_norm(item.get("automation_id"))
    bounds = _bounds(item) if _bounds_valid(item) else (0, 0, 0, 0)
    return (role, name, aid, bounds)


def _has_duplicate_marker(item: dict[str, Any]) -> bool:
    """Overlay re-import marker: recursive role prefix or ``1/2``.

    A name carrying ``Button: MenuItem: voce`` or ``voce 2/2`` came
    back through the page overlay, where the duplicate numbering was
    added precisely because the same control was already listed:
    the marker itself is identity evidence for dedup (v48), unlike a
    plain same-named zero-bounds item, which may be a distinct
    virtualized row.
    """
    for key in ("name", "display_name"):
        text = " ".join(str(item.get(key) or "").split())
        if re.search(r"\s+\d+\s*/\s*\d+\s*$", text):
            return True
        prefixes = 0
        rest = text
        while True:
            m = re.match(r"^([A-Za-z]+):\s+", rest)
            if not m or m.group(1) not in _ROLE_PREFIXES:
                break
            prefixes += 1
            rest = rest[m.end():]
        if prefixes >= 2:
            return True
        # Single leaf-role prefix from a reclassified twin
        # (``Edit: Cerca`` on a Custom copy). A container prefix
        # (``Menu: impostazioni``) is a genuine label, not a marker.
        first = re.match(r"^([A-Za-z]+):\s+", text)
        if prefixes == 1 and first and first.group(1) in (
                "Button", "Edit", "Custom", "MenuItem", "ListItem",
                "SplitButton", "ComboBox", "Document", "Text",
                "Hyperlink", "TabItem", "CheckBox", "RadioButton",
                "TreeItem", "DataItem"):
            return True
    return False


def _element_label(item: dict[str, Any]) -> str:
    """Display label from name, then value, then help text (capped).

    Recursive role prefixes and the duplicate marker are stripped
    for display too (v48): a deduped survivor must read ``voce``,
    not ``Button: MenuItem: voce 2/2``. A single prefix that is not
    the element role and carries no marker stays (a genuine
    ``Menu: impostazioni`` label, v44).
    """
    role = str(item.get("role", ""))
    for key in ("name", "value", "help_text"):
        label = _display_name(item.get(key), role)
        if not label:
            continue
        if _has_duplicate_marker(item) or key != "name":
            label = strip_role_prefixes(label, "*")
            label = re.sub(r"\s+\d+\s*/\s*\d+\s*$", "", label).strip()
        if label:
            return label[:500]
    return ""


def _is_start_element(item: dict[str, Any]) -> bool:
    """Start identity beyond the exact ``StartButton`` automation id.

    Win11 shell builds vary: the id may be missing, prefixed, or
    snake/kebab-cased, the class may carry the identity, or only the
    localized shell label remains. Any of those is enough; an exact
    id match alone used to make Start vanish / render non-actionable.
    """
    aid = "".join(
        ch for ch in str(item.get("automation_id", "")).lower()
        if ch.isalnum()
    )
    if aid in ("start", "startbutton", "startmenu", "startmenubutton") \
            or (aid.endswith("startbutton") and "restart" not in aid):
        return True
    class_name = "".join(
        ch for ch in str(item.get("class_name", "")).lower() if ch.isalnum()
    )
    if "startbutton" in class_name and "restart" not in class_name:
        return True
    # Label-only identity: shell is the canonical scope, but a
    # stale/misclassified copy can arrive as foreground/window/
    # next-foreground and must stay actionable/listable instead of
    # not_visible (v48). Invoke-side verification stays guarded by
    # the caller's source in the worker, so an app button named
    # Start is never toggled as the Windows Start from here.
    if str(item.get("source", "")) not in (
            "shell", "taskbar", "foreground", "window",
            "next-foreground", "focused"):
        return False
    if str(item.get("role", "")) not in ("Button", "SplitButton", "Custom"):
        return False
    return _display_name(item.get("name")).lower() in (
        "start", "avvio", "start menu", "menu start", "pulsante start",
        "windows start",
    )


def _is_actionable(item: dict[str, Any]) -> bool:
    if any(p in ACTIONABLE_PATTERNS for p in _patterns_of(item)):
        return True
    if str(item.get("role", "")) in EDITABLE_ROLES:
        # v45 Edit instabile: un Edit etichettato senza ValuePattern
        # provato (probe XAML a vuoto, patterns_known vero ma nessun
        # pattern) spariva in list mode scan si'/scan no. Il ruolo
        # editabile basta per offrirlo; set_value verifica pattern,
        # read-only e password al momento dell'azione. Read-only e
        # password provati restano non azionabili.
        if item.get("password") or item.get("read_only"):
            return False
        return bool(_element_label(item) or item.get("automation_id")
                    or {"Value", "Text"} & set(_patterns_of(item))
                    or item.get("editable")
                    or item.get("editable_unknown"))
    # The Start button is activatable even when pattern probing came
    # back empty (known Win11 shell behaviour); identity is enough.
    if _is_start_element(item):
        return True
    role = str(item.get("role", ""))
    source = str(item.get("source", ""))
    # Labelled menu/list items in menu/popup/shell scopes are offered
    # in list mode even when pattern probing came back empty: invoke
    # still has Legacy/coordinate fallbacks, and hiding an open menu
    # item is worse than offering it.
    if role in ("MenuItem", "ListItem") and source in (
            "menu", "popup", "shell") and _element_label(item):
        return True
    # Custom shell/menu controls (Win11 XAML pinned Start entries
    # routinely have no automation id): a label is enough identity to
    # offer them; invoke re-resolves by name/role and refuses ties.
    if role == "Custom" and source in LIST_RENDER_SOURCES \
            and _element_label(item):
        return True
    # Shell buttons kept by help/value label (see worker keep-shell)
    # must also render: label + automation id is enough identity.
    if role in ("Button", "SplitButton", "Hyperlink", "TabItem") \
            and source == "shell" and _element_label(item) \
            and str(item.get("automation_id", "")).strip():
        return True
    return False


def _rect_of(raw: Any) -> tuple[int, int, int, int] | None:
    if not isinstance(raw, dict):
        return None
    left = _int_field(raw, "left") if "left" in raw else _int_field(raw, "x")
    top = _int_field(raw, "top") if "top" in raw else _int_field(raw, "y")
    width, height = _int_field(raw, "width"), _int_field(raw, "height")
    if width <= 0 or height <= 0:
        return None
    return (left, top, width, height)


def _monitor_index(
    item: dict[str, Any], monitors: list[dict[str, Any]] | None
) -> int | None:
    """Monitor containing the element centre (else largest overlap)."""
    if not monitors or not _bounds_valid(item):
        return None
    x, y, width, height = _bounds(item)
    cx, cy = x + width // 2, y + height // 2
    best: int | None = None
    best_overlap = 0
    for index, monitor in enumerate(monitors):
        rect = _rect_of(monitor)
        if rect is None:
            continue
        mx, my, mw, mh = rect
        if mx <= cx < mx + mw and my <= cy < my + mh:
            return index
        overlap_w = max(0, min(x + width, mx + mw) - max(x, mx))
        overlap_h = max(0, min(y + height, my + mh) - max(y, my))
        if overlap_w * overlap_h > best_overlap:
            best_overlap = overlap_w * overlap_h
            best = index
    return best


def _render_assessment(
    item: dict[str, Any],
    *,
    virtual_screen: dict[str, Any] | None = None,
    monitors: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Renderability of one element: hard blockers vs survivable warnings.

    ``overlay`` = can be drawn over the captured monitor at its bounds.
    ``list`` = labelled actionable menu/popup/shell control that must
    still be offered (semantic invoke needs no geometry) even though
    UIA reported it offscreen, with empty bounds, or outside the
    virtual screen -- the exact shape of an opening Win11 desktop/Start
    menu, which used to count in ``raw_count`` and render nowhere.
    ``none`` = not renderable; ``render_blockers`` says why.
    """
    blockers: list[str] = []
    warnings: list[str] = []
    role = str(item.get("role", ""))
    label = _element_label(item)
    if role not in RENDERABLE_ROLES:
        blockers.append("role")
    if not label:
        blockers.append("no_label")
    if role == "Custom" and not str(
            item.get("automation_id", "")).strip():
        # Voci Start/menu XAML spesso senza aid: identità debole
        # dichiarata, non scarto (sparivano le pinnate).
        warnings.append("custom_without_aid_identity_weak")
    valid = _bounds_valid(item)
    x, y, width, height = _bounds(item)
    if not valid:
        warnings.append("zero_bounds")
    if item.get("offscreen"):
        warnings.append("offscreen")
    virtual = _rect_of(virtual_screen)
    inside_virtual: bool | None = None
    if valid and virtual is not None:
        vx, vy, vw, vh = virtual
        inside_virtual = (
            x + width > vx and y + height > vy
            and x < vx + vw and y < vy + vh
        )
        if not inside_virtual:
            warnings.append("outside_virtual_screen")
        elif width * height > 0.65 * vw * vh and role not in (
            "MenuItem", "ListItem", "Button", "SplitButton", "Edit", "Custom",
        ):
            warnings.append("huge_bounds")
    # A Start/menu host misclassified as foreground (generic XAML
    # class, process lookup failed) must not hide its Custom/MenuItem
    # entries: labelled, pattern-bearing menu-like controls list from
    # any source. Plain foreground Buttons stay overlay-only, so
    # virtualized rows do not flood the list.
    list_eligible = (
        not blockers
        and _is_actionable(item)
        and (
            str(item.get("source", "")) in LIST_RENDER_SOURCES
            # Start and editable fields are offered in list mode
            # from any scope (v48): an offscreen/zero-bounds Start
            # or Edit copy misclassified as foreground used to be
            # present in the scan but not_visible in the page, so
            # neither invoke nor resolve could ever reach it.
            or _is_start_element(item)
            or role in EDITABLE_ROLES
            or (
                role in ("Custom", "MenuItem", "ListItem")
                and any(p in ACTIONABLE_PATTERNS
                        for p in _patterns_of(item))
            )
        )
    )
    overlay_ok = (
        not blockers and valid and not item.get("offscreen")
        and inside_virtual is not False and "huge_bounds" not in warnings
    )
    if overlay_ok:
        mode = "overlay"
    elif list_eligible:
        mode = "list"
    else:
        mode = "none"
        # Geometry problems are hard blockers only when list mode
        # cannot save the element (virtualized foreground rows etc.).
        for warning in warnings:
            if warning not in blockers:
                blockers.append(warning)
        warnings = []
    return {
        "renderable": mode != "none",
        "render_mode": mode,
        "render_blockers": blockers,
        "render_warnings": warnings,
        "bounds_valid": valid,
        "center_x": x + width // 2 if valid else None,
        "center_y": y + height // 2 if valid else None,
        "inside_virtual_screen": inside_virtual,
        "monitor_index": _monitor_index(item, monitors),
        "actionable": _is_actionable(item),
    }


def _copy_quality(item: dict[str, Any]) -> tuple:
    """How trustworthy one copy of a control is (higher is better)."""
    role_rank = {"Edit": 6, "Document": 5, "ComboBox": 5, "Button": 4,
                 "MenuItem": 4, "SplitButton": 3, "ListItem": 2,
                 "TabItem": 1}.get(str(item.get("role", "")), 0)
    return (
        bool(_element_label(item)),
        _bounds_valid(item),
        not item.get("offscreen"),
        bool(item.get("enabled", True)),
        bool(str(item.get("automation_id", "")).strip()),
        len(_patterns_of(item)),
        role_rank,
        bool(_int_field(item, "native_handle")),
    )


def _merge_copy(existing: dict[str, Any], item: dict[str, Any],
                *, force: bool = False) -> None:
    """Fold a duplicate copy into the survivor, upgrading bad fields.

    The first (highest-priority scope) copy of an opening menu is
    routinely the offscreen/zero-bounds one while a later scope has
    the real rectangle; keeping the first copy verbatim is what made
    raw MenuItems render nowhere. Scope/order stay with the survivor;
    geometry, label and state take the better copy, patterns union.
    """
    existing["duplicate_count"] = int(existing.get("duplicate_count", 0)) + 1 + max(0, _int_field(item, "duplicate_count"))
    if not isinstance(existing.get("sources"), list):
        existing["sources"] = [str(s) for s in _as_list(existing.get("sources"))]
    source = str(item.get("source", ""))
    if source and source not in existing["sources"]:
        existing["sources"].append(source)
    patterns = _patterns_of(existing)
    for pattern in _patterns_of(item):
        if pattern not in patterns:
            patterns.append(pattern)
    existing["patterns"] = patterns
    if isinstance(item.get("state"), dict):
        state = dict(existing.get("state") or {})
        for key, value in item["state"].items():
            state.setdefault(key, value)
        existing["state"] = state
    if existing.get("password") or item.get("password"):
        existing["password"] = True
        existing["value"] = "[password]"
    elif not str(existing.get("value") or "").strip() and item.get("value"):
        existing["value"] = item["value"]
    # Ruolo specifico vince sempre sul generico (v45): Edit fuso con
    # Custom/Text restava Custom e la selezione campo lo perdeva;
    # Start Button fuso con Custom restava Custom. Geometria/stato
    # restano alla copia migliore qui sotto.
    role_rank = {"Edit": 6, "Document": 5, "ComboBox": 5, "Button": 4,
                 "MenuItem": 4, "SplitButton": 3, "ListItem": 2}
    if role_rank.get(str(item.get("role", "")), 0) > role_rank.get(
            str(existing.get("role", "")), 0):
        existing["role"] = item.get("role")
    if item.get("editable"):
        existing["editable"] = True
    if existing.get("role") in EDITABLE_ROLES and not (
            existing.get("password") or existing.get("read_only")) and (
            "Value" not in existing.get("patterns", [])):
        existing.setdefault("editable_unknown", True)
    if force or _copy_quality(item) > _copy_quality(existing):
        keep_role = existing.get("role")
        for key in (
            "id", "name", "automation_id", "class_name", "native_handle",
            "x", "y", "width", "height", "enabled", "offscreen",
            "focused", "access_key", "accelerator_key", "help_text",
        ):
            if key in item:
                existing[key] = item[key]
        if keep_role:
            existing["role"] = keep_role
        existing["display_name"] = _element_label(existing)


def _overlap_ratio(a: dict[str, Any], b: dict[str, Any]) -> float:
    """Intersection over the smaller rectangle (0 when disjoint)."""
    if not (_bounds_valid(a) and _bounds_valid(b)):
        return 0.0
    ax, ay, aw, ah = _bounds(a)
    bx, by, bw, bh = _bounds(b)
    iw = max(0, min(ax + aw, bx + bw) - max(ax, bx))
    ih = max(0, min(ay + ah, by + bh) - max(ay, by))
    smaller = min(aw * ah, bw * bh)
    return (iw * ih / smaller) if smaller else 0.0


def _identity_of(item: dict[str, Any]) -> tuple[str, str, str]:
    """Bounds-free identity: (role, label, normalized automation id)."""
    return (
        str(item.get("role", "")).strip().lower(),
        _normalized_label(_element_label(item)),
        _aid_norm(item.get("automation_id")),
    )


def dedupe_elements(
    elements: list[dict[str, Any]],
    *,
    virtual_screen: dict[str, Any] | None = None,
    monitors: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Merge semantic duplicates, upgrading to the best copy's geometry.

    Input order is the worker's priority order (menus/popups before
    shell before foreground), so the surviving copy keeps the most
    specific scope and position. Two copies merge only when they are
    the same runtime id, semantically identical *across* scopes
    (MSAA/UIA proxies, overlapping walks), the same shell/menu family
    control under a reclassified role with overlapping bounds, or a
    zero-bounds twin whose identity is strong (equal automation id)
    or unique across scopes. Distinct runtime ids inside one scope
    with the same role are distinct controls and never merge, even
    when a virtualized menu gives them all the same placeholder
    rectangle, and adjacent same-labelled items (disjoint bounds)
    never merge either. Bounds jitter of a few pixels between scopes
    must not flip the duplicate count scan to scan.
    The survivor gains ``duplicate_count``, ``sources``,
    ``display_name``, ``semantic_key`` and the render assessment
    (``renderable``/``render_mode``/``render_blockers``/
    ``render_warnings``/``bounds_valid``/centre/monitor).
    Returns ``(deduped, duplicates_removed)``.
    """
    by_rid: dict[str, dict[str, Any]] = {}
    by_key: dict[tuple, list[dict[str, Any]]] = {}
    ordered: list[dict[str, Any]] = []
    removed = 0
    for item in elements or []:
        if not isinstance(item, dict):
            removed += 1
            continue
        rid = str(item.get("id", "") or "")
        key = _semantic_key(item)
        existing = by_rid.get(rid) if rid else None
        if existing is None:
            label = _normalized_label(_element_label(item))
            role = str(item.get("role", ""))
            aid = _aid_norm(item.get("automation_id"))
            source = str(item.get("source", ""))
            family_roles = (
                "Button", "Custom", "Text", "ListItem", "SplitButton",
                "MenuItem", "Hyperlink", "TabItem", "Edit", "Document",
                "ComboBox", "CheckBox", "RadioButton", "TreeItem")
            # Family merge: clock Text+Button, Start Button+Custom,
            # MenuItem seen via menu+popup with bounds jitter. The
            # overlap test is what protects adjacent entries: the
            # item below "Nuovo" is disjoint, however close its
            # centre is. Same role + same scope + distinct runtime
            # ids stays distinct (placeholder rectangles in one
            # virtualized list are not identity).
            if label and role in family_roles:
                for candidate in ordered:
                    if _normalized_label(
                            _element_label(candidate)) != label:
                        continue
                    cand_role = str(candidate.get("role", ""))
                    if cand_role not in family_roles:
                        continue
                    cand_aid = _aid_norm(candidate.get("automation_id"))
                    if aid and cand_aid and aid != cand_aid:
                        continue
                    cand_handle = _int_field(candidate, "native_handle")
                    handle = _int_field(item, "native_handle")
                    if handle and cand_handle and handle != cand_handle:
                        continue
                    # v45 identita' forte: stesso nome normalizzato
                    # (prefissi ruolo ricorsivi / marcatore 1/2-2/2
                    # rimossi) + aid uguale o handle uguale + bounds
                    # coincidenti/sovrapposti o uno invalido = stessa
                    # voce, anche stessa source/ruolo e runtime id
                    # diversi (triplicazioni). Bounds validi disgiunti
                    # restano controlli distinti con aid condiviso.
                    strong_identity = bool(
                        (aid and aid == cand_aid)
                        or (handle and handle == cand_handle))
                    if strong_identity and (
                            not _bounds_valid(item)
                            or not _bounds_valid(candidate)
                            or _overlap_ratio(item, candidate) >= 0.5):
                        existing = candidate
                        break
                    # v48 marker identity: ``voce 1/2`` /
                    # ``Button: MenuItem: voce 2/2`` re-imported
                    # from the overlay are the same control even
                    # at zero bounds in the same scope, where a
                    # plain same-named twin stays distinct.
                    # Valid disjoint bounds still split them.
                    if (_has_duplicate_marker(item)
                            or _has_duplicate_marker(candidate)) and (
                            not _bounds_valid(item)
                            or not _bounds_valid(candidate)
                            or _overlap_ratio(item, candidate) >= 0.5):
                        existing = candidate
                        break
                    if not _bounds_valid(item):
                        continue
                    cand_source = str(candidate.get("source", ""))
                    if (cand_role == role and cand_source == source
                            and not (aid and aid == cand_aid)):
                        continue
                    if source not in ("shell", "menu", "popup", "focused") \
                            and cand_source not in (
                                "shell", "menu", "popup", "focused"):
                        # Foreground Edit/Custom twin (v45): stessa
                        # etichetta+bounds sovrapposti in foreground
                        # e' lo stesso campo visto due volte.
                        if not (role in EDITABLE_ROLES
                                or cand_role in EDITABLE_ROLES):
                            continue
                    if _overlap_ratio(item, candidate) >= 0.5:
                        existing = candidate
                        break
                    # Near-identical rectangles whose overlap test is
                    # diluted by a much larger twin (container copy).
                    if _bounds_valid(candidate):
                        x, y, w, h = _bounds(item)
                        cx, cy, cw, ch = _bounds(candidate)
                        if (abs((x + w // 2) - (cx + cw // 2)) <= 8
                                and abs((y + h // 2) - (cy + ch // 2)) <= 8
                                and abs(w - cw) <= 20
                                and abs(h - ch) <= 16):
                            existing = candidate
                            break
            # Zero/invalid-bounds twin: one scope reports the real
            # rectangle, another the empty XAML one. Merge only on
            # strong identity (equal non-empty automation id, same
            # label) or when this identity is unique across scopes;
            # several same-named zero-bounds items stay distinct.
            if existing is None and label and (
                    not _bounds_valid(item)
                    or any(not _bounds_valid(c) for c in ordered
                           if _normalized_label(
                               _element_label(c)) == label)):
                identity = _identity_of(item)
                # Strong identity ignores role reclassification
                # (Start Button vs Custom, same label + aid/handle).
                handle = _int_field(item, "native_handle")
                same_identity = [
                    c for c in ordered
                    if _identity_of(c) == identity
                    or (_normalized_label(_element_label(c)) == label
                        and ((aid and _aid_norm(
                            c.get("automation_id")) == aid)
                             or (handle and _int_field(
                                 c, "native_handle") == handle)))]
                strong = [
                    c for c in same_identity
                    if (aid and _aid_norm(c.get("automation_id")) == aid)
                    or (handle and _int_field(
                        c, "native_handle") == handle)]
                if strong:
                    existing = strong[0]
                elif len(same_identity) == 1:
                    candidate = same_identity[0]
                    cand_sources = [str(v) for v in _as_list(
                        candidate.get("sources"))]
                    if source and source not in cand_sources and (
                            not _bounds_valid(item)
                            or not _bounds_valid(candidate)):
                        existing = candidate
        if existing is None:
            for candidate in by_key.get(key, []):
                cand_rid = str(candidate.get("id", "") or "")
                same_scope = (
                    str(candidate.get("source", ""))
                    == str(item.get("source", ""))
                )
                aid = _aid_norm(item.get("automation_id"))
                strong_aid = bool(
                    aid and aid == _aid_norm(
                        candidate.get("automation_id")))
                cand_handle0 = _int_field(candidate, "native_handle")
                handle0 = _int_field(item, "native_handle")
                strong_identity = strong_aid or bool(
                    handle0 and handle0 == cand_handle0
                    and _bounds_valid(item)
                    and _bounds_valid(candidate))
                if rid and cand_rid and rid != cand_rid \
                        and not strong_identity and (
                        same_scope or not _bounds_valid(item)
                        or not _bounds_valid(candidate)):
                    # Distinct runtime ids are distinct controls in
                    # one scope, and empty/placeholder bounds cannot
                    # prove identity across scopes either: two
                    # same-named zero-bounds menu items from menu and
                    # popup scopes must both survive -- unless a
                    # shared automation id proves they are one.
                    continue
                cand_handle = _int_field(candidate, "native_handle")
                handle = _int_field(item, "native_handle")
                if (
                    cand_handle and handle and cand_handle != handle
                    and not _bounds_valid(item) and not strong_aid
                ):
                    continue  # distinct windows, no geometry to equate
                existing = candidate
                break
        if existing is not None:
            # Never force-overwrite with a later copy: quality decides,
            # even for the same runtime id (a later scope may report
            # the offscreen/zero-bounds twin of the same control).
            _merge_copy(existing, item)
            if rid and rid not in by_rid:
                by_rid[rid] = existing
            removed += 1
            continue
        merged = dict(item)
        for _key in ("name", "automation_id", "class_name", "help_text"):
            if isinstance(merged.get(_key), str):
                merged[_key] = merged[_key][:500]
        if isinstance(merged.get("value"), str):
            merged["value"] = merged["value"][:1000]
        if merged.get("password"):
            merged["value"] = "[password]"
        merged["display_name"] = _element_label(merged)
        merged["patterns"] = _patterns_of(merged)
        merged["duplicate_count"] = max(
            0, _int_field(item, "duplicate_count"))
        merged["sources"] = [str(item.get("source", ""))] if item.get("source") else []
        merged["semantic_key"] = hashlib.sha256(
            repr(key).encode("utf-8")).hexdigest()[:16]
        merged["carried_over"] = False
        merged["element_age_ms"] = 0
        if rid:
            by_rid[rid] = merged
        by_key.setdefault(key, []).append(merged)
        ordered.append(merged)
    # Assess after all merges: an upgraded copy may have become
    # overlay-renderable (or vice versa) only once duplicates folded.
    for merged in ordered:
        merged["semantic_key"] = hashlib.sha256(
            repr(_semantic_key(merged)).encode("utf-8")).hexdigest()[:16]
        merged.update(_render_assessment(
            merged, virtual_screen=virtual_screen, monitors=monitors))
    return ordered, removed


#: Top-level classes that are shell surfaces, never "Porta qui" targets.
_SHELL_WINDOW_CLASSES = frozenset({
    "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
    "NotifyIconOverflowWindow", "ShellExperienceHost",
    "StartMenuExperienceHost",
    # Win11 Search / Widgets surfaces: class names vary by build and
    # often hide behind a generic CoreWindow, so the process check in
    # classify_window covers those; these cover the named classes.
    "SearchHost", "Widgets", "WidgetBoard", "SearchMenuExperienceHost",
})

#: Processes that are shell surfaces whatever their window class is.
_SHELL_PROCESS_NAMES = frozenset({
    "searchhost", "widgets", "widgetservice",
    "startmenuexperiencehost", "shellexperiencehost",
    "textinputhost",
})


def _normalize_process_name(value: Any) -> str:
    """Basename, lowercased, .exe stripped (full path -> brave)."""
    text = str(value or "").strip().strip('"').strip()
    text = text.replace("\\", "/").rsplit("/", 1)[-1].strip().lower()
    if text.endswith(".exe"):
        text = text[:-4]
    return text[:100]

_POPUP_WINDOW_CLASSES = frozenset({
    "#32768", "ComboLBox", "#32770", "tooltips_class32",
    "Microsoft.UI.Content.PopupWindowSiteBridge",
    "XamlExplorerHostIslandWindow",
})


def classify_window(window: dict[str, Any]) -> dict[str, Any]:
    """Explicit control/movable flags for one top-level window dict.

    Brave stays in the "Porta qui" list, marked ``is_control_browser``
    and not movable by default, instead of being dropped. A known
    non-Brave process wins over the title heuristic (a Notepad window
    titled "...Brave..." is movable); the title rule only applies when
    the process is unknown, which is the agent's ``list_windows`` shape.
    Shell surfaces (taskbars, Start, tray overflow) and popup/menu
    classes are never movable. ``external`` is kept for compatibility.
    """
    title = str(window.get("title") or window.get("name") or "")[:500]
    lowered = title.lower()
    process = _normalize_process_name(window.get("process_name"))
    class_name = str(window.get("class_name") or "")[:200]
    kind = str(window.get("kind") or "")
    if process:
        is_brave = process in ("brave", "brave-browser", "brave_browser")
    else:
        is_brave = "brave" in lowered
    # v43: Brave ordinario (YouTube, altro profilo) NON e' la finestra
    # di controllo: solo il titolo MUSE//CONTROL la identifica.
    is_control_browser = bool(is_brave and "muse//control" in lowered)
    is_control_window = bool("muse//control" in lowered)
    # Program Manager e' la superficie Desktop (Progman/WorkerW),
    # anche quando la fonte dichiara solo titolo/processo explorer:
    # mai una finestra Porta qui, motivo chiaro invece di riga
    # disabilitata generica.
    is_desktop_surface = (
        class_name in ("Progman", "WorkerW")
        or lowered.strip() == "program manager"
        or (lowered.strip() == "shell_traywnd"))
    is_shell = (class_name in _SHELL_WINDOW_CLASSES or kind == "shell"
                or process in _SHELL_PROCESS_NAMES
                or is_desktop_surface)
    is_popup = (
        class_name in _POPUP_WINDOW_CLASSES
        or kind in ("menu", "popup")
        or bool(window.get("is_popup"))
    )
    movable = not is_control_window and not is_popup and not is_shell
    if is_control_browser:
        reason = "finestra Brave di controllo: non spostabile di default"
    elif is_control_window:
        reason = "finestra di controllo MUSE//CONTROL: non spostabile di default"
    elif is_desktop_surface:
        reason = ("Desktop (Program Manager): superficie shell, "
                  "non e' una finestra spostabile")
    elif is_shell:
        reason = "superficie shell (taskbar/Start): non spostabile"
    elif is_popup:
        reason = "menu/popup transitorio: non spostabile"
    else:
        reason = ""
    return {
        "is_brave": bool(is_brave),
        "is_control_browser": is_control_browser,
        "is_control_window": is_control_window,
        "is_popup": bool(is_popup),
        "is_shell": bool(is_shell),
        "is_desktop_surface": bool(is_desktop_surface),
        "movable": movable,
        "external": not is_control_window,
        "movable_reason": reason,
    }


def annotate_windows(
    windows: list[dict[str, Any]],
    *,
    virtual_screen: dict[str, Any] | None = None,
    monitors: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Flag every window (Brave included), deduped, in a stable order.

    Dedup is by native handle, then by title/class/bounds for
    handle-less duplicates. Order is deterministic (title, handle),
    never z-order: the "Porta qui" list must not reshuffle between
    scans just because focus changed. Each window gains
    ``window_key`` (stable identity for carry-over), centre,
    ``bounds_valid``, ``inside_virtual_screen``, ``monitor_index``
    and ``porta_qui_candidate`` (movable, titled, handled).
    """
    annotated: list[dict[str, Any]] = []
    seen: dict[tuple, dict[str, Any]] = {}
    for window in windows or []:
        if not isinstance(window, dict):
            continue
        handle = _int_field(window, "native_handle")
        title = str(window.get("title") or window.get("name") or "")[:500]
        duplicate_of: dict[str, Any] | None = None
        identity: tuple = ("handle", handle) if handle else ()
        if handle:
            duplicate_of = seen.get(identity)
        if duplicate_of is None and title.strip() \
                and _bounds_valid(window):
            # Stessa finestra da due fonti (o handle ricreato):
            # titolo + processo/classe compatibili + geometria
            # quasi identica = una sola identita' Porta qui
            # (Netflix duplicato 1/2-2/2), anche con handle diversi.
            # Finestre omonime reali disjoint/sovrapposte poco
            # restano distinte.
            process = _normalize_process_name(
                window.get("process_name"))
            class_name = str(window.get("class_name") or "")
            wx, wy, ww, wh = _bounds(window)
            for kept in annotated:
                kept_title = str(kept.get("title")
                                 or kept.get("name") or "")
                if kept_title.strip().lower() != \
                        title.strip().lower():
                    continue
                kept_process = _normalize_process_name(
                    kept.get("process_name"))
                kept_class = str(kept.get("class_name") or "")
                if process and kept_process \
                        and process != kept_process:
                    continue
                if class_name and kept_class \
                        and class_name != kept_class \
                        and not (process and process == kept_process):
                    continue
                if not kept.get("bounds_valid"):
                    continue
                kx, ky, kw, kh = _bounds(kept)
                if _overlap_ratio(kept, window) >= 0.8 and abs(
                        (kx + kw // 2) - (wx + ww // 2)) < 40 \
                        and abs((ky + kh // 2)
                                - (wy + wh // 2)) < 40:
                    duplicate_of = kept
                    break
        if duplicate_of is not None:
            pass
        elif handle:
            pass
        else:
            # Handle-less identity is title+class; bounds only split
            # copies when both are real and disjoint (two same-titled
            # windows), never when one copy is the zero-bounds twin.
            identity = (
                "geo", title.lower(),
                str(window.get("class_name") or ""))
            for kept in annotated:
                if kept.get("_geo_identity") != identity:
                    continue
                if (not kept.get("bounds_valid")
                        or not _bounds_valid(window)
                        or _overlap_ratio(kept, window) >= 0.5):
                    duplicate_of = kept
                    break
            if duplicate_of is None and identity in seen:
                # A disjoint same-title window: keep both, keyed by
                # its own bounds so a third copy can still merge.
                identity = identity + (_bounds(window),)
        if duplicate_of is not None:
            # Keep the copy with real geometry/title, not just first.
            # Identity fields upgrade even when geometry was already
            # valid (a process_name arriving on the second copy is
            # what marks a generic CoreWindow as Start/Brave), and
            # every derived flag is recomputed: porta_qui_candidate /
            # movable computed from the empty first copy used to stay
            # stale after the upgrade.
            kept = duplicate_of
            upgraded = False
            for key in ("title", "name", "class_name", "process_name"):
                if window.get(key) and not kept.get(key):
                    kept[key] = window[key]
                    upgraded = True
            if not kept.get("bounds_valid") and _bounds_valid(window):
                for key in ("x", "y", "width", "height"):
                    kept[key] = window[key]
                upgraded = True
            if window.get("foreground") and not kept.get("foreground"):
                kept["foreground"] = True
                upgraded = True
            if handle and not _int_field(kept, "native_handle"):
                kept["native_handle"] = handle
                upgraded = True
            if upgraded:
                if isinstance(kept.get("process_name"), str):
                    kept["process_name"] = _normalize_process_name(
                        kept["process_name"])
                kept.update(classify_window(kept))
                kx, ky, kw, kh = _bounds(kept)
                kvalid = _bounds_valid(kept)
                kvirtual = _rect_of(virtual_screen)
                kept_title = str(
                    kept.get("title") or kept.get("name") or "")
                kept_handle = _int_field(kept, "native_handle")
                kept["window_key"] = (
                    f"hwnd:{kept_handle}" if kept_handle else
                    f"geo:{kept_title.lower()}|"
                    f"{kept.get('class_name', '')}")
                kept["bounds_valid"] = kvalid
                kept["center_x"] = kx + kw // 2 if kvalid else None
                kept["center_y"] = ky + kh // 2 if kvalid else None
                kept["inside_virtual_screen"] = (
                    None if not kvalid or kvirtual is None else (
                        kx + kw > kvirtual[0]
                        and ky + kh > kvirtual[1]
                        and kx < kvirtual[0] + kvirtual[2]
                        and ky < kvirtual[1] + kvirtual[3]))
                kept["monitor_index"] = _monitor_index(kept, monitors)
                kept["porta_qui_candidate"] = bool(
                    kept["movable"] and kept_title.strip()
                    and kept_handle)
            continue
        seen[identity] = window  # placeholder, replaced below
        item = dict(window)
        if isinstance(item.get("title"), str):
            item["title"] = item["title"][:500]
        if isinstance(item.get("name"), str):
            item["name"] = item["name"][:500]
        if isinstance(item.get("process_name"), str):
            item["process_name"] = _normalize_process_name(
                item["process_name"])
        item.update(classify_window(item))
        x, y, width, height = _bounds(item)
        valid = _bounds_valid(item)
        virtual = _rect_of(virtual_screen)
        item["window_key"] = (
            f"hwnd:{handle}" if handle
            else f"geo:{title.lower()}|{item.get('class_name', '')}"
        )
        item["bounds_valid"] = valid
        item["center_x"] = x + width // 2 if valid else None
        item["center_y"] = y + height // 2 if valid else None
        item["inside_virtual_screen"] = (
            None if not valid or virtual is None else (
                x + width > virtual[0] and y + height > virtual[1]
                and x < virtual[0] + virtual[2]
                and y < virtual[1] + virtual[3]
            )
        )
        item["monitor_index"] = _monitor_index(item, monitors)
        item["porta_qui_candidate"] = bool(
            item["movable"] and title.strip() and handle
        )
        item["carried_over"] = False
        item["window_age_ms"] = 0
        if not handle:
            item["_geo_identity"] = (
                "geo", title.lower(),
                str(item.get("class_name") or ""))
        seen[identity] = item
        annotated.append(item)
    for item in annotated:
        item.pop("_geo_identity", None)
    annotated.sort(key=lambda w: (
        not str(w.get("title") or w.get("name") or "").strip(),
        str(w.get("title") or w.get("name") or "").lower(),
        _int_field(w, "native_handle"),
    ))
    return annotated


def _normalize_monitors(
    result: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    monitors: list[dict[str, Any]] = []
    raw_monitors = result.get("monitors") or []
    if isinstance(raw_monitors, dict):
        raw_monitors = [raw_monitors]
    for raw in raw_monitors:
        rect = _rect_of(raw)
        if rect is None:
            continue
        monitors.append({
            "left": rect[0], "top": rect[1],
            "width": rect[2], "height": rect[3],
            "x": rect[0], "y": rect[1],
            "primary": bool(raw.get("primary")) if isinstance(raw, dict) else False,
            "index": len(monitors),
        })
    virtual = _rect_of(result.get("virtual_screen"))
    if virtual is None and monitors:
        left = min(m["left"] for m in monitors)
        top = min(m["top"] for m in monitors)
        right = max(m["left"] + m["width"] for m in monitors)
        bottom = max(m["top"] + m["height"] for m in monitors)
        virtual = (left, top, right - left, bottom - top)
    virtual_dict = None
    if virtual is not None:
        virtual_dict = {
            "left": virtual[0], "top": virtual[1],
            "width": virtual[2], "height": virtual[3],
            "x": virtual[0], "y": virtual[1],
        }
    return virtual_dict, monitors


def _is_soft_truncation_reason(reason: str) -> bool:
    """Planned bulk limits that do not make the scan incomplete.

    Foreground/desktop-list/window-title bulk and the reserves that
    protect later shell surfaces are budgeted by design; marking the
    whole scan partial for them (``complete=false`` on every poll)
    triggered ghost carry-over of menus/windows that were in fact
    scanned completely. Menu/popup/priority-shell (tray/Start)
    limits stay hard; foreground time slice is bulk like its caps
    (``budget:foreground`` mirrors ``budget:next-foreground``) and
    secondary shell surfaces (Widgets/overflow) are soft.
    Mirrors ``Test-SoftTruncation`` in the worker.
    """
    text = str(reason or "")
    if text in ("windows_cap",):
        return False
    for prefix in (
        "budget:desktop-list", "budget:window",
        "budget:foreground", "budget:next-foreground",
        "budget:shell-secondary",
        "source_cap:foreground", "source_cap:next-foreground",
        "source_cap:desktop-list",
        "source_cap:window", "source_cap:focused",
        "visited_cap:foreground", "visited_cap:next-foreground", "visited_cap:desktop-list",
        "visited_cap:window", "visited_cap:focused",
        "breadth_cap:foreground", "breadth_cap:next-foreground", "breadth_cap:desktop-list",
        "breadth_cap:window",
        "child_error:foreground", "child_error:next-foreground", "child_error:desktop-list",
        "sibling_error:foreground", "sibling_error:next-foreground", "sibling_error:desktop-list",
        "surface_cap:Progman", "surface_cap:WorkerW",
        "surface_visited_cap:Progman", "surface_visited_cap:WorkerW",
        "shell_reserve:Progman", "shell_reserve:WorkerW",
        "shell_visited_reserve:Progman",
        "shell_visited_reserve:WorkerW",
    ):
        if text == prefix:
            return True
    return False


def _reason_list(tree: dict[str, Any], key: str) -> list[str]:
    return [str(r) for r in _as_list(tree.get(key)) if str(r)]


_WORKER_SHA256: str | None = None


def _worker_sha256() -> str:
    global _WORKER_SHA256
    if _WORKER_SHA256 is None:
        _WORKER_SHA256 = hashlib.sha256(
            build_worker_script().encode("utf-8")).hexdigest()
    return _WORKER_SHA256


def _control_handles_of(tree: dict[str, Any]) -> list[int]:
    handles = set()
    for value in _as_list(tree.get("control_handles")):
        try:
            handles.add(int(float(value)))
        except (TypeError, ValueError, OverflowError):
            pass
    for window in _as_list(tree.get("windows")):
        if isinstance(window, dict) and (
                window.get("is_control_window")
                or window.get("is_control_browser")
                or "muse//control" in str(
                    window.get("title") or window.get("name")
                    or "").lower()):
            handle = _int_field(window, "native_handle")
            if handle:
                handles.add(handle)
    handles.discard(0)
    return sorted(handles)


def _scan_identity(tree: dict[str, Any]) -> dict[str, Any]:
    """Identity a cached scan is valid under (v48).

    Schema + worker build + monitor geometry + control-window
    identity. A cache stamped under another identity is not
    presented as controls: it is invalidated and only its declared
    windows/metadata survive.
    """
    virtual_screen, monitors = _normalize_monitors(tree)
    return {
        "schema": SCAN_SCHEMA_VERSION,
        "worker_sha256": _worker_sha256(),
        "monitors": [[m["left"], m["top"], m["width"], m["height"]]
                     for m in monitors],
        "virtual_screen": (
            [virtual_screen["left"], virtual_screen["top"],
             virtual_screen["width"], virtual_screen["height"]]
            if virtual_screen else None),
        "control_handles": _control_handles_of(tree),
        "foreground_handle": _int_field(tree, "foreground_handle"),
        "foreground_is_control": bool(tree.get("foreground_is_control")),
    }


def _stamp_scan_identity(result: dict[str, Any]) -> dict[str, Any]:
    result["scan_schema"] = SCAN_SCHEMA_VERSION
    result["scan_identity"] = _scan_identity(result)
    return result


def _cache_identity_valid(tree: Any) -> bool:
    """True only for a current-schema cache from this worker build."""
    if not isinstance(tree, dict):
        return False
    if tree.get("scan_schema") != SCAN_SCHEMA_VERSION:
        return False
    identity = tree.get("scan_identity")
    if not isinstance(identity, dict):
        return False
    return bool(
        identity.get("schema") == SCAN_SCHEMA_VERSION
        and identity.get("worker_sha256") == _worker_sha256())


def _desktop_list_counts(
        elements: list[dict[str, Any]],
        declared: dict[str, Any]) -> tuple[int, int, int]:
    """Desktop UIA counts from one source (v48).

    ``shown`` is always counted on the final presented elements;
    ``omitted`` is the never-emitted count declared by the worker
    (explicit ``desktop_list_omitted``/``desktop_omitted``/
    ``omitted_counts``, or derived once from a declared total and
    declared shown); ``total = shown + omitted``. Mixing a stale
    shown with a fresh total (Desktop 0/14) or dropping the
    declared omitted (14 -> 1) is exactly what this prevents.
    Icons only: the SysListView32/List container is not an icon
    (14 files + container read as Desktop UIA 15/15 vs file 0/14).
    """
    shown = sum(1 for e in elements
                if isinstance(e, dict)
                and e.get("source") == "desktop-list"
                and str(e.get("class_name") or "") != "SysListView32"
                and str(e.get("role") or "") != "List")
    omitted_counts = declared.get("omitted_counts")
    if not isinstance(omitted_counts, dict):
        omitted_counts = {}
    omitted = max(
        _int_field(declared, "desktop_list_omitted"),
        _int_field(declared, "desktop_omitted"),
        int(omitted_counts.get("desktop-list") or 0)
        if isinstance(omitted_counts.get("desktop-list"),
                      (int, float)) else 0,
        0)
    if not omitted:
        declared_total = _int_field(declared, "desktop_list_total")
        declared_shown = _int_field(declared, "desktop_list_shown")
        if not declared_shown:
            declared_shown = _int_field(declared, "desktop_shown")
        if declared_total > declared_shown:
            omitted = declared_total - declared_shown
    return shown, omitted, shown + omitted


def _sanitize_elements(
        elements: list[dict[str, Any]],
        tree: dict[str, Any]) -> tuple[list[dict[str, Any]], int, int]:
    """Self-filter + dedup at every presentation boundary (v48).

    Postprocess, partial-merge carry and stale-cache presentation
    all pass through here, so no path can emit panel controls or
    recursive-prefix duplicates just because the elements came
    from an older cache/merge instead of a fresh scan. Carried
    flags/ages survive dedup via a marker the merge cannot copy.
    Returns ``(elements, self_excluded, duplicates_removed)``.
    """
    virtual_screen, monitors = _normalize_monitors(tree)
    marked = []
    for item in elements or []:
        if not isinstance(item, dict):
            continue
        copy_item = dict(item)
        if copy_item.get("carried_over"):
            copy_item["_carried_marker"] = {
                "element_age_ms": copy_item.get("element_age_ms", 0),
                "stale_element": bool(copy_item.get("stale_element")),
            }
        marked.append(copy_item)
    kept, self_excluded = filter_self_elements(
        marked, tree.get("windows") or [],
        foreground_is_control=bool(tree.get("foreground_is_control")),
        control_handles=tree.get("control_handles"))
    deduped, removed = dedupe_elements(
        kept, virtual_screen=virtual_screen, monitors=monitors)
    for item in deduped:
        marker = item.pop("_carried_marker", None)
        if marker is not None:
            item["carried_over"] = True
            item["element_age_ms"] = marker.get("element_age_ms", 0)
            if marker.get("stale_element"):
                item["stale_element"] = True
    return deduped, self_excluded, removed


def _recount_tree(result: dict[str, Any], *,
                  self_excluded: int,
                  duplicates_removed: int) -> dict[str, Any]:
    """Recompute every count from the presented components (v48).

    Invariant, always: ``raw_count = element_count +
    duplicates_removed + self_excluded + desktop_list_omitted``
    and ``desktop_list_total = desktop_list_shown +
    desktop_list_omitted`` with shown counted on the final list.
    """
    elements = [e for e in _as_list(result.get("elements"))
                if isinstance(e, dict)]
    result["elements"] = elements
    shown, omitted, total = _desktop_list_counts(elements, result)
    result["desktop_list_shown"] = shown
    result["desktop_list_omitted"] = omitted
    result["desktop_list_total"] = total
    result["desktop_omitted"] = omitted
    result["desktop_shown"] = shown
    result["self_excluded"] = max(0, int(self_excluded))
    result["duplicates_removed"] = max(0, int(duplicates_removed))
    result["element_count"] = len(elements)
    result["scan_element_count"] = len(elements)
    result["emitted_raw_count"] = (
        len(elements) + result["duplicates_removed"]
        + result["self_excluded"])
    result["raw_count"] = result["emitted_raw_count"] + omitted
    # scan_raw_count = raw dello scan fresco (diagnosi collapse),
    # distinto dal raw presentato con carry: mai sovrascritto in
    # presentazione/merge, impostato solo se assente (postprocess).
    if not isinstance(result.get("scan_raw_count"), (int, float)):
        result["scan_raw_count"] = result["raw_count"]
    result["total"] = result["raw_count"]
    result["omitted_total"] = (
        result["duplicates_removed"] + result["self_excluded"]
        + omitted)
    result["known_total"] = len(elements) + result["omitted_total"]
    diagnostics = dict(result.get("diagnostics") or {})
    by_source: dict[str, int] = {}
    by_role: dict[str, int] = {}
    modes: dict[str, int] = {}
    blockers: dict[str, int] = {}
    warnings: dict[str, int] = {}
    renderable = 0
    for item in elements:
        by_source[str(item.get("source") or "?")] = \
            by_source.get(str(item.get("source") or "?"), 0) + 1
        by_role[str(item.get("role") or "?")] = \
            by_role.get(str(item.get("role") or "?"), 0) + 1
        if item.get("renderable"):
            renderable += 1
        mode = str(item.get("render_mode") or "none")
        modes[mode] = modes.get(mode, 0) + 1
        for blocker in item.get("render_blockers") or []:
            blockers[str(blocker)] = blockers.get(str(blocker), 0) + 1
        for warning in item.get("render_warnings") or []:
            warnings[str(warning)] = warnings.get(str(warning), 0) + 1
    diagnostics.update({
        "by_source": by_source, "by_role": by_role,
        "renderable": renderable, "render_modes": modes,
        "render_blockers": blockers, "render_warnings": warnings,
        "presented": len(elements),
        "duplicates_removed": result["duplicates_removed"],
        "self_excluded": result["self_excluded"],
        "desktop_list_shown": shown,
        "desktop_list_omitted": omitted,
        "desktop_list_total": total,
        "omitted_total": result["omitted_total"],
        "known_total": result["known_total"],
        "raw_count": result["raw_count"],
        "emitted_raw_count": result["emitted_raw_count"],
    })
    result["diagnostics"] = diagnostics
    return result


def _postprocess_tree(result: dict[str, Any]) -> dict[str, Any]:
    """Dedup elements, flag windows, and declare render diagnostics."""
    result = dict(result)
    elements = _as_list(result.get("elements"))
    virtual_screen, monitors = _normalize_monitors(result)
    if virtual_screen is not None:
        result["virtual_screen"] = virtual_screen
    if monitors:
        result["monitors"] = monitors
    if result.get("windows") is not None:
        result["windows"] = annotate_windows(
            _as_list(result.get("windows")),
            virtual_screen=virtual_screen, monitors=monitors)
    # v45/v48 self-scan: pannello MUSE//CONTROL/Brave controllo
    # escluso sempre dagli elementi (handle pinnato solo nelle
    # azioni, mai nello scan), contato a parte dai duplicati.
    # _sanitize_elements e' lo stesso filtro+dedup applicato a
    # merge e presentazione stale-cache: nessuna via lo bypassa.
    raw_elements = [e for e in elements if isinstance(e, dict)]
    for item in raw_elements:
        if str(item.get("role", "")) in EDITABLE_ROLES and not (
                item.get("password") or item.get("read_only")) and (
                "Value" not in _patterns_of(item)):
            item.setdefault("editable_unknown", True)
    deduped, self_excluded, removed = _sanitize_elements(
        raw_elements, result)
    result["elements"] = deduped
    omitted_counts = result.get("omitted_counts")
    if not isinstance(omitted_counts, dict):
        omitted_counts = {}
    result["omitted_counts"] = {
        str(k): int(v) for k, v in omitted_counts.items()
        if isinstance(v, (int, float))}
    result["desktop_omitted_unknown"] = bool(
        result.get("desktop_omitted_unknown"))
    # Conteggi fonte unica v48: Desktop shown contato sulla lista
    # finale, omitted dichiarato dal worker (mai emesso), totale e
    # raw ricalcolati dalle componenti presentate.
    _recount_tree(result, self_excluded=self_excluded,
                  duplicates_removed=removed)
    hard_reasons = [
        r for r in _reason_list(result, "truncation_reasons")
        if not _is_soft_truncation_reason(r)]
    soft_reasons = [
        r for r in _reason_list(result, "truncation_reasons")
        if _is_soft_truncation_reason(r)]
    for reason in _reason_list(result, "soft_truncation_reasons"):
        if reason not in soft_reasons:
            soft_reasons.append(reason)
    # Keep the declared list whole for compatibility; the hard/soft
    # split travels alongside and drives carry-over scoping.
    result["truncation_reasons"] = hard_reasons + [
        r for r in soft_reasons
        if r in _reason_list(result, "truncation_reasons")]
    result["hard_truncation_reasons"] = hard_reasons
    result["soft_truncation_reasons"] = soft_reasons
    # The worker sets truncated only for hard limits; a payload that
    # declares truncated with only soft reasons (older worker) is
    # still honoured as partial rather than silently trusted.
    empty_scan = not deduped
    result["empty_scan"] = empty_scan
    if empty_scan:
        result["is_partial"] = True
        result["scan_complete"] = False
        result.setdefault("error_kind", "empty_scan")
    else:
        result["is_partial"] = bool(result.get("truncated"))
    diagnostics = dict(result.get("diagnostics") or {})
    diagnostics.update({
        "desktop_omitted_unknown": result["desktop_omitted_unknown"],
        "omitted_counts": result["omitted_counts"],
        "truncated": bool(result.get("truncated")),
        "truncation_reasons": result["truncation_reasons"],
        "hard_truncation_reasons": hard_reasons,
        "soft_truncation_reasons": soft_reasons,
        "empty_scan": empty_scan,
        "visited": result.get("visited"),
        "debug": result.get("debug") or {},
        "carried_elements": 0,
        "carried_windows": 0,
        "merge_reasons": [],
    })
    result["diagnostics"] = diagnostics
    # Worker schema dichiarato (se presente) e identita' cache v48:
    # uno scan fresco viene sempre ri-filtrato qui sopra, quindi
    # puo' essere timbrato; una cache vecchia senza timbro no.
    if result.get("scan_schema") is not None:
        result["worker_scan_schema"] = result.get("scan_schema")
    _stamp_scan_identity(result)
    return result


def _renderable_count(tree: dict[str, Any]) -> int:
    diagnostics = tree.get("diagnostics") or {}
    if isinstance(diagnostics.get("renderable"), int):
        return int(diagnostics["renderable"])
    return sum(1 for e in tree.get("elements") or [] if e.get("renderable"))


def _degradation_reasons(
    new: dict[str, Any], previous: dict[str, Any] | None
) -> list[str]:
    """Why ``new`` must not replace ``previous`` wholesale (if any).

    A complete scan is always trusted, however small: menus close and
    windows go away. Only a scan that declares truncation, or that
    collapses in a way a complete scan cannot explain (renderable
    count near-zero after a healthy scan, window list suddenly empty),
    is partial and gets merged over the previous tree instead.
    """
    reasons: list[str] = []
    if new.get("empty_scan") or not (new.get("elements") or []):
        reasons.append("empty_scan")
        if previous is not None and (previous.get("windows") or []) \
                and not (new.get("windows") or []):
            reasons.append("windows_empty")
    if previous is None:
        return reasons
    # Scan completo non vuoto: fidato anche se piccolo (menu chiuso).
    # Collapse/windows/raw solo se scan dichiara parziale/troncato.
    if not (new.get("truncated") or new.get("is_partial")
            or new.get("hard_truncation_reasons")):
        return reasons
    if new.get("truncated"):
        reasons.append("truncated")
    prev_renderable = _renderable_count(previous)
    new_renderable = _renderable_count(new)
    if prev_renderable >= 5 and new_renderable < max(2, prev_renderable * 0.35):
        reasons.append("renderable_collapse")
    prev_windows = previous.get("windows") or []
    # An empty window list after a *complete* scan is truth (every
    # window closed), not degradation: carrying Porta qui ghosts for
    # 15 s after that is exactly the stale list the battery saw.
    if len(prev_windows) >= 1 and not (new.get("windows") or []):
        reasons.append("windows_empty")
    prev_raw = int(previous.get("scan_raw_count")
                   or previous.get("raw_count") or 0)
    new_raw = int(new.get("scan_raw_count") or new.get("raw_count") or 0)
    if prev_raw >= 20 and new_raw <= 2:
        reasons.append("raw_collapse")
    return reasons


def _carry_scopes(
    new: dict[str, Any], reasons: list[str]
) -> tuple[set[str] | None, bool]:
    """Which surfaces a partial scan may carry ghosts for.

    Returns ``(sources, carry_windows)``; ``sources=None`` means all.
    A shell truncation must not resurrect a closed menu, and a menu
    truncation must not resurrect closed windows: carry is scoped to
    the surfaces the scan actually failed to complete.
    """
    hard = [
        r for r in _reason_list(new, "truncation_reasons")
        if not _is_soft_truncation_reason(r)]
    soft = [
        r for r in _reason_list(new, "truncation_reasons")
        if _is_soft_truncation_reason(r)]
    if ("renderable_collapse" in reasons
            or "raw_collapse" in reasons) and not hard and not soft:
        # Collapse with no declared scope: carry everything. With
        # declared reasons, the scope below is more precise.
        return None, "windows_empty" in reasons
    if not hard and not soft:
        # Truncated with no declared reason: conservative, carry all.
        return None, "windows_empty" in reasons
    sources: set[str] = set()
    carry_windows = "windows_empty" in reasons
    for reason in hard + soft:
        if reason in ("total_cap", "visited_cap"):
            return None, carry_windows
        if reason in ("toplevel_cap", "budget:toplevel",
                      "toplevel_sibling_error"):
            sources.update(("menu", "popup", "shell"))
            carry_windows = True
            continue
        if reason == "windows_cap":
            carry_windows = True
            continue
        kind, _, scope = reason.partition(":")
        if kind in ("surface_cap", "surface_visited_cap",
                    "shell_reserve", "shell_visited_reserve"):
            sources.add(
                "desktop-list" if scope in ("Progman", "WorkerW")
                else "shell")
            continue
        if scope == "shell-secondary":
            sources.add("shell")
            continue
        if scope in ("menu", "popup", "shell", "focused",
                     "foreground", "next-foreground",
                     "desktop-list", "window"):
            sources.add(scope)
            continue
        return None, carry_windows  # unknown hard reason: be safe
    return sources, carry_windows


def _window_identity(window: dict[str, Any]) -> tuple:
    handle = _int_field(window, "native_handle")
    if handle:
        return ("handle", handle)
    return ("geo", str(window.get("title") or window.get("name")
                       or "").lower(),
            str(window.get("class_name") or ""))


def merge_window_registry(
        fresh: list[dict[str, Any]],
        previous: list[dict[str, Any]] | None,
        *, elapsed_s: float, absence_is_evidence: bool = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
    """Registro finestre persistente unico (v45).

    Uno scan fresco/transitorio (<1 s, parziale, o con una finestra
    nuova vista una volta) non sostituisce il registro: Porta qui
    mostra solo finestre promosse. Promozione: bootstrap senza
    registro precedente, oppure 2 avvistamenti con span >=0,8 s,
    oppure 4 avvistamenti. Rimozione di una promossa: solo assenze
    che sono evidenza (scan completo/enumerazione ok), 2 assenze con
    span >=0,8 s o 4 assenze, comunque entro CARRY_WINDOWS_S; nel
    frattempo resta presentata ``carried_over``. Assenza in scan
    parziale/vuoto non e' evidenza di chiusura. Ritorna
    ``(presentate_promosse, registro_completo, statistiche)``; il
    registro completo va conservato per il merge successivo anche
    se contiene finestre non ancora promosse.
    """
    elapsed_ms = int(max(0.0, elapsed_s) * 1000)
    bootstrap = previous is None
    prev_by_id: dict[tuple, dict[str, Any]] = {}
    for window in previous or []:
        if isinstance(window, dict):
            prev_by_id[_window_identity(window)] = window
    registry: list[dict[str, Any]] = []
    fresh_ids: set[tuple] = set()
    for window in fresh or []:
        if not isinstance(window, dict):
            continue
        identity = _window_identity(window)
        if identity in fresh_ids:
            continue
        fresh_ids.add(identity)
        prev = prev_by_id.get(identity)
        item = copy.deepcopy(window)
        if prev is None:
            seen = 1
            span_ms = 0
            # v47: finestra fresca con handle/titolo e' evidenza
            # Win32 sufficiente per Porta qui subito; isteresi resta
            # solo sulla rimozione, non sull'esposizione.
            promoted = bootstrap or bool(
                _int_field(item, "native_handle")
                and str(item.get("title") or item.get("name") or "").strip())
        else:
            # Finestra legacy senza metadati registro = gia' nota.
            seen = int(prev.get("registry_seen") or 2) + 1 \
                if "registry_seen" in prev else 2
            span_ms = int(prev.get("registry_seen_span_ms") or 0) \
                + elapsed_ms
            promoted = bool(prev.get("registry_promoted", True)) or (
                seen >= 2 and span_ms >= 800) or seen >= 4
        item["registry_seen"] = seen
        item["registry_seen_span_ms"] = span_ms
        item["registry_absent"] = 0
        item["registry_absent_span_ms"] = 0
        item["registry_promoted"] = bool(promoted)
        item["carried_over"] = False
        item["window_age_ms"] = 0
        registry.append(item)
    carried = 0
    for identity, prev in prev_by_id.items():
        if identity in fresh_ids:
            continue
        promoted = bool(prev.get("registry_promoted", True))
        if not promoted:
            # Transitoria mai promossa: sparisce senza aver mai
            # raggiunto Porta qui.
            continue
        absent = int(prev.get("registry_absent") or 0)
        absent_span = int(prev.get("registry_absent_span_ms") or 0)
        if absence_is_evidence:
            absent += 1
            absent_span += elapsed_ms
        effective_age_ms = int(prev.get("window_age_ms") or 0) \
            + elapsed_ms
        if effective_age_ms > int(CARRY_WINDOWS_S * 1000):
            continue
        if absence_is_evidence and (
                (absent >= 2 and absent_span >= 800) or absent >= 4):
            continue
        ghost = copy.deepcopy(prev)
        ghost["registry_absent"] = absent
        ghost["registry_absent_span_ms"] = absent_span
        ghost["registry_promoted"] = True
        ghost["carried_over"] = True
        ghost["window_age_ms"] = effective_age_ms
        ghost["foreground"] = False
        registry.append(ghost)
        carried += 1
    registry.sort(key=lambda w: (
        not str(w.get("title") or w.get("name") or "").strip(),
        str(w.get("title") or w.get("name") or "").lower(),
        _int_field(w, "native_handle")))
    presented = [w for w in registry if w.get("registry_promoted")]
    stats = {
        "windows_presented": len(presented),
        "windows_pending": len(registry) - len(presented),
        "windows_carried": carried,
        "windows_registry": len(registry),
    }
    return presented, registry, stats


def merge_partial_tree(
    new: dict[str, Any],
    previous: dict[str, Any] | None,
    *,
    previous_age_s: float,
) -> dict[str, Any]:
    """Merge a partial scan over the last good tree (hysteresis).

    Fresh elements/windows always win. Missing ones are carried from
    ``previous`` for a bounded time, flagged ``carried_over`` with
    ``element_age_ms``/``window_age_ms``, so one truncated scan cannot
    blank the semantic overlay or the "Porta qui" list; the next
    complete scan drops them immediately. Menu/popup items carry for
    the shortest window (they are transient by nature) and only when
    the new scan is actually partial. Returns ``new`` unchanged (but
    annotated) when there is nothing to merge.
    """
    merged = copy.deepcopy(new)
    reasons = _degradation_reasons(new, previous)
    diagnostics = dict(merged.get("diagnostics") or {})
    diagnostics["merge_reasons"] = reasons
    # v48 identity gate: monitor geometry or control-window
    # identity changed between scans -> previous elements are not
    # carried (they belong to another layout / another panel);
    # windows still merge for Porta qui. Only when both sides
    # declare an identity: an unstamped previous is sanitized
    # below instead of trusted.
    identity_changed = []
    if previous is not None:
        prev_identity = previous.get("scan_identity")
        new_identity = merged.get("scan_identity")
        if isinstance(prev_identity, dict) and \
                isinstance(new_identity, dict):
            if prev_identity.get("monitors") and \
                    new_identity.get("monitors") and \
                    prev_identity.get("monitors") != \
                    new_identity.get("monitors"):
                identity_changed.append("monitor")
            if prev_identity.get("control_handles") and \
                    new_identity.get("control_handles") and \
                    prev_identity.get("control_handles") != \
                    new_identity.get("control_handles"):
                identity_changed.append("control")
    diagnostics["identity_changed"] = identity_changed
    if previous is None:
        presented, registry, stats = merge_window_registry(
            merged.get("windows") or [], None, elapsed_s=0.0)
        merged["windows"] = presented
        merged["window_registry"] = registry
        diagnostics.update(stats)
        merged["is_partial"] = bool(merged.get("truncated"))
        merged["diagnostics"] = diagnostics
        _stamp_scan_identity(merged)
        return merged
    if not reasons:
        # v45: anche uno scan completo passa dal registro unico;
        # non sostituisce Porta qui in blocco (transitori fuori,
        # promosse assenti con isteresi di rimozione).
        prev_registry = previous.get("window_registry") \
            or previous.get("windows") or []
        presented, registry, stats = merge_window_registry(
            merged.get("windows") or [], prev_registry,
            elapsed_s=previous_age_s, absence_is_evidence=True)
        merged["windows"] = presented
        merged["window_registry"] = registry
        diagnostics.update(stats)
        diagnostics["carried_windows"] = stats["windows_carried"]
        merged["is_partial"] = bool(merged.get("truncated"))
        merged["diagnostics"] = diagnostics
        _stamp_scan_identity(merged)
        return merged
    age_ms = int(max(0.0, previous_age_s) * 1000)
    carry_sources, carry_windows_flag = _carry_scopes(new, reasons)
    diagnostics["carry_sources"] = (
        sorted(carry_sources) if carry_sources is not None else "all")
    diagnostics["carry_windows"] = carry_windows_flag
    fresh_keys = {
        str(e.get("semantic_key") or "") for e in merged.get("elements") or []
    }
    fresh_ids = {
        str(e.get("id") or "") for e in merged.get("elements") or []
    }
    # Identity-count matching: a fresh copy with 1px bounds jitter or
    # a recreated runtime id is the same control, so its ghost must
    # not be carried beside it (unstable dup counts). Only the
    # *missing* count of each identity may carry.
    fresh_identity = Counter(
        _identity_of(e) for e in merged.get("elements") or []
        if isinstance(e, dict) and _element_label(e))
    previous_identity = Counter(
        _identity_of(e) for e in previous.get("elements") or []
        if isinstance(e, dict) and _element_label(e))
    carry_allowance = {
        identity: max(0, count - fresh_identity.get(identity, 0))
        for identity, count in previous_identity.items()}
    carried: list[dict[str, Any]] = []
    if previous_age_s <= CARRY_ELEMENTS_S and not identity_changed:
        for item in previous.get("elements") or []:
            if not isinstance(item, dict):
                continue
            # Age is measured from the original scan (carried items
            # accumulate it), so repeated partial scans cannot keep a
            # ghost alive forever; menus expire fastest.
            effective_age_ms = int(item.get("element_age_ms") or 0) + age_ms
            source = str(item.get("source", ""))
            limit_s = (
                CARRY_MENU_S if source in ("menu", "popup")
                else CARRY_ELEMENTS_S)
            if effective_age_ms > int(limit_s * 1000):
                continue
            if carry_sources is not None and source not in carry_sources:
                continue
            if str(item.get("semantic_key") or "") in fresh_keys:
                continue
            if item.get("id") and str(item["id"]) in fresh_ids:
                continue
            if _element_label(item):
                identity = _identity_of(item)
                if carry_allowance.get(identity, 0) <= 0:
                    continue
                carry_allowance[identity] -= 1
            ghost = copy.deepcopy(item)
            ghost["carried_over"] = True
            ghost["stale_element"] = True
            ghost["element_age_ms"] = effective_age_ms
            carried.append(ghost)
    # Renderable first, menus before bulk: the cap must not drop the
    # very items the merge exists to keep.
    source_rank = {"menu": 0, "popup": 1, "shell": 2, "focused": 3}
    carried.sort(key=lambda e: (
        not e.get("renderable"),
        source_rank.get(str(e.get("source", "")), 4),
    ))
    carried = carried[:250]
    if carried:
        merged["elements"] = list(merged.get("elements") or []) + carried
        merged["element_count"] = len(merged["elements"])
    # Finestre sempre dal registro unico: in scan parziale/vuoto
    # l'assenza non e' evidenza, le promosse restano (carried) e
    # uno scan fresco <1s non azzera Porta qui.
    prev_registry = previous.get("window_registry") \
        or previous.get("windows") or []
    presented, registry, win_stats = merge_window_registry(
        merged.get("windows") or [], prev_registry,
        elapsed_s=previous_age_s, absence_is_evidence=False)
    merged["windows"] = presented
    merged["window_registry"] = registry
    diagnostics.update(win_stats)
    carried_windows = [w for w in presented if w.get("carried_over")]
    if not merged.get("monitors") and previous.get("monitors"):
        merged["monitors"] = copy.deepcopy(previous["monitors"])
    if not merged.get("virtual_screen") and previous.get("virtual_screen"):
        merged["virtual_screen"] = copy.deepcopy(previous["virtual_screen"])
    merged["is_partial"] = True
    # v48: carried ghosts pass the same self-filter + dedup as a
    # fresh scan, against the NEW tree identity (foreground panel,
    # control handles): a previous foreground copy must not
    # resurrect as a self control or a recursive-prefix duplicate
    # beside its fresh twin. Counts are then recomputed from the
    # presented components, Desktop included, single source.
    scan_raw_count = merged.get("scan_raw_count")
    merge_diagnostics = dict(diagnostics)
    final_elements, extra_self, extra_dup = _sanitize_elements(
        list(merged.get("elements") or []), merged)
    merged["elements"] = final_elements
    carried = [e for e in final_elements if e.get("carried_over")]
    _recount_tree(
        merged,
        self_excluded=int(merged.get("self_excluded") or 0)
        + extra_self,
        duplicates_removed=int(merged.get("duplicates_removed") or 0)
        + extra_dup)
    # scan_raw_count resta il raw dello scan fresco (diagnosi
    # collapse); raw_count presentato segue l'invariante con carry.
    if isinstance(scan_raw_count, (int, float)):
        merged["scan_raw_count"] = int(scan_raw_count)
    diagnostics = dict(merged.get("diagnostics") or {})
    for _key in ("merge_reasons", "identity_changed",
                 "carry_sources", "carry_windows"):
        if _key in merge_diagnostics:
            diagnostics[_key] = merge_diagnostics[_key]
    diagnostics.update({
        "merge_reasons": reasons,
        "identity_changed": identity_changed,
        "carry_windows": carry_windows_flag,
        "carried_elements": len(carried),
        "carried_windows": len(carried_windows),
        "previous_renderable": _renderable_count(previous),
        "previous_age_ms": age_ms,
    })
    diagnostics.update(win_stats)
    merged["diagnostics"] = diagnostics
    _stamp_scan_identity(merged)
    return merged


def _coerce_worker_error(error: Any) -> UIAError:
    """Build a typed UIAError from a worker error payload, coherently."""
    if isinstance(error, str):
        error = {"message": error}
    if not isinstance(error, dict):
        error = {}
    kind = str(error.get("kind") or "error")
    if kind not in ERROR_KINDS:
        kind = "error"
    candidates = [
        c for c in _as_list(error.get("candidates"))
        if isinstance(c, dict)]
    message = str(error.get("message") or "errore UIA non dettagliato")
    return UIAError(
        message, kind=kind, candidates=candidates,
        ambiguous_action=bool(error.get("ambiguous_action")),
        details={**error, "error_full": str(
            error.get("error_full") or message)},
    )


def _child_env(extra=None):
    """Env figli interni: mai il token agente."""
    env = {k: v for k, v in os.environ.items()
           if k != "MUSE_CONTROL_AGENT_TOKEN"}
    env.update(extra or {})
    env.pop("MUSE_CONTROL_AGENT_TOKEN", None)
    return env


def _clean_powershell_error(text: str) -> str:
    """Strip CLIXML/progress noise from PowerShell stderr (agent parity)."""
    cleaned: list[str] = []
    for line in text.replace("_x000D__x000A_", "\n").splitlines():
        line = line.strip()
        if not line or line.startswith("#< CLIXML") or "<Objs" in line:
            continue
        if line.startswith("<") and 'S="Error"' in line:
            start = line.find(">")
            end = line.rfind("</S>")
            if start >= 0 and end > start:
                line = line[start + 1 : end].strip()
        if line and "Preparazione dei moduli" not in line:
            cleaned.append(line)
    text = "\n".join(cleaned)
    if len(text) > 12000:
        text = text[:6000] + f"\n…[omessi {len(text)-12000} caratteri centrali]…\n" + text[-6000:]
    return text or "errore PowerShell non dettagliato"


def _parse_response_lines(lines: list[str], request_id: int) -> dict[str, Any]:
    """Extract the JSON-lines response for ``request_id`` from raw output.

    Non-JSON diagnostic lines are skipped. Raises UIAError carrying the
    worker's structured error, or a transport error if no matching
    response is present.
    """
    diagnostics: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if not stripped.startswith("{"):
            diagnostics.append(stripped)
            continue
        try:
            payload = json.loads(stripped)
        except ValueError:
            diagnostics.append(stripped)
            continue
        if not isinstance(payload, dict) or payload.get("id") != request_id:
            continue
        if payload.get("ok"):
            result = payload.get("result")
            return result if isinstance(result, dict) else {"value": result}
        raise _coerce_worker_error(payload.get("error"))
    full = _clean_powershell_error("\n".join(diagnostics)) if diagnostics else ""
    detail = " | ".join(diagnostics[-4:])
    raise UIAError(
        "Nessuna risposta UIA valida" + (f": {detail}" if detail else ""),
        kind="transport",
        details={"error_full": full or "nessuna diagnostica stdout",
                 "diagnostics": diagnostics[-100:]},
    )


# ---------------------------------------------------------------------------
# PowerShell worker script (persistent loop + one-shot share this code)
# ---------------------------------------------------------------------------
# Protocol, one JSON object per line on stdin/stdout:
#   request : {"id": N, "op": "tree"|"invoke"|"ping"|"shutdown",
#              "params": {...}}
#   response: {"id": N, "ok": true,  "result": {...}}
#             {"id": N, "ok": false, "error": {"kind": ..., "message": ...,
#                                               "candidates": [...]}}
#   ready   : {"id": 0, "ok": true, "op": "ready", "result": {"pid": ...}}
# With MUSE_CONTROL_UIA_ONESHOT=1 the script answers exactly one request and
# exits, without the ready line. Nothing else may write to stdout.
_WORKER_SCRIPT_PATH = Path(__file__).resolve().parent / "muse_uia_worker.ps1"


def _load_worker_script() -> str:
    """Worker PowerShell da file spedito (v46): niente stringa embedded
    invisibile ai parser/editor; il file è l'esatto payload runtime."""
    return _WORKER_SCRIPT_PATH.read_text(encoding="utf-8-sig")


_WORKER_SCRIPT = _load_worker_script()


def build_worker_script() -> str:
    """Return the PowerShell worker script (persistent and one-shot)."""
    return _WORKER_SCRIPT


_SCRIPT_FILE_CACHE: dict[str, Path] = {}
_SCRIPT_FILE_LOCK = threading.Lock()


def _script_file(script: str) -> Path:
    """Write the worker script once to a temp .ps1 (hash-named).

    The script is ~20k chars: as -EncodedCommand (UTF-16LE base64) it
    exceeds the Windows command-line limit and Popen dies with
    WinError 206 (filename too long) before PowerShell even starts.
    A file keeps the command line tiny for worker and one-shot alike.

    Reuse is verified by content hash, never by name alone: a stale,
    truncated or tampered file at the hash-named path is rewritten
    (via a uniquely named temp file, so concurrent writers cannot
    clobber each other's staging file), and if the target cannot be
    replaced (e.g. locked by a running worker) a uniquely named
    sibling is used instead of executing unverified content.
    """
    record_powershell_payload(script, "uia-worker", "muse_uia")
    data = script.encode("utf-8-sig")  # BOM: PS 5.1 non legge UTF-8 nudo
    digest = hashlib.sha256(data).hexdigest()
    folder = Path(tempfile.gettempdir()) / "muse-control"
    target = folder / f"uia-worker-{digest[:16]}.ps1"

    def verified(path: Path) -> bool:
        try:
            return path.is_file() and hashlib.sha256(
                path.read_bytes()).hexdigest() == digest
        except OSError:
            return False

    with _SCRIPT_FILE_LOCK:
        cached = _SCRIPT_FILE_CACHE.get(digest)
        if cached is not None and verified(cached):
            return cached
        folder.mkdir(parents=True, exist_ok=True)
        if verified(target):
            _SCRIPT_FILE_CACHE[digest] = target
            return target
        handle, staging_name = tempfile.mkstemp(
            dir=str(folder), prefix="uia-worker-", suffix=".tmp")
        staging = Path(staging_name)
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
            if not verified(staging):
                raise OSError("scrittura script UIA non verificata")
            try:
                staging.replace(target)
                chosen = target
            except OSError:
                chosen = folder / (
                    f"uia-worker-{digest[:16]}-{uuid.uuid4().hex[:12]}.ps1")
                staging.replace(chosen)
        finally:
            try:
                staging.unlink(missing_ok=True)
            except OSError:
                pass
        if not verified(chosen):
            raise OSError("script UIA su disco non verificato")
        _SCRIPT_FILE_CACHE[digest] = chosen
        return chosen


def _powershell_command(powershell_exe: str, script: str) -> list[str]:
    return [
        powershell_exe,
        # UIA client calls belong on an STA thread; the default MTA
        # apartment makes some providers marshal/fail unpredictably.
        "-STA",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(_script_file(script)),
    ]


@dataclass
class _Worker:
    proc: Any
    # Bounded: a chatty/broken worker must not grow memory without
    # limit while nobody is waiting on a response.
    lines: "queue.Queue[str | None]" = field(
        default_factory=lambda: queue.Queue(maxsize=512))
    stderr_tail: deque = field(default_factory=lambda: deque(maxlen=50))
    diagnostics: deque = field(default_factory=lambda: deque(maxlen=20))

    @property
    def pid(self) -> int | None:
        return getattr(self.proc, "pid", None)

    def alive(self) -> bool:
        try:
            return self.proc.poll() is None
        except Exception:
            return False


class UIAClient:
    """Long-lived UI Automation client; see module docstring for the API.

    Parameters are keyword-only. ``worker_factory`` and
    ``one_shot_runner`` exist for tests and for embedding; production
    code should leave them unset. ``is_windows`` defaults to the real
    platform and exists so Linux tests can drive a fake worker.
    """

    def __init__(
        self,
        *,
        powershell_exe: str = "powershell.exe",
        request_timeout: float = 10.0,
        tree_timeout: float | None = None,
        invoke_timeout: float | None = None,
        tree_budget_ms: int = 2200,
        invoke_budget_ms: int = 4000,
        startup_timeout: float = 15.0,
        fresh_ttl: float = 1.8,  # >= poll pagina 1,2 s: niente alternanza stale
        stale_ttl: float = 4.0,
        hard_stale_ttl: float = 20.0,
        max_consecutive_failures: int = 3,
        failure_cooldown: float = 30.0,
        enable_one_shot_fallback: bool = True,
        is_windows: bool | None = None,
        worker_factory: WorkerFactory | None = None,
        one_shot_runner: OneShotRunner | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._powershell_exe = powershell_exe
        self._request_timeout = self._checked_timeout(request_timeout)
        # The worker truncates collection at tree_budget_ms and returns a
        # declared partial tree, so the Python deadline only needs a
        # margin over the budget: a 10 s tree wait (and a killed, cold
        # worker afterwards) is exactly the multi-second lag to avoid.
        for _budget in (tree_budget_ms, invoke_budget_ms):
            if not math.isfinite(float(_budget)):
                raise ValueError("Budget UIA deve essere finito")
        self._tree_budget_ms = max(200, min(8000, int(tree_budget_ms)))
        self._invoke_budget_ms = max(500, min(30000, int(invoke_budget_ms)))
        self._tree_timeout = self._checked_timeout(
            tree_timeout
            if tree_timeout is not None
            else min(request_timeout, self._tree_budget_ms / 1000.0 + 1.6)
        )
        self._invoke_timeout = self._checked_timeout(
            invoke_timeout if invoke_timeout is not None else request_timeout
        )
        self._startup_timeout = self._checked_timeout(startup_timeout)
        if not all(math.isfinite(float(v)) for v in (
                fresh_ttl, stale_ttl, hard_stale_ttl, failure_cooldown)):
            raise ValueError("TTL/cooldown UIA devono essere finiti")
        if fresh_ttl < 0 or stale_ttl < fresh_ttl or hard_stale_ttl < stale_ttl:
            raise ValueError("TTL cache non validi: serve 0 <= fresh <= stale <= hard")
        if max_consecutive_failures < 1 or failure_cooldown < 0:
            raise ValueError("Parametri di restart non validi")
        self._fresh_ttl = float(fresh_ttl)
        self._stale_ttl = float(stale_ttl)
        self._hard_stale_ttl = float(hard_stale_ttl)
        self._max_failures = int(max_consecutive_failures)
        self._failure_cooldown = float(failure_cooldown)
        self._fallback_enabled = bool(enable_one_shot_fallback)
        self._is_windows = (sys.platform == "win32") if is_windows is None else bool(is_windows)
        self._worker_factory = worker_factory
        self._one_shot_runner = one_shot_runner
        self._clock = clock
        self._wall_clock = wall_clock

        self._op_lock = threading.Lock()       # serializes worker/one-shot ops
        self._cache_lock = threading.Lock()    # guards cache + refresh flag
        self._worker: _Worker | None = None
        self._next_id = 0
        self._restarts = 0
        self._consecutive_failures = 0
        self._disabled_until = 0.0
        self._last_error = ""
        self._last_error_full = ""
        self._last_attempts: list[dict[str, Any]] = []
        self._cache: dict[str, Any] | None = None
        self._cache_source = ""
        self._cached_at = 0.0
        self._refreshing = False
        self._refresh_owner = 0
        self._next_refresh_owner = 0
        self._cache_generation = 0
        self._scan_seq = 0
        self._last_scan_partial = False
        self._scanned_at_ms: int | None = None
        # Windows survive invoke-invalidation (elements do not: a menu
        # the invoke just closed must not be carried back as a ghost),
        # so a partial scan right after an invoke still has a stable
        # "Porta qui" list to merge over.
        self._last_windows: list[dict[str, Any]] = []
        self._last_windows_at = 0.0

    # -- public API ---------------------------------------------------------
    def tree(
        self, *, force_refresh: bool = False, timeout: float | None = None,
        budget_ms: int | None = None
    ) -> dict[str, Any]:
        """Semantic UI tree with stale-while-revalidate caching.

        Result keys follow the existing agent shape (``supported``,
        ``platform``, ``elements``, ``focused``, ``truncated``, ``debug``)
        plus ``stale``, ``cache_age_ms`` and ``source``
        (``worker``/``one-shot``/``cache``/``stale-cache``/``none``).
        Each element carries id/name/role/automation_id/class_name/
        native_handle/bounds/enabled/offscreen/focused/value/patterns/
        state/depth/source, where source is one of focused, menu, popup
        (owned/XAML popups, dialogs, dropdowns), shell (primary +
        secondary taskbars), foreground, desktop-list, window. Elements
        are semantically deduped (``duplicate_count``/``sources``);
        ``raw_count`` is pre-dedup, ``diagnostics`` declares how many
        are renderable and why the rest are not, ``windows`` flags the
        Brave control window instead of dropping it, and collection
        truncation is declared in ``truncation_reasons``. Elements carry
        ``renderable``/``render_mode`` (overlay/list/none) so menu items
        with broken geometry still render as a list. Partial scans are
        merged over the last good tree (``is_partial``, carried items
        flagged) instead of blanking the UI. Freshness is explicit:
        ``scanned_at_ms`` (wall clock, scan completion), ``age_ms``
        (since completion), ``data_age_ms`` (age + scan duration),
        ``freshness``, ``scan_seq`` and ``refreshing``. Failures keep
        the same shape with a typed ``error_kind`` and still carry the
        last known windows for "Porta qui" when recent.
        """
        requested_budget = None
        if budget_ms is not None:
            requested_budget = max(200, min(8000, int(budget_ms)))
        effective_timeout = self._checked_timeout(
            timeout if timeout is not None else (
                max(self._tree_timeout,
                    requested_budget / 1000.0 + 1.8)
                if requested_budget else self._tree_timeout)
        )
        # One total deadline for the whole call: waiting for an
        # in-flight refresh, waiting for the op lock (an invoke may
        # hold it) and the fetch itself share it. Previously each
        # phase got the full timeout and the op-lock wait was
        # unbounded, so a scan could block for invoke+tree timeouts.
        deadline = time.monotonic() + effective_timeout

        def remaining() -> float:
            return deadline - time.monotonic()

        if not self._is_windows:
            return {
                "supported": False,
                "platform": platform.system(),
                "elements": [],
                "focused": None,
                "error": "UI Automation disponibile solo su Windows",
                "error_kind": "unavailable",
                "raw_count": 0, "element_count": 0, "duplicates_removed": 0,
                "windows": [], "diagnostics": {},
                "stale": False,
                "cache_age_ms": 0,
                "age_ms": None, "data_age_ms": None,
                "scanned_at_ms": None, "scan_seq": self._scan_seq,
                "freshness": "none", "is_partial": False,
                "scan_complete": False, "refreshing": False,
                "source": "none",
            }
        cached = self._cached_tree()
        if cached is not None:
            result, age = cached
            if not force_refresh and age < self._fresh_ttl:
                return self._present(result, stale=False, age=age, source="cache")
            if (age < self._stale_ttl and not force_refresh) or (
                self._refreshing and not force_refresh
                and age < self._hard_stale_ttl
            ):
                # Never queue behind an in-flight refresh (or block a
                # poll for a full rescan) while a usable tree exists.
                self._start_background_refresh(effective_timeout, requested_budget)
                presented = self._present(
                    result, stale=True, age=age, source="stale-cache"
                )
                presented["refreshing"] = True
                return presented
        # One refresh flag for every path (background, stale-while-
        # revalidate and force): a force call during an in-flight
        # refresh joins it instead of queueing a second full scan
        # behind the op lock.
        entry_scan_seq = self._scan_seq
        refresh_token = self._acquire_refresh(max(0.0, remaining()))
        if refresh_token is not None and remaining() <= 0.05:
            # Waited the whole budget for the previous refresh:
            # serve stale/timeout shape, do not start a second
            # full-length scan past the deadline.
            self._release_refresh(refresh_token)
            refresh_token = None
        if refresh_token is None:
            cached = self._cached_tree()
            if cached is not None and cached[1] < self._hard_stale_ttl:
                presented = self._present(
                    cached[0], stale=True, age=cached[1],
                    source="stale-cache")
                presented["refreshing"] = True
                return presented
            return {
                "supported": False, "platform": "Windows",
                "elements": [], "focused": None,
                "error": "Refresh UIA gia in corso",
                "error_kind": "timeout",
                "raw_count": 0, "element_count": 0,
                "duplicates_removed": 0, "windows": [],
                "diagnostics": {}, "stale": False, "cache_age_ms": 0,
                "age_ms": None, "data_age_ms": None,
                "scanned_at_ms": self._scanned_at_ms,
                "scan_seq": self._scan_seq, "freshness": "none",
                "is_partial": False, "scan_complete": False,
                "refreshing": True, "source": "none",
            }
        cached = self._cached_tree()
        if cached is not None and self._scan_seq != entry_scan_seq \
                and cached[1] < self._fresh_ttl:
            # The refresh we waited on already satisfied this call.
            self._release_refresh(refresh_token)
            return self._present(
                cached[0], stale=False, age=cached[1], source="cache")
        with self._cache_lock:
            fetch_generation = self._cache_generation
        if remaining() < 0.6:
            # Residuo insufficiente per uno scan vitale: stale
            # dichiarato + refresh pieno schedulato, niente worker
            # avviato per essere ucciso a 0,1 s (v42).
            self._release_refresh(refresh_token)
            if effective_timeout >= 0.6:
                self._start_background_refresh(self._tree_timeout)
            cached = self._cached_tree()
            if cached is not None and cached[1] < self._hard_stale_ttl:
                presented = self._present(
                    cached[0], stale=True, age=cached[1],
                    source="stale-cache")
                presented["refreshing"] = True
                presented["complete"] = False
                presented["scan_complete"] = False
                return presented
            return {
                "supported": False, "platform": "Windows",
                "elements": [], "focused": None,
                "error": "Residuo deadline UIA insufficiente: refresh pieno schedulato",
                "error_kind": "timeout", "raw_count": 0,
                "element_count": 0, "duplicates_removed": 0,
                "windows": [], "diagnostics": {}, "stale": True,
                "cache_age_ms": 0, "age_ms": None,
                "data_age_ms": None, "scanned_at_ms": self._scanned_at_ms,
                "scan_seq": self._scan_seq, "freshness": "none",
                "is_partial": True, "scan_complete": False,
                "complete": False, "refreshing": True, "source": "none",
            }
        try:
            if not self._op_lock.acquire(timeout=max(0.0, remaining())):
                raise UIATimeoutError(
                    "Scan UIA oltre deadline in attesa del worker "
                    "(invoke in corso): nessuna scansione avviata")
            try:
                result, source = self._fetch_tree(
                    max(0.05, remaining()), requested_budget)
            finally:
                self._op_lock.release()
        except UIAError as exc:
            self._release_refresh(refresh_token)
            with self._cache_lock:
                self._scan_seq += 1
                self._last_scan_partial = True
                self._scanned_at_ms = int(self._wall_clock() * 1000)
            cached = self._cached_tree()
            if cached is not None:
                result, age = cached
                if age < self._hard_stale_ttl:
                    presented = self._present(
                        result, stale=True, age=age, source="stale-cache"
                    )
                    presented["error"] = str(exc)
                    presented["error_kind"] = exc.kind
                    presented["error_full"] = exc.error_full
                    presented["error_details"] = exc.details
                    presented["attempts"] = exc.details.get("attempts", [])
                    presented["diagnosis"] = exc.details.get("diagnosis", "")
                    presented["complete"] = False
                    presented["scan_complete"] = False
                    presented["is_partial"] = True
                    presented["truncated"] = True
                    presented["empty_scan"] = exc.kind == "empty_scan"
                    presented["freshness"] = "partial"
                    presented["scan_seq"] = self._scan_seq
                    presented["scanned_at_ms"] = self._scanned_at_ms
                    return presented
            # Even with no usable tree, keep "Porta qui" populated
            # from the last known windows for a bounded time instead
            # of letting it blink out on every worker hiccup.
            carried_windows: list[dict[str, Any]] = []
            with self._cache_lock:
                windows_age_ms = int(max(
                    0.0, self._clock() - self._last_windows_at) * 1000)
                for window in self._last_windows:
                    if not window.get("registry_promoted", True):
                        continue  # transitoria mai promossa
                    # Same effective-age rule and limit as the
                    # partial-scan merge: already-carried age plus
                    # time since the last store, capped at
                    # CARRY_WINDOWS_S (not double-counted, not 2x).
                    effective_age_ms = int(
                        window.get("window_age_ms") or 0) + windows_age_ms
                    if effective_age_ms > int(CARRY_WINDOWS_S * 1000):
                        continue
                    ghost = copy.deepcopy(window)
                    ghost["carried_over"] = True
                    ghost["window_age_ms"] = effective_age_ms
                    carried_windows.append(ghost)
            return {
                "supported": False,
                "platform": "Windows",
                "elements": [],
                "focused": None,
                "error": str(exc),
                "error_full": exc.error_full,
                "error_details": exc.details,
                "attempts": exc.details.get("attempts", []),
                "diagnosis": exc.details.get("diagnosis", ""),
                "error_kind": exc.kind,
                "empty_scan": exc.kind == "empty_scan",
                "complete": False,
                "raw_count": 0, "element_count": 0, "duplicates_removed": 0,
                "windows": carried_windows,
                "diagnostics": {
                    "carried_windows": len(carried_windows),
                    "merge_reasons": ["scan_failed"] if carried_windows else [],
                },
                "stale": bool(carried_windows),
                "cache_age_ms": 0,
                "age_ms": None, "data_age_ms": None,
                "scanned_at_ms": self._scanned_at_ms,
                "scan_seq": self._scan_seq,
                "freshness": "stale" if carried_windows else "none",
                "is_partial": bool(carried_windows),
                "scan_complete": False, "refreshing": False,
                "source": "none",
            }
        try:
            stored = self._store_cache(
                result, source, generation=fetch_generation)
        finally:
            self._release_refresh(refresh_token)
        with self._cache_lock:
            invalidated = fetch_generation != self._cache_generation
        presented = self._present(
            stored, stale=invalidated, age=0.0, source=source)
        if invalidated:
            # A click/invoke invalidated the cache while this scan
            # was in flight: the tree may predate the action, so it
            # is declared stale (and was not cached) instead of
            # being served as the fresh post-action tree.
            presented["invalidated_during_scan"] = True
            presented["scan_complete"] = False
            # v38/v45: voci menu/popup/shell/focused pre-azione mai
            # cliccabili (menu stale dopo dismiss/azione).
            kept = []
            for element in presented.get("elements") or []:
                if isinstance(element, dict) and element.get("source") in {
                        "menu", "popup", "shell", "focused"}:
                    continue
                if isinstance(element, dict):
                    element = dict(element)
                    element["carried_over"] = True
                kept.append(element)
            presented["elements"] = kept
            presented["element_count"] = len(kept)
        return presented

    def invoke(
        self,
        name: str = "",
        role: str = "",
        automation_id: str = "",
        *,
        element_id: str = "",
        native_handle: int = 0,
        timeout: float | None = None,
        expand_only: bool = False,
        allow_physical_input: bool = False,
        source: str = "",
        expected_bounds: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Semantically activate one control; raise UIAError on failure.

        At least one of ``name``, ``automation_id``, ``element_id`` (the
        tree element ``id``) is required; ``role`` and ``native_handle``
        (owning window handle) disambiguate. Search scope order: open
        menus, popups, shell/taskbars, foreground window, then each
        other top-level window (never a desktop-root scan; the Brave
        control window is skipped unless its handle is pinned). Names
        compare normalized, so ``Apri`` matches a ``&Apri`` menu item,
        and semantic duplicates do not count as ambiguous ties. The
        result reports ``method`` (invoke/expand/collapse/select/toggle/
        legacy-default-action/already-expanded/coordinate-click/focus),
        ``acted`` (False for focus/already-expanded), ``scope``,
        ``source`` and ``attempts``. The Start button is verified
        (menu actually toggled) with a hit-tested coordinate-click
        fallback when its patterns no-op, as Win11's do; a generic
        pattern-less control gets the same safe fallback. Bounds from
        the recent cached tree are passed as ``expected_*`` so the
        fallback refuses if the control moved since the scan. Any
        invoke that reached the worker invalidates the tree cache,
        success or not: the UI may have changed either way.
        """
        return self._activate(
            name, role, automation_id, element_id=element_id,
            native_handle=native_handle, timeout=timeout, mode="invoke",
            expand_only=expand_only,
            allow_physical_input=allow_physical_input, source=source,
            expected_bounds=expected_bounds)

    def hover(
        self,
        name: str = "",
        role: str = "",
        automation_id: str = "",
        *,
        element_id: str = "",
        native_handle: int = 0,
        timeout: float | None = None,
        allow_physical_input: bool = False,
        source: str = "",
        expected_bounds: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Semantically hover one control to open its submenu.

        ExpandCollapse.Expand when the control can expand (verified
        Expanded), otherwise focus plus a hit-tested mouse *move* --
        never Invoke/Toggle and never a coordinate click, so a
        covered ``Nuovo`` item cannot fire its neighbour. Result
        ``method`` is hover-expand / already-expanded / hover-move /
        focus; ``submenu_expanded`` declares the verified state when
        the pattern reports one. Cache invalidation matches invoke:
        a submenu may have opened.
        """
        return self._activate(
            name, role, automation_id, element_id=element_id,
            native_handle=native_handle, timeout=timeout, mode="hover",
            allow_physical_input=allow_physical_input, source=source,
            expected_bounds=expected_bounds)

    def semantic_hover(
        self, name: str, role: str, automation_id: str = "", **kwargs: Any
    ) -> dict[str, Any]:
        """Hover alias mirroring :meth:`semantic_invoke`."""
        return self.hover(name, role, automation_id, **kwargs)

    def set_value(self, name: str = "", role: str = "",
                  automation_id: str = "", *, text: str,
                  element_id: str = "", native_handle: int = 0,
                  source: str = "",
                  expected_bounds: dict[str, Any] | None = None,
                  timeout: float | None = None,
                  targeted_window: bool | None = None) -> dict[str, Any]:
        return self._activate(
            name, role, automation_id, element_id=element_id,
            native_handle=native_handle, timeout=timeout,
            mode="set_value", text=text, source=source,
            expected_bounds=expected_bounds,
            targeted_window=(bool(native_handle)
                             if targeted_window is None
                             else targeted_window))

    def focus(self, name: str = "", role: str = "",
              automation_id: str = "", *, element_id: str = "",
              native_handle: int = 0, source: str = "",
              expected_bounds: dict[str, Any] | None = None,
              timeout: float | None = None,
              targeted_window: bool | None = None) -> dict[str, Any]:
        return self._activate(
            name, role, automation_id, element_id=element_id,
            native_handle=native_handle, timeout=timeout, mode="focus",
            source=source, expected_bounds=expected_bounds,
            targeted_window=(bool(native_handle)
                             if targeted_window is None
                             else targeted_window))

    def resolve(self, name: str = "", role: str = "",
                automation_id: str = "", *, element_id: str = "",
                native_handle: int = 0, source: str = "",
                expected_bounds: dict[str, Any] | None = None,
                timeout: float | None = None,
                targeted_window: bool | None = None) -> dict[str, Any]:
        """Resolve exact identity without acting (claim gate v47)."""
        return self._activate(
            name, role, automation_id, element_id=element_id,
            native_handle=native_handle, timeout=timeout, mode="resolve",
            source=source, expected_bounds=expected_bounds,
            targeted_window=(bool(native_handle)
                             if targeted_window is None
                             else targeted_window))

    def window_fields(
            self, native_handle: int, *,
            timeout: float | None = None) -> dict[str, Any]:
        """Campi Edit/Text di UNA finestra hwnd (v53 targeted).

        AutomationElement.FromHandle + discendenti nel worker,
        indipendente dallo scan globale: se lo scan e' stale-cache
        budget:shell e il campo Blocco note non e' in elenco, la
        scoperta targeted lo trova comunque nella sua finestra.
        Sola lettura: nessun focus/clic/tastiera.
        """
        handle = int(native_handle or 0)
        if not handle:
            raise UIAError("window_fields: native_handle mancante",
                           kind="invalid_request")
        if not self._is_windows:
            raise UIAUnavailableError(
                "window_fields disponibile solo su Windows")
        effective_timeout = self._checked_timeout(
            timeout if timeout is not None else self._invoke_timeout)
        params = {"native_handle": handle,
                  "budget_ms": self._invoke_budget_ms}
        deadline = time.monotonic() + effective_timeout
        if not self._op_lock.acquire(timeout=effective_timeout):
            raise UIATimeoutError(
                "window_fields oltre deadline in attesa del worker",
                ambiguous_action=False)
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0.05:
                raise UIATimeoutError(
                    "window_fields oltre deadline prima dell'invio",
                    ambiguous_action=False)
            if not self._worker_disabled():
                try:
                    result = self._worker_request(
                        "window_fields", params, remaining)
                    source = "worker"
                except UIAError as exc:
                    if not self._fallback_enabled or exc.kind not in (
                            "transport", "unavailable"):
                        raise
                    result = self._one_shot(
                        "window_fields", params,
                        max(0.05, deadline - time.monotonic()))
                    source = "one-shot"
            elif self._fallback_enabled:
                result = self._one_shot(
                    "window_fields", params, remaining)
                source = "one-shot"
            else:
                raise UIAUnavailableError(
                    "Worker UIA in cooldown: " + self._last_error)
        finally:
            self._op_lock.release()
        result = dict(result or {})
        result.setdefault("fields", [])
        result.setdefault("native_handle", handle)
        result.setdefault("owner_native_handle", handle)
        result["targeted_window"] = True
        result["discovery"] = "uia-from-handle"
        result["source"] = source
        result["mouse_used"] = False
        result["keyboard_used"] = False
        result["verified"] = bool(result.get("verified"))
        return result

    def point_action(self, x: int, y: int, mode: str = "left", *,
                     delta_x: int = 0, delta_y: int = 0,
                     pattern: str = "",
                     root_handle: int = 0, child_handle: int = 0,
                     root_class: str = "", child_class: str = "",
                     process_name: str = "",
                     timeout: float | None = None,
                     budget_ms: int | None = None) -> dict[str, Any]:
        """Azione UIA sull'elemento sotto il punto (v54 diretto).

        AutomationElement.FromPoint nel worker: Invoke/Toggle/
        Select/Expand/Scroll/SetFocus senza cursore ne' HUD.
        v59: se FromPoint restituisce solo Pane (Start reale),
        il worker cerca targeted nel subtree tray/finestra usando
        gli handle Win32 gia' risolti dal chiamante.
        acted=False = nessun pattern: il chiamante ripiega su
        PostMessage WM_* all'hwnd figlio.
        """
        if not self._is_windows:
            raise UIAUnavailableError(
                "point_action disponibile solo su Windows")
        effective_timeout = self._checked_timeout(
            timeout if timeout is not None else self._invoke_timeout)
        forced = str(pattern or "").strip().lower()
        if forced not in ("", "invoke", "legacy", "toggle", "select",
                          "expand", "probe"):
            raise UIAError(f"pattern point_action non valido: {forced!r}",
                           kind="bad_request")
        params = {"x": int(x), "y": int(y), "mode": str(mode),
                  "delta_x": int(delta_x), "delta_y": int(delta_y),
                  "pattern": forced,
                  "root_handle": int(root_handle or 0),
                  "child_handle": int(child_handle or 0),
                  "root_class": str(root_class or ""),
                  "child_class": str(child_class or ""),
                  "process_name": str(process_name or ""),
                  "budget_ms": max(150, min(
                      self._invoke_budget_ms,
                      int(budget_ms) if budget_ms is not None
                      else self._invoke_budget_ms))}
        deadline = time.monotonic() + effective_timeout
        if not self._op_lock.acquire(timeout=effective_timeout):
            raise UIATimeoutError(
                "point_action oltre deadline in attesa del worker",
                ambiguous_action=False)
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0.05:
                raise UIATimeoutError(
                    "point_action oltre deadline prima dell'invio",
                    ambiguous_action=False)
            if not self._worker_disabled():
                try:
                    result = self._worker_request(
                        "point_action", params, remaining)
                except UIAError as exc:
                    if not self._fallback_enabled or exc.kind not in (
                            "transport", "unavailable"):
                        raise
                    result = self._one_shot(
                        "point_action", params,
                        max(0.05, deadline - time.monotonic()))
            elif self._fallback_enabled:
                result = self._one_shot(
                    "point_action", params, remaining)
            else:
                raise UIAUnavailableError(
                    "Worker UIA in cooldown: " + self._last_error)
        finally:
            self._op_lock.release()
            self.invalidate_cache()
        result = dict(result or {})
        result["mouse_used"] = False
        result["keyboard_used"] = False
        result["input_mode"] = "direct-uia-from-point"
        return result

    def _activate(
        self,
        name: str,
        role: str,
        automation_id: str,
        *,
        element_id: str,
        native_handle: int,
        timeout: float | None,
        mode: str,
        expand_only: bool = False,
        text: str = "",
        source: str = "",
        expected_bounds: dict[str, Any] | None = None,
        allow_physical_input: bool = False,
        targeted_window: bool = False,
    ) -> dict[str, Any]:
        name = str(name or "").strip()
        role = str(role or "").strip()
        automation_id = str(automation_id or "").strip()
        element_id = str(element_id or "").strip()
        targeted = bool(targeted_window and native_handle and mode in {
            "resolve", "set_value", "focus"})
        if not name and not automation_id and not element_id \
                and not targeted:
            raise UIAError(
                "Nome, automation_id o element_id mancante",
                kind="invalid_request",
            )
        if len(name) > 500 or len(automation_id) > 500 or len(element_id) > 200:
            raise UIAError("Identificatore controllo troppo lungo", kind="invalid_request")
        effective_timeout = self._checked_timeout(
            timeout if timeout is not None else self._invoke_timeout
        )
        if not self._is_windows:
            raise UIAUnavailableError("Invoke semantico disponibile solo su Windows")
        # Start senza source dichiarata: scope shell esplicito, cosi'
        # il fallback identita' alternativa (Button/StartButton o
        # Custom/Start) nel worker cerca nella taskbar e non in un
        # foreground omonimo (v48, Start fallback not_visible).
        if not source and _is_start_element({
                "name": name, "role": role or "Button",
                "automation_id": automation_id, "source": "shell"}):
            source = "shell"
        # Identita' controllo nota prima dell'invalidazione cache:
        # un resolve che torna un elemento del pannello self va
        # rifiutato, mai reclamato come campo (v48).
        known_control_handles = set()
        cached_before = self._cached_tree()
        if cached_before is not None:
            known_control_handles.update(
                _control_handles_of(cached_before[0]))
        for window in self._last_windows or []:
            if isinstance(window, dict) and (
                    window.get("is_control_window")
                    or window.get("is_control_browser")
                    or "muse//control" in str(
                        window.get("title") or "").lower()):
                handle = _int_field(window, "native_handle")
                if handle:
                    known_control_handles.add(handle)
        params = {
            "name": name,
            "role": role,
            "automation_id": automation_id,
            "element_id": element_id,
            "native_handle": int(native_handle or 0),
            "budget_ms": self._invoke_budget_ms,
            "mode": mode,
            "expand_only": bool(expand_only),
            "text": str(text or ""),
            "source": str(source or ""),
            "allow_physical_input": bool(
                allow_physical_input and mode in {"invoke", "hover"}),
            "targeted_window": targeted,
        }
        # Bounds espliciti del campo selezionato vincono sulla cache:
        # un omonimo altrove non deve diventare il target.
        if isinstance(expected_bounds, dict):
            try:
                params.update({
                    "expected_x": int(expected_bounds["x"]),
                    "expected_y": int(expected_bounds["y"]),
                    "expected_width": int(expected_bounds["width"]),
                    "expected_height": int(expected_bounds["height"]),
                })
            except (KeyError, TypeError, ValueError):
                pass
        if "expected_x" not in params and not targeted:
            params.update(self._expected_bounds(
                name=name, role=role, automation_id=automation_id,
                element_id=element_id))
        # The op-lock wait shares the invoke deadline: queueing
        # behind a long scan used to block unboundedly, then run a
        # full-length invoke. A lock timeout means the request was
        # never sent, so it is provably not ambiguous.
        deadline = time.monotonic() + effective_timeout
        try:
            if not self._op_lock.acquire(timeout=effective_timeout):
                raise UIATimeoutError(
                    "Invoke oltre deadline in attesa del worker "
                    "(scan in corso): azione non inviata",
                    ambiguous_action=False)
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0.05:
                    raise UIATimeoutError(
                        "Invoke oltre deadline prima dell'invio: "
                        "azione non inviata",
                        ambiguous_action=False)
                result, source = self._invoke_locked(params, remaining)
            finally:
                self._op_lock.release()
        finally:
            self.invalidate_cache()
        result = dict(result)
        result["source"] = source
        method = str(result.get("method") or "").lower()
        coordinate = any(marker in method for marker in (
            "coordinate", "hover-move", "click-at"))
        if coordinate:
            result["mouse_used"] = True
            result.setdefault("mouse_restored", False)
            result["input_mode"] = "physical-sendinput"
        else:
            result.setdefault("mouse_used", False)
            result.setdefault("input_mode", "semantic-uia")
        result.setdefault("keyboard_used", False)
        if mode == "set_value":
            # v45: foreground cambiato durante SetValue e' un fatto
            # separato, non un verify fallito se il valore e' stato
            # riletto uguale.
            result.setdefault("foreground_changed", False)
            # Contratto target v45: nomi unici, keyboard mai usato.
            result["keyboard_used"] = False
            result.setdefault("target", {
                "native_handle": None, "process_name": "",
                "title": "", "window_key": ""})
            for _key in ("foreground_before", "foreground_after"):
                _value = result.get(_key)
                if isinstance(_value, int) and _value:
                    result[_key] = {
                        "native_handle": _value, "process_name": "",
                        "title": "", "window_key": f"hwnd:{_value}"}
                elif not isinstance(_value, dict):
                    result[_key] = {
                        "native_handle": None, "process_name": "",
                        "title": "", "window_key": ""}
            result.setdefault("abort_reason", "")
            result.setdefault("typed_chars", 0)
            if result.get("value_verified"):
                result["verified"] = True
        if mode == "resolve":
            result_handle = _int_field(result, "native_handle")
            if "muse//control" in str(
                    result.get("name") or "").lower() or (
                    result_handle
                    and result_handle in known_control_handles):
                raise UIAError(
                    "Resolve rifiutato: elemento del pannello "
                    "MUSE//CONTROL (self), cercare il campo non-self",
                    kind="not_found")
            result["resolved"] = bool(result.get("resolved"))
            result["verified"] = bool(
                result["resolved"] and result.get("verified"))
            result["acted"] = False
        if not isinstance(result.get("verified"), bool):
            result["verified"] = bool(result.get("acted") or
                                      result.get("invoked") or
                                      result.get("hovered"))
        return result


    def _expected_bounds(
        self, *, name: str, role: str, automation_id: str, element_id: str
    ) -> dict[str, int]:
        """Bounds the caller saw for this control, from the recent cache.

        Only a unique, recent (<= stale TTL), valid-bounds match is
        passed; the worker's coordinate fallback refuses to click if
        the live centre no longer lies inside them. No match, no hint:
        the fallback then relies on hit-testing alone.
        """
        cached = self._cached_tree()
        if cached is None:
            return {}
        tree, age = cached
        if age > self._stale_ttl:
            return {}
        # Score instead of exact-filtering: a Start button cached as
        # Button and reclassified Custom (or a stale runtime id after
        # an Explorer restart) must still yield its bounds hint, or
        # the coordinate fallback loses its moved-control guard.
        # Only a clear winner is passed; a genuine tie yields no hint.
        compatible = {
            "button": {"button", "custom", "splitbutton", "listitem"},
            "custom": {"custom", "button", "splitbutton", "listitem",
                       "menuitem", "edit", "document", "combobox"},
            "menuitem": {"menuitem", "custom", "listitem"},
            "listitem": {"listitem", "custom", "button", "menuitem"},
            "splitbutton": {"splitbutton", "button", "custom"},
            # Edit instabile (v48): il twin Custom/Document dello
            # stesso campo deve dare il bounds hint, altrimenti il
            # resolve perde il vincolo anti-omonimo.
            "edit": {"edit", "document", "combobox", "custom"},
            "document": {"document", "edit", "custom"},
            "combobox": {"combobox", "edit", "custom"},
        }
        control_handles = set(_control_handles_of(tree))
        scored: list[tuple[int, dict[str, Any]]] = []
        for item in tree.get("elements") or []:
            if not isinstance(item, dict) or item.get("carried_over"):
                continue
            # Mai bounds hint da un controllo self in cache: il
            # resolve Edit deve vincolarsi al campo non-self (v48).
            if _is_self_element(
                    item, control_handles,
                    foreground_is_control=bool(
                        tree.get("foreground_is_control"))):
                continue
            if not _bounds_valid(item):
                continue
            score = 0
            if element_id and str(item.get("id", "")) == element_id:
                score += 8
            if automation_id:
                if _aid_norm(item.get("automation_id")) == _aid_norm(
                        automation_id):
                    score += 6
                elif not (name and _normalized_label(
                        _element_label(item))
                        == _normalized_label(name)):
                    continue
            if name:
                if _normalized_label(_element_label(item)) \
                        == _normalized_label(name):
                    score += 4
                elif score < 6:
                    continue
            if role:
                item_role = str(item.get("role", "")).lower()
                if item_role == role.lower():
                    score += 3
                elif item_role in compatible.get(role.lower(), set()):
                    score += 1
                elif score < 6:
                    continue
            if _is_start_element(item) and (
                    _display_name(name).lower() in ("start", "avvio")
                    or (_aid_norm(automation_id).endswith("startbutton")
                        and "restart" not in _aid_norm(automation_id))):
                score += 4
            if str(item.get("source", "")) in ("menu", "popup", "shell"):
                score += 1
            if score >= 4:
                scored.append((score, item))
        if not scored:
            return {}
        scored.sort(key=lambda pair: pair[0], reverse=True)
        if len(scored) > 1 and scored[0][0] == scored[1][0]:
            # Identical-bounds duplicates are one control, not a tie.
            top_bounds = _bounds(scored[0][1])
            if any(_bounds(item) != top_bounds
                   for score, item in scored[1:]
                   if score == scored[0][0]):
                return {}
        item = scored[0][1]
        return {
            "expected_x": _int_field(item, "x"),
            "expected_y": _int_field(item, "y"),
            "expected_width": _int_field(item, "width"),
            "expected_height": _int_field(item, "height"),
        }

    def semantic_invoke(
        self, name: str, role: str, automation_id: str = "", **kwargs: Any
    ) -> dict[str, Any]:
        """Alias matching the current ``agent.py`` method name/signature."""
        return self.invoke(name, role, automation_id, **kwargs)

    def ping(self, *, timeout: float | None = None) -> dict[str, Any]:
        """Start/check the worker; never raises. One-shot is not pinged."""
        try:
            effective_timeout = self._checked_timeout(
                timeout if timeout is not None else self._request_timeout
            )
        except ValueError as exc:
            return {"ok": False, "source": "none", "error": str(exc)}
        if not self._is_windows:
            return {"ok": False, "source": "none", "error": "solo Windows"}
        started = time.monotonic()
        try:
            if not self._op_lock.acquire(timeout=effective_timeout):
                return {"ok": False, "source": "worker",
                        "error": "worker occupato oltre deadline ping"}
            try:
                remaining = effective_timeout - (
                    time.monotonic() - started)
                result = self._worker_request(
                    "ping", {}, max(0.05, remaining))
            finally:
                self._op_lock.release()
            return {
                "ok": True,
                "source": "worker",
                "pid": result.get("pid"),
                "latency_ms": int((time.monotonic() - started) * 1000),
            }
        except UIAError as exc:
            return {"ok": False, "source": "worker", "error": str(exc)}

    def status(self) -> dict[str, Any]:
        """Non-starting snapshot of worker/cache health."""
        worker = self._worker
        with self._cache_lock:
            cache_age = (
                max(0.0, self._clock() - self._cached_at)
                if self._cache is not None
                else None
            )
            refreshing = self._refreshing
            scan_seq = self._scan_seq
            scanned_at_ms = self._scanned_at_ms
            is_partial = bool(
                self._last_scan_partial or
                (self._cache and (self._cache.get("is_partial")
                                  or self._cache.get("truncated"))))
            cache_valid = _cache_identity_valid(self._cache) \
                if self._cache is not None else False
            cache_schema = (self._cache.get("scan_schema")
                            if isinstance(self._cache, dict)
                            else None)
        disabled_for = max(0.0, self._disabled_until - self._clock())
        return {
            "supported": self._is_windows,
            "platform": "Windows" if self._is_windows else platform.system(),
            "worker_alive": bool(worker and worker.alive()),
            "worker_pid": worker.pid if worker else None,
            "restarts": self._restarts,
            "consecutive_failures": self._consecutive_failures,
            "worker_disabled_for_s": round(disabled_for, 3),
            "one_shot_fallback": self._fallback_enabled,
            "tree_budget_ms": self._tree_budget_ms,
            "tree_timeout_s": self._tree_timeout,
            "invoke_budget_ms": self._invoke_budget_ms,
            "cache_age_ms": int(cache_age * 1000) if cache_age is not None else None,
            "age_ms": int(cache_age * 1000) if cache_age is not None else None,
            "scanned_at_ms": scanned_at_ms,
            "scan_seq": scan_seq,
            "is_partial": is_partial,
            "freshness": (
                "none" if cache_age is None and not is_partial else
                "partial" if self._last_scan_partial else
                "partial" if is_partial and cache_age is not None and cache_age < self._fresh_ttl else
                "fresh" if cache_age is not None and cache_age < self._fresh_ttl else
                "stale-partial" if is_partial else "stale"),
            "refreshing": refreshing,
            "last_error": self._last_error,
            "last_error_full": self._last_error_full,
            "last_attempts": list(self._last_attempts),
            "worker_script_sha256": _worker_sha256(),
            "scan_schema": SCAN_SCHEMA_VERSION,
            "cache_schema": cache_schema,
            "cache_valid": cache_valid,
        }

    def invalidate_cache(self) -> None:
        with self._cache_lock:
            self._cache = None
            self._cache_source = ""
            self._cached_at = 0.0
            # A background refresh started before this invalidation must
            # not resurrect the pre-invoke tree when it lands.
            self._cache_generation += 1

    def close(self) -> None:
        """Stop the worker (graceful shutdown, then terminate/kill).

        One total deadline covers the shutdown handshake and the
        terminate/kill escalation, and pipes are closed even when the
        worker already exited. The client remains usable: the next
        operation restarts the worker.
        """
        with self._op_lock:
            worker = self._worker
            self._worker = None
            if worker is None:
                return
            deadline = time.monotonic() + 2.5
            if worker.alive():
                try:
                    self._send(worker, self._new_request("shutdown", {}))
                    self._wait_response(
                        worker, self._next_id,
                        max(0.05, min(1.0, deadline - time.monotonic())))
                except Exception:
                    pass
            self._stop_worker(
                worker, timeout=max(0.05, deadline - time.monotonic()))

    def __enter__(self) -> "UIAClient":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    # -- tree fetch / cache -------------------------------------------------
    def _fetch_tree(self, timeout: float,
                    budget_ms: int | None = None) -> tuple[dict[str, Any], str]:
        """Worker/one-shot bidirezionale con attempts e empty gate.

        Uno scan 0/0 su Windows non e' successo: e' empty_scan e
        prova l'altro canale. Se one-shot fallisce/vuoto mentre il
        worker e' in cooldown, cooldown azzerato e un retry worker.
        Ogni tentativo dichiara source/ok/kind/elapsed/budget.
        """
        deadline = time.monotonic() + timeout
        attempts: list[dict[str, Any]] = []

        def remaining() -> float:
            return deadline - time.monotonic()

        def params() -> dict[str, Any]:
            cap = budget_ms if budget_ms is not None else self._tree_budget_ms
            budget = min(cap, int(remaining() * 800))
            return {"budget_ms": max(200, budget)}

        def attempt(source: str, fn) -> dict[str, Any] | None:
            started = time.monotonic()
            budget_ms = params()["budget_ms"]
            try:
                raw = fn()
                result = _postprocess_tree(raw)
                empty = bool(result.get("empty_scan") or
                             not (result.get("elements") or []))
                attempts.append({
                    "source": source, "ok": not empty,
                    "error_kind": "empty_scan" if empty else "",
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                    "budget_ms": budget_ms,
                    "elements": len(result.get("elements") or []),
                    "windows": len(result.get("windows") or []),
                    "debug": result.get("debug") or {},
                })
                if empty:
                    raise UIAError(
                        f"Scan UIA vuoto 0/0 da {source}",
                        kind="empty_scan",
                        details={"error_full": (
                            f"source={source}; elements=0; "
                            f"windows={len(result.get('windows') or [])}; "
                            f"visited={result.get('visited')}; "
                            f"debug={result.get('debug') or {}}"),
                            "attempts": list(attempts),
                            "diagnosis": "empty_scan: desktop Windows senza controlli UIA"}) 
                result["attempts"] = list(attempts)
                result["fallback_reason"] = (
                    attempts[0].get("error_kind", "") if len(attempts) > 1 else "")
                self._last_attempts = list(attempts)
                return result
            except UIAError as exc:
                if not attempts or attempts[-1].get("source") != source or \
                        attempts[-1].get("ok"):
                    attempts.append({
                        "source": source, "ok": False,
                        "error_kind": exc.kind,
                        "error": str(exc),
                        "error_full": exc.error_full,
                        "returncode": exc.details.get("returncode"),
                        "elapsed_ms": int((time.monotonic() - started) * 1000),
                        "budget_ms": budget_ms,
                    })
                exc.details.setdefault("attempts", list(attempts))
                exc.details.setdefault("diagnosis",
                    "worker/one-shot attempts nei dettagli; log completo in error_full")
                self._last_attempts = list(attempts)
                self._last_error = str(exc)
                self._last_error_full = exc.error_full
                raise

        last_error: UIAError | None = None
        worker_was_disabled = self._worker_disabled()
        for _ in range(2):
            # v43 soglia vitale: mai avviare/uccidere worker con
            # residuo 0,1 s (budget minimo worker 200 ms).
            if self._worker_disabled() or remaining() <= 0.6:
                break
            try:
                result = attempt("worker", lambda: self._worker_request(
                    "tree", params(), remaining()))
                return result, "worker"
            except UIAError as exc:
                last_error = exc
                if exc.kind == "timeout":
                    raise
                if exc.kind == "empty_scan":
                    break  # vuoto worker: subito one-shot, niente retry uguale
                if exc.kind not in ("transport", "unavailable"):
                    break
                if self._worker_disabled():
                    break
        if self._fallback_enabled and remaining() > 1.5:
            try:
                result = attempt("one-shot", lambda: self._one_shot(
                    "tree", params(), remaining()))
                return result, "one-shot"
            except UIAError as exc:
                # Conserva entrambe le cause: worker_error non sparisce.
                if last_error is not None:
                    exc.details["worker_error"] = str(last_error)
                    exc.details["worker_error_full"] = last_error.error_full
                last_error = exc
                if exc.kind == "timeout":
                    raise
        if worker_was_disabled and remaining() > 0.3:
            self._disabled_until = 0.0
            self._consecutive_failures = 0
            try:
                result = attempt("worker-retry", lambda: self._worker_request(
                    "tree", params(), remaining()))
                return result, "worker"
            except UIAError as exc:
                if last_error is not None:
                    exc.details["fallback_error"] = str(last_error)
                    exc.details["fallback_error_full"] = last_error.error_full
                last_error = exc
        if last_error is not None:
            last_error.details["attempts"] = list(attempts)
            self._last_attempts = list(attempts)
            raise last_error
        raise UIAUnavailableError("Worker UIA non disponibile")

    def _cached_tree(self) -> tuple[dict[str, Any], float] | None:
        with self._cache_lock:
            if self._cache is None:
                return None
            if not _cache_identity_valid(self._cache):
                # v48: cache vecchia (schema/worker diversi) mai
                # servita come controlli: bypassava esclusione
                # self e dedup. Solo le finestre dichiarate
                # sopravvivono per Porta qui; gli elementi no.
                windows = self._cache.get("window_registry") \
                    or self._cache.get("windows") or []
                if windows:
                    self._last_windows = copy.deepcopy(
                        [w for w in windows if isinstance(w, dict)])
                    self._last_windows_at = self._cached_at
                self._cache = None
                self._cache_source = ""
                self._cached_at = 0.0
                return None
            age = max(0.0, self._clock() - self._cached_at)
            return copy.deepcopy(self._cache), age

    def _store_cache(
        self, result: dict[str, Any], source: str,
        generation: int | None = None,
    ) -> dict[str, Any]:
        """Merge a fresh scan over the last good tree and cache it.

        Partial/degraded scans are merged with hysteresis (see
        :func:`merge_partial_tree`) instead of replacing a healthy
        tree with a truncated one -- the scan-to-scan blanking of the
        overlay and of "Porta qui". Stamps ``scan_seq`` and
        ``scanned_at_ms`` (wall-clock completion; scan start is
        ``scanned_at_ms - elapsed_ms``). Returns the stored tree.
        """
        with self._cache_lock:
            if generation is not None and generation != self._cache_generation:
                return copy.deepcopy(result)  # invalidated while fetching
            previous = self._cache
            previous_age = (
                max(0.0, self._clock() - self._cached_at)
                if previous is not None else 0.0
            )
            if previous is not None and \
                    not _cache_identity_valid(previous):
                # Cache vecchia: elementi mai portati nel merge,
                # solo finestre Porta qui dichiarate (v48).
                windows = previous.get("window_registry") \
                    or previous.get("windows") or []
                if windows and not self._last_windows:
                    self._last_windows = copy.deepcopy(
                        [w for w in windows if isinstance(w, dict)])
                    self._last_windows_at = self._cached_at
                previous = None
            if previous is None and self._last_windows:
                # Post-invoke: elements must not come back, but the
                # window list still merges for "Porta qui" stability.
                previous = {"elements": [], "windows": [
                                w for w in self._last_windows
                                if w.get("registry_promoted", True)],
                            "window_registry": self._last_windows,
                            "diagnostics": {}}
                previous_age = max(0.0, self._clock() - self._last_windows_at)
            merged = merge_partial_tree(
                result, previous, previous_age_s=previous_age)
            self._last_scan_partial = bool(
                merged.get("is_partial") or merged.get("truncated"))
            self._scan_seq += 1
            self._scanned_at_ms = int(self._wall_clock() * 1000)
            merged["scan_seq"] = self._scan_seq
            merged["scanned_at_ms"] = self._scanned_at_ms
            elapsed = merged.get("elapsed_ms")
            merged["scan_started_at_ms"] = (
                self._scanned_at_ms - int(elapsed)
                if isinstance(elapsed, (int, float)) else None
            )
            self._cache = copy.deepcopy(merged)
            self._cache_source = source
            self._cached_at = self._clock()
            if merged.get("window_registry") or merged.get("windows"):
                # Registro completo (anche pending): uno scan fresco
                # non lo sostituisce, lo aggiorna con isteresi.
                self._last_windows = copy.deepcopy(
                    merged.get("window_registry")
                    or merged["windows"])
                self._last_windows_at = self._cached_at
            return merged

    @staticmethod
    def _present(
        result: dict[str, Any], *, stale: bool, age: float, source: str
    ) -> dict[str, Any]:
        presented = copy.deepcopy(result)
        presented.setdefault("elements", [])
        presented.setdefault("windows", [])
        presented.setdefault("diagnostics", {})
        # v48 presentazione: mai controlli self/duplicati da
        # stale-cache. Cache con schema/identita' vecchi: elementi
        # vuoti, restano solo windows Porta qui e metadati
        # dichiarati. Cache corrente: filtro self + dedup +
        # recount a ogni presentazione, anche se il contenuto
        # fosse stato avvelenato dopo lo store.
        from_cache = source in ("cache", "stale-cache")
        if from_cache and not _cache_identity_valid(presented):
            dropped = len([e for e in presented["elements"]
                           if isinstance(e, dict)])
            presented["elements"] = []
            presented["cache_invalidated"] = True
            presented["cache_invalidated_reason"] = (
                "scan cache schema/identita' non correnti: "
                "elementi scartati, solo finestre/metadati")
            presented["cache_invalidated_dropped"] = dropped
            presented["empty_scan"] = True
            presented["is_partial"] = True
            presented["truncated"] = True
            _recount_tree(
                presented,
                self_excluded=int(
                    presented.get("self_excluded") or 0),
                duplicates_removed=int(
                    presented.get("duplicates_removed") or 0))
        else:
            elements, extra_self, extra_dup = _sanitize_elements(
                [e for e in presented["elements"]
                 if isinstance(e, dict)], presented)
            presented["elements"] = elements
            _recount_tree(
                presented,
                self_excluded=int(
                    presented.get("self_excluded") or 0) + extra_self,
                duplicates_removed=int(
                    presented.get("duplicates_removed") or 0)
                + extra_dup)
            if not elements:
                presented["empty_scan"] = True
        presented.setdefault("scan_schema", SCAN_SCHEMA_VERSION)
        age_ms = int(max(0.0, age) * 1000)
        elapsed = presented.get("elapsed_ms")
        is_partial = bool(
            presented.get("is_partial") or presented.get("truncated"))
        presented["stale"] = stale
        presented["cache_age_ms"] = age_ms
        presented["age_ms"] = age_ms
        # Oldest data in the tree is from scan start, not completion:
        # a 1.4s scan served "fresh" is already 1.4s old at the top.
        presented["data_age_ms"] = age_ms + (
            int(elapsed) if isinstance(elapsed, (int, float)) else 0)
        presented.setdefault("scanned_at_ms", None)
        presented.setdefault("scan_seq", 0)
        presented["is_partial"] = is_partial
        # v38: complete presentato mai su stale/data vecchia/invalidata.
        presented["scan_complete"] = bool(
            not presented.get("empty_scan")
            and bool(presented.get("elements"))
            and not is_partial and not stale
            and presented["data_age_ms"] <= 2500
            and not presented.get("invalidated_during_scan"))
        presented["freshness"] = (
            "stale-partial" if stale and is_partial else
            "stale" if stale else
            "partial" if is_partial else "fresh"
        )
        presented.setdefault("refreshing", False)
        presented["source"] = source
        return presented

    def _acquire_refresh(self, wait_s: float = 0.0) -> int | None:
        """Take the single refresh flag; optionally wait for it.

        Returns an owner token, or None if another refresh (background
        or synchronous/force) is already in flight. Only the owner
        may clear the flag, so a finishing background refresh cannot
        clear a force refresh that started after it, or vice versa.
        """
        deadline = time.monotonic() + max(0.0, wait_s)
        while True:
            with self._cache_lock:
                if not self._refreshing:
                    self._refreshing = True
                    self._next_refresh_owner += 1
                    self._refresh_owner = self._next_refresh_owner
                    return self._refresh_owner
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.01)

    def _release_refresh(self, token: int | None) -> None:
        if token is None:
            return
        with self._cache_lock:
            if self._refresh_owner == token:
                self._refreshing = False
                self._refresh_owner = 0

    def _start_background_refresh(self, timeout: float,
                                  budget_ms: int | None = None) -> None:
        token = self._acquire_refresh(0.0)
        if token is None:
            return
        with self._cache_lock:
            generation = self._cache_generation

        def refresh() -> None:
            try:
                with self._op_lock:
                    result, source = self._fetch_tree(timeout, budget_ms)
                self._store_cache(result, source, generation=generation)
            except Exception as exc:  # keep serving stale until hard TTL
                self._last_error = str(exc)
            finally:
                self._release_refresh(token)

        try:
            threading.Thread(
                target=refresh, daemon=True,
                name="muse-control-uia-refresh").start()
        except Exception as exc:
            self._release_refresh(token)
            self._last_error = str(exc)

    # -- invoke -------------------------------------------------------------
    def _invoke_locked(
        self, params: dict[str, Any], timeout: float
    ) -> tuple[dict[str, Any], str]:
        # Only a worker that cannot even start may fall back to one-shot:
        # at that point the request provably was never sent. ``timeout``
        # is one total deadline across startup, send/wait and fallback.
        deadline = time.monotonic() + timeout

        def remaining() -> float:
            return deadline - time.monotonic()

        if not self._worker_disabled():
            try:
                worker = self._ensure_worker(timeout=max(0.05, remaining()))
            except UIAError as exc:
                if not self._fallback_enabled:
                    raise
                self._last_error = str(exc)
            else:
                if remaining() <= 0.05:
                    raise UIATimeoutError(
                        "Invoke oltre deadline prima dell'invio: "
                        "azione non inviata")
                return self._send_and_wait(
                    worker, "invoke", params, remaining()), "worker"
        elif not self._fallback_enabled:
            raise UIAUnavailableError(
                "Worker UIA in cooldown dopo errori ripetuti: " + self._last_error
            )
        if remaining() <= 0.05:
            raise UIATimeoutError(
                "Invoke oltre deadline prima dell'invio: azione non inviata")
        try:
            return self._one_shot("invoke", params, remaining()), "one-shot"
        except UIATimeoutError as exc:
            raise UIATimeoutError(
                "Invoke one-shot senza risposta: l'azione potrebbe essere "
                "gia avvenuta, non ritentare automaticamente",
                ambiguous_action=True,
            ) from exc

    # -- worker transport ---------------------------------------------------
    def _worker_request(
        self, op: str, params: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        worker = self._ensure_worker(timeout=timeout)
        remaining = deadline - time.monotonic()
        if remaining <= 0.05:
            # Handshake riuscito ma deadline gia' consumata: il worker
            # non deve restare vivo/registrato dopo un timeout.
            self._kill_worker(
                worker,
                f"Worker UIA avviato oltre deadline di {timeout:.1f} s")
            raise UIATimeoutError(
                f"Worker UIA avviato oltre deadline di {timeout:.1f} s")
        return self._send_and_wait(worker, op, params, remaining)

    def _send_and_wait(
        self, worker: _Worker, op: str, params: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        request = self._new_request(op, params)
        try:
            self._send(worker, request)
        except UIAError as exc:
            self._kill_worker(worker, str(exc))
            if op == "invoke":
                raise UIAError(
                    "Invio invoke al worker fallito: esito ambiguo, "
                    "non ritentare automaticamente",
                    kind="transport",
                    ambiguous_action=True,
                ) from exc
            raise
        try:
            result = self._wait_response(worker, request["id"], timeout)
        except UIATimeoutError as exc:
            self._kill_worker(worker, str(exc))
            if op == "invoke":
                raise UIATimeoutError(
                    "Invoke senza risposta dal worker: l'azione potrebbe "
                    "essere gia avvenuta, non ritentare automaticamente",
                    ambiguous_action=True,
                ) from exc
            raise
        except UIAError as exc:
            if exc.kind == "transport":
                self._kill_worker(worker, str(exc))
                if op == "invoke":
                    raise UIAError(
                        "Worker terminato durante invoke: esito ambiguo, "
                        "non ritentare automaticamente",
                        kind="transport",
                        ambiguous_action=True,
                    ) from exc
            raise
        self._consecutive_failures = 0
        self._disabled_until = 0.0
        return result

    def _new_request(self, op: str, params: dict[str, Any]) -> dict[str, Any]:
        self._next_id += 1
        return {"id": self._next_id, "op": op, "params": params}

    @staticmethod
    def _send(worker: _Worker, request: dict[str, Any]) -> None:
        stdin = getattr(worker.proc, "stdin", None)
        if stdin is None:
            raise UIAError("Worker UIA senza stdin", kind="transport")
        try:
            stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
            stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            raise UIAError(
                f"Scrittura al worker UIA fallita: {exc}", kind="transport"
            ) from exc

    def _wait_response(
        self, worker: _Worker, request_id: int, timeout: float
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise UIATimeoutError(
                    f"Worker UIA senza risposta entro {timeout:.1f} s"
                )
            try:
                line = worker.lines.get(timeout=remaining)
            except queue.Empty:
                raise UIATimeoutError(
                    f"Worker UIA senza risposta entro {timeout:.1f} s"
                ) from None
            if line is None:  # EOF: worker exited
                detail = self._worker_detail(worker)
                raise UIAError(
                    "Worker UIA terminato" + (f": {detail}" if detail else ""),
                    kind="transport",
                )
            stripped = line.strip()
            if not stripped:
                continue
            if not stripped.startswith("{"):
                worker.diagnostics.append(stripped)
                continue
            try:
                payload = json.loads(stripped)
            except ValueError:
                worker.diagnostics.append(stripped)
                continue
            if not isinstance(payload, dict) or payload.get("id") != request_id:
                # Stray/late line: keep waiting for our response.
                worker.diagnostics.append(stripped[:200])
                continue
            if payload.get("ok"):
                result = payload.get("result")
                return result if isinstance(result, dict) else {"value": result}
            raise _coerce_worker_error(payload.get("error"))

    def _ensure_worker(self, timeout: float | None = None) -> _Worker:
        worker = self._worker
        if worker is not None and worker.alive():
            return worker
        if worker is not None:
            self._worker = None
            self._stop_worker(worker, timeout=0.5)  # close its pipes
            self._record_failure("worker terminato")
            if self._worker_disabled():
                raise UIAUnavailableError(
                    "Worker UIA in cooldown dopo errori ripetuti: "
                    + self._last_error
                )
        if self._worker_disabled():
            raise UIAUnavailableError(
                "Worker UIA in cooldown dopo errori ripetuti: " + self._last_error
            )
        script = build_worker_script()
        command = _powershell_command(self._powershell_exe, script)
        try:
            if self._worker_factory is not None:
                proc = self._worker_factory(command, script)
            else:
                creationflags = 0
                if sys.platform == "win32":
                    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                env = _child_env()
                env["MUSE_CONTROL_UIA_ONESHOT"] = "0"  # persistent, whatever parent set
                proc = subprocess.Popen(
                    command,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="replace",
                    bufsize=1,
                    env=env,
                    creationflags=creationflags,
                )
        except OSError as exc:
            self._record_failure(str(exc))
            raise UIAUnavailableError(
                f"Avvio worker UIA fallito: {exc}"
            ) from exc
        worker = _Worker(proc=proc)
        self._start_pumps(worker)
        try:
            # Handshake: id 0 ready line, emitted after Add-Type
            # succeeds. Bounded by both the startup timeout and the
            # caller's remaining deadline, whichever is sooner.
            startup_budget = self._startup_timeout
            if timeout is not None:
                startup_budget = min(startup_budget, max(0.05, timeout))
            self._wait_response(worker, 0, startup_budget)
        except UIAError as exc:
            detail = self._worker_detail(worker)
            self._stop_worker(worker)
            message = f"Worker UIA non pronto: {exc}"
            if detail:
                message += f" ({detail})"
            self._record_failure(message)
            raise UIAUnavailableError(message) from exc
        if self._restarts or self._consecutive_failures:
            self._restarts += 1
        self._worker = worker
        return worker

    @staticmethod
    def _start_pumps(worker: _Worker) -> None:
        def put_bounded(line: str | None) -> None:
            # Queue is bounded; on overflow drop the oldest line
            # (diagnostics/stale responses) rather than blocking the
            # pump or growing memory. The EOF sentinel (None) must
            # always land, even if that means clearing the queue.
            while True:
                try:
                    worker.lines.put_nowait(line)
                    return
                except queue.Full:
                    try:
                        worker.lines.get_nowait()
                    except queue.Empty:
                        continue

        def pump_stdout() -> None:
            try:
                stdout = getattr(worker.proc, "stdout", None)
                if stdout is not None:
                    for line in stdout:
                        put_bounded(line)
            except Exception:
                pass
            finally:
                put_bounded(None)

        def pump_stderr() -> None:
            try:
                stderr = getattr(worker.proc, "stderr", None)
                if stderr is not None:
                    for line in stderr:
                        if line.strip():
                            worker.stderr_tail.append(line.strip())
            except Exception:
                pass

        threading.Thread(target=pump_stdout, daemon=True).start()
        threading.Thread(target=pump_stderr, daemon=True).start()

    def _worker_detail(self, worker: _Worker) -> str:
        parts = list(worker.diagnostics)[-20:]
        if worker.stderr_tail:
            parts.append(_clean_powershell_error("\n".join(worker.stderr_tail)))
        text = " | ".join(part for part in parts if part)
        return text if len(text) <= 12000 else text[:6000] + "…[omessi]…" + text[-6000:]

    def _kill_worker(self, worker: _Worker, reason: str) -> None:
        if self._worker is worker:
            self._worker = None
        self._stop_worker(worker, timeout=1.0)
        self._record_failure(reason)

    @staticmethod
    def _stop_worker(worker: _Worker, timeout: float = 2.0) -> None:
        """Terminate/kill within one deadline; close every pipe."""
        proc = worker.proc
        deadline = time.monotonic() + max(0.05, timeout)

        def remaining() -> float:
            return max(0.0, deadline - time.monotonic())

        try:
            stdin = getattr(proc, "stdin", None)
            if stdin is not None:
                stdin.close()
        except Exception:
            pass
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=max(0.05, remaining() * 0.6))
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                    try:
                        proc.wait(timeout=max(0.05, remaining()))
                    except Exception:
                        pass
        except Exception:
            pass
        finally:
            for stream_name in ("stdin", "stdout", "stderr"):
                try:
                    stream = getattr(proc, stream_name, None)
                    if stream is not None:
                        stream.close()
                except Exception:
                    pass

    def _record_failure(self, reason: str) -> None:
        self._last_error = reason[:2000]
        self._last_error_full = reason[:12000]
        self._consecutive_failures += 1
        if self._consecutive_failures >= self._max_failures:
            self._disabled_until = self._clock() + self._failure_cooldown

    def _worker_disabled(self) -> bool:
        return self._clock() < self._disabled_until

    # -- one-shot fallback --------------------------------------------------
    def _one_shot(
        self, op: str, params: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        request = self._new_request(op, params)
        started = time.monotonic()
        if self._one_shot_runner is not None:
            return self._one_shot_runner(request, timeout)
        script = build_worker_script()
        script_sha = hashlib.sha256(script.encode("utf-8")).hexdigest()
        command = _powershell_command(self._powershell_exe, script)
        script_name = Path(command[-1]).name if command else ""
        env = _child_env()
        env["MUSE_CONTROL_UIA_ONESHOT"] = "1"
        creationflags = 0
        if sys.platform == "win32":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            completed = subprocess.run(
                command,
                input=json.dumps(request, ensure_ascii=False) + "\n",
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout, env=env,
                check=False, creationflags=creationflags,
            )
        except subprocess.TimeoutExpired as exc:
            stdout = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            stderr = exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            full = _clean_powershell_error(stdout + "\n" + stderr)
            raise UIATimeoutError(
                f"UIA one-shot senza risposta entro {timeout:.1f} s: {full[:500]}",
            ) from exc
        except OSError as exc:
            raise UIAUnavailableError(f"Avvio UIA one-shot fallito: {exc}") from exc
        elapsed_ms = int((time.monotonic() - started) * 1000)
        try:
            return _parse_response_lines(completed.stdout.splitlines(), request["id"])
        except UIAError as exc:
            stdout_diag = "\n".join(
                line for line in completed.stdout.splitlines()
                if line.strip() and not line.strip().startswith("{"))
            full = _clean_powershell_error(
                "\n".join(part for part in (stdout_diag, completed.stderr) if part.strip()))
            details = {
                **exc.details, "error_full": full,
                "returncode": completed.returncode,
                "elapsed_ms": elapsed_ms, "op": op,
                "request_id": request["id"],
                "script_name": script_name,
                "script_sha256": script_sha,
                "stdout_tail": completed.stdout[-4000:],
                "stderr_full": _clean_powershell_error(completed.stderr),
                "diagnosis": "one-shot PowerShell: returncode/stdout/stderr completi nei dettagli",
            }
            if exc.kind == "transport":
                raise UIAError(
                    "UIA one-shot fallita (returncode="
                    f"{completed.returncode}, script={script_name}): {full}",
                    kind="transport", details=details) from exc
            exc.details.update(details)
            exc.error_full = full
            raise

    @staticmethod
    def _checked_timeout(value: float) -> float:
        try:
            timeout = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Timeout UIA non numerico") from exc
        # NaN slips past ``<= 0`` and poisons every deadline computed
        # from it; infinity must not silently become the cap either.
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Timeout UIA deve essere finito e positivo")
        return min(timeout, 120.0)
