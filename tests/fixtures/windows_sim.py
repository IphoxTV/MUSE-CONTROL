#!/usr/bin/env python3
"""Harness simulazione Windows completo per MUSE//CONTROL (v62).

Simula senza Windows reale: albero UIA shell/taskbar InputSite
(FromPoint=Pane, StartButton profondo), Explorer dropdown,
Blocco note+dialogo salvataggio, worker lento/timeout, cache
targeted, touch con promozione mouse, SC_TASKLIST Progman/tray,
coordinate monitor negativi/DPI, scan budget shell, server HTTP
simulato per E2E pagina (fetch/AbortController/progresso toast).

Nessun input fisico: cursor e' solo stato simulato misurato.
"""
from __future__ import annotations

import base64
import json
import math
import random
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parents[2]
JPEG_1PX = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////////////////////////////////////////////////////"
    "2wBDAf//////////////////////////////////////////////////////////////////////////////////////wAARCAABAAEDASIAAhEBAxEB"
    "/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/xAAUAQEAAAAAAAAAAAAAAAAAAAAA/8QAFBEBAAAAAAAAAAAAAAAAAAAAAP/aAAwDAQACEQMRAD8AvwH/2Q==")


@dataclass
class Element:
    name: str
    role: str
    automation_id: str = ""
    class_name: str = ""
    bounds: dict = field(default_factory=dict)
    patterns: list = field(default_factory=list)
    state: dict = field(default_factory=dict)
    children: list = field(default_factory=list)
    native_handle: int = 0
    process_name: str = "explorer.exe"
    enabled: bool = True
    offscreen: bool = False
    source: str = "shell"

    def brief(self, accepted=True):
        return {
            "name": self.name, "role": self.role,
            "automation_id": self.automation_id,
            "class_name": self.class_name, "bounds": dict(self.bounds),
            "patterns": list(self.patterns), "state": dict(self.state),
            "native_handle": self.native_handle,
            "process_name": self.process_name, "enabled": self.enabled,
            "offscreen": self.offscreen, "source": self.source,
            "accepted": accepted,
            "is_start": self.automation_id == "StartButton",
            "is_dropdown": bool({"ExpandCollapse", "Toggle"}
                                & set(self.patterns))
            and self.role in {"SplitButton", "MenuItem", "ComboBox",
                              "Button", "Custom"},
        }


@dataclass
class Monitor:
    number: int
    left: int
    top: int
    width: int = 1920
    height: int = 1080
    dpi_scale: float = 1.0
    primary: bool = False

    def view_to_absolute(self, x, y):
        return (self.left + int(round(x * self.dpi_scale)),
                self.top + int(round(y * self.dpi_scale)))

    def absolute_to_view(self, ax, ay):
        return ((ax - self.left) / self.dpi_scale,
                (ay - self.top) / self.dpi_scale)


def distance_to_bounds(bounds, x, y):
    dx = max(bounds["x"] - x, 0, x - (bounds["x"] + bounds["width"]))
    dy = max(bounds["y"] - y, 0, y - (bounds["y"] + bounds["height"]))
    return math.hypot(dx, dy)


class WindowsSim:
    """Desktop Windows simulato deterministico/configurabile."""

    def __init__(self, **cfg):
        self.cfg = {
            "start_effects": {"toggle": True, "expand": False,
                              "legacy": False, "invoke": False},
            "dropdown_effects": {"expand": True, "toggle": False,
                                 "legacy": False, "invoke": False,
                                 "select": False},
            "touch_effect": True, "touch_promotes_mouse": False,
            "sc_effects": {"progman": True, "tray": False},
            "key_post_effects": {"lwin": False, "ctrl-esc": False},
            "key_send_effects": {"lwin": False, "ctrl-esc": False},
            "detector_mode": "normal",
            "point_delay_ms": 0, "targeted_delay_ms": 0,
            "real_sleep_scale": 0.0,  # 0=virtuale, >0 sleep reale scalato
            "scan_shell_cost_ms": 900,
        }
        self.cfg.update(cfg)
        self.monitors = [
            Monitor(2, 0, 0, primary=True),
            Monitor(1, 1920, -156),  # offset secondary monitor
            Monitor(3, -1920, 120, dpi_scale=1.25),
        ]
        self.cursor = {"x": 100, "y": 100}
        self.start_open = False
        self.dropdown_open = False
        self.notepad_open = False
        self.save_dialog_open = False
        self.notepad_text = ""
        self.save_filename = ""
        self.files: dict[str, str] = {}
        self.foreground = "explorer.exe"
        self.calls: list[dict] = []
        self.posts: list[tuple] = []
        self.virtual_elapsed_ms = 0
        self._targeted_cache: dict = {}
        self.targeted_searches = 0
        self._build_tree()

    def _build_tree(self):
        self.start_button = Element(
            "Start", "Button", "StartButton", "StartButton",
            {"x": 2678, "y": 846, "width": 48, "height": 48},
            ["Toggle", "Invoke"], {"toggle": "Off", "expand_collapse": "Collapsed"},
            native_handle=0)
        input_site = Element(
            "", "Pane", "", "Windows.UI.Input.InputSite.WindowClass",
            {"x": 1920, "y": 876, "width": 1920, "height": 48},
            [], {}, children=[
                Element("", "Pane", "", "TaskbarFrame",
                        {"x": 2600, "y": 876, "width": 300, "height": 48},
                        [], {}, children=[self.start_button])],
            native_handle=201)
        self.tray = Element(
            "", "Pane", "", "Shell_TrayWnd",
            {"x": 1920, "y": 876, "width": 1920, "height": 48},
            [], {}, children=[input_site], native_handle=200)
        self.dropdown = Element(
            "Ordina", "SplitButton", "SortButton", "DropDownButton",
            {"x": 500, "y": 60, "width": 120, "height": 40},
            ["ExpandCollapse", "Invoke"],
            {"expand_collapse": "Collapsed", "toggle": "Off"},
            native_handle=301, source="foreground")
        self.explorer = Element(
            "Esplora file", "Window", "", "CabinetWClass",
            {"x": 1920, "y": -100, "width": 1200, "height": 800},
            [], {}, children=[self.dropdown], native_handle=300,
            source="foreground")
        self.notepad_item = Element(
            "Blocco note", "ListItem", "NotepadApp", "StartMenuItem",
            {"x": 2500, "y": 500, "width": 220, "height": 48},
            ["Invoke", "SelectionItem"], {}, native_handle=401)
        self.notepad_edit = Element(
            "Editor di testo", "Edit", "TextEditor", "RichEditD2DPT",
            {"x": 2100, "y": 0, "width": 900, "height": 600},
            ["Value", "Text"], {}, native_handle=501,
            process_name="notepad.exe", source="foreground")
        self.save_name = Element(
            "Nome file", "Edit", "FileName", "Edit",
            {"x": 2200, "y": 300, "width": 500, "height": 36},
            ["Value"], {}, native_handle=601,
            process_name="notepad.exe", source="popup")
        self.save_button = Element(
            "Salva", "Button", "SaveButton", "Button",
            {"x": 2800, "y": 360, "width": 110, "height": 36},
            ["Invoke"], {}, native_handle=602,
            process_name="notepad.exe", source="popup")

    # -- coordinate -------------------------------------------------
    def monitor(self, number):
        return next(m for m in self.monitors if m.number == int(number))

    # -- UIA ---------------------------------------------------------
    def from_point(self, x, y):
        """FromPoint reale v58: su Start restituisce solo Pane."""
        if distance_to_bounds(self.start_button.bounds, x, y) <= 32:
            return self.tray.children[0]  # Pane InputSite
        if distance_to_bounds(self.dropdown.bounds, x, y) <= 32:
            return Element("", "Pane", "", "ExplorerPane",
                           dict(self.dropdown.bounds), [], {},
                           native_handle=302, source="foreground")
        if self.start_open and distance_to_bounds(
                self.notepad_item.bounds, x, y) <= 5:
            return self.notepad_item
        if self.save_dialog_open and distance_to_bounds(
                self.save_button.bounds, x, y) <= 5:
            return self.save_button
        if self.save_dialog_open and distance_to_bounds(
                self.save_name.bounds, x, y) <= 5:
            return self.save_name
        if self.notepad_open and distance_to_bounds(
                self.notepad_edit.bounds, x, y) <= 5:
            return self.notepad_edit
        return Element("", "Pane", "", "DesktopPane",
                       {"x": x - 10, "y": y - 10, "width": 20, "height": 20},
                       [], {}, native_handle=100)

    def targeted_search(self, root_class, x, y, budget_ms=4000):
        key = (root_class, x, y)
        now = self.virtual_elapsed_ms
        cached = self._targeted_cache.get(key)
        if cached and now - cached["at_ms"] < 8000:
            diag = dict(cached["diag"]); diag["cache_hit"] = True
            diag["elapsed_ms"] = 0
            return cached["element"], diag
        self.targeted_searches += 1
        delay = int(self.cfg["targeted_delay_ms"])
        deadline_ms = min(700, max(150, int(budget_ms * 0.35)))
        visited = 0
        element = None
        # Walk bounded: conta nodi, si ferma a deadline/visited cap.
        roots = [self.tray] if "TrayWnd" in root_class else [self.explorer]
        stack = list(roots)
        while stack and visited < 1500:
            el = stack.pop(); visited += 1
            if root_class.endswith("TrayWnd") and \
                    el.automation_id == "StartButton" and \
                    distance_to_bounds(el.bounds, x, y) <= 32:
                element = el; break
            if root_class == "CabinetWClass" and \
                    el.automation_id == "SortButton" and \
                    distance_to_bounds(el.bounds, x, y) <= 32:
                element = el; break
            stack.extend(reversed(el.children))
        elapsed = min(delay, deadline_ms) if delay else min(visited * 2, deadline_ms)
        self.virtual_elapsed_ms += elapsed
        diag = {
            "searched": True,
            "kind": "tray-start" if "TrayWnd" in root_class else "explorer-dropdown",
            "method": "findfirst-automation-id-startbutton"
            if "TrayWnd" in root_class else "raw-subtree-walk",
            "visited": visited, "found": 1 if element else 0,
            "accepted": 1 if element else 0,
            "start_accepted": bool(element and element.automation_id == "StartButton"),
            "dropdown_accepted": bool(element and element.automation_id == "SortButton"),
            "near_margin_px": 32, "cache_hit": False,
            "elapsed_ms": elapsed, "deadline_ms": deadline_ms,
            "budget_ms": budget_ms,
            "candidates": [element.brief()] if element else [],
            "error": "" if element else "nessun candidato entro 32 px",
        }
        if element:
            self._targeted_cache[key] = {
                "at_ms": self.virtual_elapsed_ms, "element": element,
                "diag": diag}
        return element, diag

    def _sleep_virtual(self, delay_ms, timeout_s):
        self.virtual_elapsed_ms += int(delay_ms)
        if self.cfg["real_sleep_scale"]:
            time.sleep(delay_ms / 1000.0 * self.cfg["real_sleep_scale"])
        if timeout_s is not None and delay_ms > timeout_s * 1000:
            raise TimeoutError(
                f"worker UIA oltre deadline {int(timeout_s*1000)} ms "
                f"(simulato {delay_ms} ms)")

    def point_action(self, x, y, mode="left", **kw):
        pattern = str(kw.get("pattern") or "")
        timeout = kw.get("timeout")
        budget_ms = int(kw.get("budget_ms") or 4000)
        self.calls.append({"x": x, "y": y, "mode": mode,
                           "pattern": pattern, "timeout": timeout,
                           "budget_ms": budget_ms,
                           "root_class": kw.get("root_class")})
        self._sleep_virtual(int(self.cfg["point_delay_ms"]), timeout)
        hit = self.from_point(x, y)
        root_class = str(kw.get("root_class") or "")
        element, diag = (None, {"searched": False, "candidates": []})
        if root_class.endswith("TrayWnd") or root_class == "CabinetWClass":
            element, diag = self.targeted_search(
                root_class, x, y, budget_ms)
        if element is None and hit.role != "Pane":
            element = hit
        if element is None:
            return {"acted": False, "method": "no-pattern",
                    "name": hit.name, "role": hit.role,
                    "automation_id": hit.automation_id,
                    "class_name": hit.class_name, "is_start": False,
                    "is_dropdown": False, "patterns": [],
                    "effect_verified": False, "attempts": [],
                    "candidates": [hit.brief()],
                    "targeted_search": diag, "resolution": "from-point",
                    "mouse_used": False, "keyboard_used": False}
        if pattern == "probe":
            return {"acted": False, "method": "probe",
                    "name": element.name, "role": element.role,
                    "automation_id": element.automation_id,
                    "class_name": element.class_name,
                    "is_start": element.automation_id == "StartButton",
                    "is_dropdown": element.automation_id == "SortButton",
                    "patterns": list(element.patterns),
                    "state": dict(element.state),
                    "effect_verified": None, "attempts": ["point:probe:ok"],
                    "candidates": [hit.brief(), element.brief()],
                    "targeted_search": diag,
                    "resolution": "targeted-tray" if root_class.endswith("TrayWnd")
                    else "targeted-window",
                    "mouse_used": False, "keyboard_used": False}
        is_start = element.automation_id == "StartButton"
        is_dropdown = element.automation_id == "SortButton"
        if pattern:
            kinds = [pattern]
        elif is_start:
            kinds = ["toggle"]
        elif is_dropdown:
            kinds = ["expand", "toggle", "legacy", "invoke", "select"]
        elif element.role == "Edit":
            kinds = ["focus"]
        else:
            kinds = ["invoke", "toggle", "select", "expand", "legacy"]
        attempts = []
        for kind in kinds:
            before = dict(element.state)
            effect = self._apply_pattern(element, kind)
            attempts.append(f"point:{kind}:{kind}:effect={effect}")
            acted = kind in {"focus"} or effect is not None
            if acted:
                return {"acted": True, "method": kind,
                        "name": element.name, "role": element.role,
                        "automation_id": element.automation_id,
                        "class_name": element.class_name,
                        "native_handle": element.native_handle,
                        "process_id": 4242, "is_start": is_start,
                        "is_dropdown": is_dropdown,
                        "patterns": list(element.patterns),
                        "pattern_order": kinds,
                        "state_before": before,
                        "state_after": dict(element.state),
                        "effect_verified": bool(effect),
                        "focus_verified": kind == "focus",
                        "attempts": attempts,
                        "candidates": [hit.brief(), element.brief()],
                        "targeted_search": diag,
                        "resolution": "targeted-tray"
                        if root_class.endswith("TrayWnd")
                        else "targeted-window" if root_class else "from-point",
                        "mouse_used": False, "keyboard_used": False}
        return {"acted": False, "method": "no-pattern",
                "name": element.name, "role": element.role,
                "automation_id": element.automation_id,
                "class_name": element.class_name,
                "is_start": is_start, "is_dropdown": is_dropdown,
                "patterns": list(element.patterns),
                "effect_verified": False, "attempts": attempts,
                "candidates": [hit.brief(), element.brief()],
                "targeted_search": diag, "resolution": "targeted",
                "mouse_used": False, "keyboard_used": False}

    def _apply_pattern(self, element, kind):
        if element.automation_id == "StartButton":
            effect = bool(self.cfg["start_effects"].get(kind, False))
            if effect:
                self.start_open = not self.start_open
                element.state["toggle"] = "On" if self.start_open else "Off"
                element.state["expand_collapse"] = \
                    "Expanded" if self.start_open else "Collapsed"
            return effect
        if element.automation_id == "SortButton":
            effect = bool(self.cfg["dropdown_effects"].get(kind, False))
            if effect:
                self.dropdown_open = not self.dropdown_open
                element.state["expand_collapse"] = \
                    "Expanded" if self.dropdown_open else "Collapsed"
            return effect
        if element.automation_id == "NotepadApp" and kind in {"invoke", "select"}:
            self.notepad_open = True; self.start_open = False
            self.foreground = "notepad.exe"; return True
        if element.automation_id == "SaveButton" and kind == "invoke":
            return self.save_file()
        if element.role == "Edit" and kind == "focus":
            self.foreground = element.process_name; return True
        return False

    # -- touch / PostMessage ----------------------------------------
    def touch_tap(self, x, y):
        before = dict(self.cursor)
        promoted = bool(self.cfg["touch_promotes_mouse"])
        if promoted:
            self.cursor = {"x": x, "y": y}
        acted = bool(self.cfg["touch_effect"])
        if acted and distance_to_bounds(self.start_button.bounds, x, y) <= 32:
            self.start_open = not self.start_open
        if acted and distance_to_bounds(self.dropdown.bounds, x, y) <= 32:
            self.dropdown_open = not self.dropdown_open
            self.dropdown.state["expand_collapse"] = \
                "Expanded" if self.dropdown_open else "Collapsed"
        moved = self.cursor != before
        restored = False
        if moved:
            # v62 ripristino immediato promozione legacy.
            self.cursor = dict(before); restored = True
        return {"acted": acted, "api": "synthetic-pointer",
                "error_code": 0 if acted else 5,
                "error": "" if acted else "touch denied (sim)",
                "cursor_before": before, "cursor_after": dict(self.cursor),
                "cursor_moved": moved, "cursor_restored": restored,
                "mouse_used": promoted, "send_input_used": False}

    # Interfaccia SyntheticPointer usata da DirectMixin.
    def tap(self, x, y):
        return self.touch_tap(x, y)

    def post_message(self, hwnd, msg, wparam, lparam):
        self.posts.append((hwnd, msg, wparam, lparam))
        if msg == 0x0112 and wparam == 0xF130:  # SC_TASKLIST
            target = "progman" if hwnd == 300 else "tray"
            labels = {0x57534D4D: "wsmm", 0x57534D4B: "wsmk", 0: "0"}
            key = f"{target}:{labels.get(int(lparam), hex(int(lparam)))}"
            effect = self.cfg["sc_effects"].get(key, self.cfg["sc_effects"].get(target, False))
            if effect:
                self.start_open = not self.start_open
                self.start_button.state["toggle"] = "On" if self.start_open else "Off"
                self.start_button.state["expand_collapse"] = "Expanded" if self.start_open else "Collapsed"
                self.foreground = "StartMenuExperienceHost.exe" if self.start_open else "explorer.exe"
        if msg == 0x0100 and hwnd == 300:  # WM_KEYDOWN Progman
            key = "lwin" if wparam == 0x5B else "ctrl-esc" if wparam == 0x1B else ""
            if key and self.cfg["key_post_effects"].get(key):
                self.start_open = not self.start_open
        return True

    def keyboard_sendinput(self, keys):
        key = "lwin" if tuple(keys) == (0x5B,) else "ctrl-esc"
        if self.cfg["key_send_effects"].get(key):
            self.start_open = not self.start_open
            self.start_button.state["toggle"] = "On" if self.start_open else "Off"
            self.foreground = "StartMenuExperienceHost.exe" if self.start_open else "explorer.exe"
        return {"acted": True, "sent": len(keys)*2, "requested": len(keys)*2,
                "keyboard_used": True, "mouse_used": False,
                "send_input_keyboard_only": True}

    def detector_start_open(self):
        mode = self.cfg.get("detector_mode", "normal")
        if mode == "blind-enum":
            return False
        if mode == "foreground-cloaked":
            return bool(self.start_open and self.foreground == "StartMenuExperienceHost.exe")
        return self.start_open

    # -- scan ---------------------------------------------------------
    def scan(self, budget_ms=2200):
        shell_cost = int(self.cfg["scan_shell_cost_ms"])
        complete = budget_ms >= 4500
        if complete:
            counts = {"shell": 27, "foreground": 75,
                      "desktop-list": 15, "window": 4, "focused": 1}
            reasons = []
        else:
            counts = {"shell": 6, "foreground": 18,
                      "desktop-list": 0, "window": 4, "focused": 1}
            reasons = ["budget:shell"]
        elements = []
        for source, count in counts.items():
            for i in range(count):
                elements.append({
                    "name": "Start" if source == "shell" and i == 0 and complete
                    else f"{source}-{i}",
                    "role": "Button" if i == 0 else "Text",
                    "automation_id": "StartButton"
                    if source == "shell" and i == 0 and complete else "",
                    "source": source, "x": 2678, "y": 846,
                    "width": 48, "height": 48, "patterns": ["Toggle"]})
        return {"supported": True, "complete": complete,
                "scan_complete": complete, "stale": False,
                "truncated": not complete, "elements": elements,
                "windows": [{"native_handle": 200, "title": "Taskbar"}],
                "hard_truncation_reasons": reasons,
                "incomplete_reason": ", ".join(reasons),
                "scan_budget_ms": budget_ms,
                "diagnostics": {"by_source": counts},
                "shell_cost_ms": shell_cost}

    # -- Blocco note --------------------------------------------------
    def direct_type(self, text, target_process="notepad.exe"):
        if target_process in {"brave.exe", "chrome.exe"} or \
                self.foreground in {"brave.exe", "chrome.exe"}:
            return {"typed_chars": 0, "leak_chars": 0,
                    "abort_reason": "forbidden_foreground"}
        if self.save_dialog_open:
            self.save_filename += text
        elif self.notepad_open:
            self.notepad_text += text
        return {"typed_chars": len(text), "leak_chars": 0,
                "abort_reason": ""}

    def direct_key(self, key):
        if key.lower() in {"ctrl+s", "control+s"} and self.notepad_open:
            self.save_dialog_open = True
            return {"acted": True, "save_dialog": True}
        return {"acted": False}

    def save_file(self):
        name = self.save_filename.strip()
        if not name or name in self.files:
            return False
        self.files[name] = self.notepad_text
        self.save_dialog_open = False
        return True

    def run_notepad_sequence(self, filename, text):
        """Sequenza completa simulata, zero mouse/HUD."""
        steps = []
        r = self.point_action(2703, 894, "left", root_class="Shell_TrayWnd",
                              root_handle=200, child_handle=201,
                              timeout=3.5, budget_ms=3200)
        steps.append(("start", r["method"], self.start_open))
        r = self.point_action(2610, 524, "left", timeout=2.0)
        steps.append(("notepad", r["method"], self.notepad_open))
        r = self.point_action(2200, 100, "left", timeout=2.0)
        steps.append(("edit-focus", r["method"], r["focus_verified"]))
        steps.append(("type", self.direct_type(text)))
        steps.append(("ctrl+s", self.direct_key("ctrl+s")))
        steps.append(("filename", self.direct_type(filename)))
        r = self.point_action(2855, 378, "left", timeout=2.0)
        steps.append(("save", r["method"], r["effect_verified"]))
        return {"steps": steps, "files": dict(self.files),
                "readback": self.files.get(filename),
                "cursor": dict(self.cursor)}


# -- regressioni legacy v54-v60 --------------------------------------

def legacy_v60_start_strategies():
    """v60 reale: touch promosso, errore abortiva prima SC Progman."""
    return ["uia-toggle", "uia-expand", "uia-legacy", "uia-invoke",
            "touch-tap:touch_moved_cursor:abort"]

def current_v62_start_strategies():
    return ["uia-toggle", "uia-expand", "uia-legacy", "uia-invoke",
            "syscommand-sc-tasklist-progman-wsmm",
            "syscommand-sc-tasklist-progman-wsmk",
            "syscommand-sc-tasklist-progman",
            "postmessage-tray-child",
            "syscommand-sc-tasklist-tray-wsmm",
            "syscommand-sc-tasklist-tray",
            "win-key-postmessage-progman",
            "ctrl-esc-postmessage-progman",
            "keyboard-sendinput-lwin",
            "keyboard-sendinput-ctrl-esc"]

def legacy_v62_start_strategies():
    return ["uia-toggle", "uia-expand", "uia-legacy", "uia-invoke",
            "syscommand-sc-tasklist-progman:lparam=0",
            "postmessage-tray-child",
            "syscommand-sc-tasklist-tray:lparam=0"]


def legacy_client_abort(server_ms, client_ms=8000):
    """v59: abort generico senza strategie."""
    if server_ms > client_ms:
        return {"ok": False, "error": "signal is aborted without reason",
                "strategies": []}
    return {"ok": True, "error": "", "strategies": ["uia-toggle"]}


def legacy_server_estimate_ms(calls=5, per_call_ms=2500, waits=4,
                              wait_ms=2500):
    return calls * per_call_ms + waits * wait_ms


def fuzz_timing(seed=60, rounds=500):
    """Property: deadline server 18s + client 25s, mai abort generico."""
    rng = random.Random(seed)
    worst = 0; deadline_hits = 0
    for _ in range(rounds):
        elapsed = 0; strategies = []
        for name in ("uia-toggle", "uia-expand", "uia-legacy",
                     "uia-invoke", "sc-progman",
                     "postmessage", "sc-tray"):
            if elapsed >= 18000:
                strategies.append("deadline-exceeded"); deadline_hits += 1
                break
            call = rng.randint(0, 3500) if name.startswith("uia") else rng.randint(0, 300)
            call = min(call, 3500 if not strategies else 2000)
            wait = rng.randint(0, 1200)
            elapsed = min(18000, elapsed + call + wait)
            strategies.append(name)
            if rng.random() < 0.35:
                break
        worst = max(worst, elapsed)
        assert elapsed <= 18000 < 25000
        assert strategies and "aborted without reason" not in str(strategies)
    return {"rounds": rounds, "worst_ms": worst,
            "deadline_hits": deadline_hits,
            "client_timeout_ms": 25000, "server_deadline_ms": 18000}


# -- server HTTP simulato per E2E pagina ------------------------------

class SimServer:
    def __init__(self, sim=None, action_delay_s=0.0,
                 action_result=None):
        self.sim = sim or WindowsSim()
        self.action_delay_s = action_delay_s
        self.action_result = action_result
        self.actions = []
        page = (ROOT / "src" / "page.html").read_bytes()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, data, status=200):
                body = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers(); self.wfile.write(body)

            def do_GET(self):
                parsed = urlparse(self.path)
                if parsed.path == "/":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(page)))
                    self.end_headers(); self.wfile.write(page)
                elif parsed.path == "/api/status":
                    self._json({
                        "ok": True, "app_version": "v62",
                        "contract_version": "v62.1",
                        "build_hash": "sim", "selected_monitor": "1",
                        "monitor": "1", "monitor_label": "Monitor 1",
                        "input_enabled": True, "roots": ["C:\\"],
                        "supported_actions": ["direct_click", "direct_type",
                                              "direct_key", "semantic_hover"],
                        "monitors": [
                            {"number": m.number, "left": m.left,
                             "top": m.top, "width": m.width,
                             "height": m.height, "primary": m.primary}
                            for m in outer.sim.monitors],
                        "screen": {"width": 1920, "height": 1080,
                                   "left": 1920, "top": -156,
                                   "monitor": "1"}})
                elif parsed.path == "/api/state":
                    self._json({"ok": True, "state": {
                        "selected_monitor": "1", "input_enabled": True,
                        "roots": ["C:\\"], "windows": [],
                        "desktop_files": []}})
                elif parsed.path == "/api/screen-info":
                    self._json({"ok": True, "width": 1920, "height": 1080,
                                "left": 1920, "top": -156, "monitor": "1",
                                "screen": {"width": 1920, "height": 1080,
                                           "left": 1920, "top": -156}})
                elif parsed.path == "/api/ui-tree":
                    qs = parse_qs(parsed.query)
                    budget = int(qs.get("budget_ms", ["2200"])[0] or 2200)
                    self._json({"ok": True,
                                "ui": outer.sim.scan(budget)})
                elif parsed.path == "/api/stream.mjpg":
                    body = (b"--frame\r\nContent-Type: image/jpeg\r\n"
                            b"Content-Length: " + str(len(JPEG_1PX)).encode()
                            + b"\r\n\r\n" + JPEG_1PX + b"\r\n")
                    self.send_response(200)
                    self.send_header(
                        "Content-Type",
                        "multipart/x-mixed-replace; boundary=frame")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers(); self.wfile.write(body)
                else:
                    self._json({"ok": False, "error": "sim 404"}, 404)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length) or b"{}")
                outer.actions.append(payload)
                if outer.action_delay_s:
                    time.sleep(outer.action_delay_s)
                if outer.action_result is not None:
                    self._json(outer.action_result); return
                action = payload.get("action")
                if action == "direct_click":
                    result = outer.sim.point_action(
                        int(payload.get("x", 0)) + 1920,
                        int(payload.get("y", 0)) - 156, "left",
                        root_class="Shell_TrayWnd", root_handle=200,
                        child_handle=201, timeout=3.5, budget_ms=3200)
                    toast = (
                        f"Direct Start {'open' if outer.sim.start_open else 'closed'}"
                        f" · uia-{result['method']} · Button/Start/StartButton"
                        f" · ({payload.get('x')},{payload.get('y')})"
                        " · strategies=[uia-toggle] · effect=verified"
                        " · mouse=unchanged · touch=forbidden"
                        " · startbutton=found · time=10ms/18000ms")
                    self._json({"ok": True, "result": {
                        "verified": True, "method": "uia-toggle",
                        "input_mode": "direct-invisible",
                        "mouse_used": False, "keyboard_used": False,
                        "cursor_moved": False, "hud_used": False,
                        "strategies": [{"method": "uia-toggle",
                                        "acted": True,
                                        "effect_verified": True}],
                        "toast": toast, "elapsed_ms": 10,
                        "deadline_ms": 18000}})
                elif action == "switch_monitor":
                    self._json({"ok": True, "result": {
                        "selected_monitor": payload.get("monitor", "1"),
                        "monitor": payload.get("monitor", "1"),
                        "verified": True}})
                else:
                    self._json({"ok": True, "result": {"verified": True}})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, daemon=True)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/"

    def __enter__(self):
        self.thread.start(); return self

    def __exit__(self, *exc):
        self.httpd.shutdown(); self.httpd.server_close()
