"""v77-A: vista mosaico (tutti gli schermi) + read-before-act.

Due pezzi, entrambi onesti sui limiti:

1. Mosaico: la vista di default e' ``all`` (alias ``mosaic`` /
   ``mosaico``) = bounding box del virtual screen con origine globale
   (puo' essere negativa). Ogni punto vista mappa a coordinate
   assolute virtual-screen e al monitor che lo contiene davvero;
   un punto nella zona morta del mosaico (buchi tra monitor di
   altezze diverse) viene rifiutato prima di qualsiasi input, mai
   cliccato alla cieca sul nero.

2. Read-before-act: prima di un'azione/comando che lo richiede
   (``read_before_act`` / ``expected_text`` / ``expected_window`` /
   ``require_stable_frame``) il server LEGGE: snapshot semantico UIA
   (elementi/finestre con bounds e monitor proprietario), due frame
   consecutivi con hash identico (frame stabile) e OCR solo se un
   motore reale e' disponibile (tesseract su PATH, frame via stdin:
   mai su disco). Se non riesce a leggere, se il testo/finestra
   attesi non ci sono o se il frame non si stabilizza: STOP,
   nessuna azione eseguita, errore strutturato con lo snapshot.
   OCR assente viene dichiarato, mai simulato: in quel caso il
   testo atteso deve trovarsi in UIA/finestre, altrimenti stop.
"""
from __future__ import annotations

import base64
import hashlib
import io
import math
import re
import shutil
import subprocess
import time
import unicodedata
from typing import Any

from muse_agent_common import AgentError, Region

MOSAIC_ALIASES = {"all", "tutti", "both", "mosaic", "mosaico",
                  "virtual", "virtual-desktop", "desktop"}
DEFAULT_MONITOR = "all"

#: Azioni GUI/input per cui il guard read-before-act ha senso.
#: File/script/comandi puri non leggono lo schermo: un expected_*
#: su quelle e' un errore di contratto, non un guard silenzioso.
READ_BEFORE_ACT_ACTIONS = {
    "direct_click", "direct_drag", "direct_scroll", "direct_type",
    "direct_key", "click", "double_click", "mouse_move", "mouse_down",
    "mouse_up", "scroll", "type", "key", "key_down", "context_menu",
    "semantic_click", "semantic_invoke", "semantic_hover",
    "semantic_expand", "semantic_set_value", "semantic_focus",
    "semantic_select_field", "semantic_context_menu", "alt_tab",
    "background_window", "window_action", "move_window_to_monitor",
    "move_foreground_to_monitor", "raise_taskbar", "dismiss_shell",
    "launch_app", "open_app_path", "open_desktop_file", "command",
    "macro", "sequence", "zoom", "lens", "zoom_click",
}

GUARD_FIELDS = ("read_before_act", "expected_text", "expected_window",
                "require_stable_frame")


def _norm_text(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", text).strip().casefold()


def guard_requested(payload: dict[str, Any]) -> bool:
    if not isinstance(payload, dict):
        return False
    if payload.get("read_before_act") is True:
        return True
    if payload.get("require_stable_frame") is True:
        return True
    if payload.get("expected_text") not in (None, "", []):
        return True
    if payload.get("expected_window") not in (None, "", {}):
        return True
    args = payload.get("args")
    return isinstance(args, dict) and guard_requested(args)


class SnapshotMixin:
    """Mosaico + snapshot semantico + guard read-before-act."""

    # -- mosaico / mapping coordinate --------------------------------
    def mosaic_state(self, monitors: list[dict[str, Any]] | None = None,
                     selected: str | None = None) -> dict[str, Any]:
        """Descrittore vista mosaico per status/DOM/risultati.

        Labels e bounds di ogni monitor in coordinate globali
        virtual-screen: chi legge il DOM sa dove sta ogni schermo
        senza indovinare dall'immagine.
        """
        if monitors is None:
            try:
                monitors = self.available_monitors()
            except Exception:
                monitors = []
        chosen = self.normalize_monitor(
            selected if selected is not None
            else getattr(getattr(self, "config", None), "monitor", None))
        entries = []
        for item in monitors or []:
            if not isinstance(item, dict):
                continue
            left = int(item.get("left") or 0)
            top = int(item.get("top") or 0)
            width = int(item.get("width") or 0)
            height = int(item.get("height") or 0)
            number = item.get("number")
            entries.append({
                "number": number,
                "value": str(number) if number else None,
                "label": item.get("label") or (
                    f"Monitor {number}" if number else "Monitor"),
                "device_name": item.get("device_name"),
                "primary": bool(item.get("primary")),
                "bounds": {"left": left, "top": top,
                           "width": width, "height": height,
                           "right": left + width,
                           "bottom": top + height},
                "left": left, "top": top,
                "width": width, "height": height,
            })
        virtual = None
        if entries:
            left = min(e["left"] for e in entries)
            top = min(e["top"] for e in entries)
            right = max(e["left"] + e["width"] for e in entries)
            bottom = max(e["top"] + e["height"] for e in entries)
            virtual = {"left": left, "top": top,
                       "width": right - left, "height": bottom - top,
                       "right": right, "bottom": bottom}
        return {
            "view": chosen,
            "mosaic": chosen == "all",
            "is_mosaic": chosen == "all",
            "default_view": DEFAULT_MONITOR,
            "default_is_mosaic": True,
            "alias": "mosaic=all",
            "aliases": sorted(MOSAIC_ALIASES),
            "label": self.monitor_label(chosen),
            "monitors": entries,
            "monitor_count": len(entries),
            "virtual_bounds": virtual,
            "coordinate_space": "virtual_screen_pixels",
            "origin": ([virtual["left"], virtual["top"]]
                       if virtual and chosen == "all" else None),
            "mapping": ("absolute = view_origin + view_xy; "
                        "monitor = schermo che contiene absolute"),
        }

    @staticmethod
    def _lens_view_name(monitor: Any) -> str:
        value = str(monitor or "all")
        return "mosaic" if value == "all" else f"monitor:{value}"

    def _snapshot_view_state(self) -> dict[str, Any]:
        """Exact shared view before a lens borrows another screen."""
        return {
            "monitor": str(self.config.monitor),
            "capture_region": self._capture_region,
            "capture_region_monitor": getattr(
                self, "_capture_region_monitor", None),
            "capture_region_client_id": getattr(
                self, "_capture_region_client_id", None),
            "transient_lens": bool(getattr(
                self, "_transient_lens", False)),
            "capture_region_payload": self._capture_region_payload(),
        }

    def _lens_return_payload(
            self, state: dict[str, Any] | None = None) -> dict[str, Any]:
        state = state or getattr(self, "_lens_return_state", None)             or self._snapshot_view_state()
        monitor = str(state.get("monitor") or "all")
        region = state.get("capture_region_payload")
        return {
            "monitor": monitor,
            "selected_monitor": monitor,
            "return_monitor": monitor,
            "previous_monitor": monitor,
            "view": self._lens_view_name(monitor),
            "return_view": self._lens_view_name(monitor),
            "previous_view": self._lens_view_name(monitor),
            "capture_region": region,
            "crop_enabled": region is not None,
            "transient_lens": bool(state.get("transient_lens")),
        }

    def _remember_lens_return_state(self) -> dict[str, Any]:
        """Remember once: nested lens use keeps the original view."""
        existing = getattr(self, "_lens_return_state", None)
        if existing is not None and getattr(
                self, "_transient_lens", False):
            return existing
        state = self._snapshot_view_state()
        self._lens_return_state = state
        return state

    def return_to_previous_view(
            self, reason: str = "lens") -> dict[str, Any]:
        """Dezoom to the exact view that existed before the lens.

        A chosen single monitor stays that monitor; the mosaic stays
        the mosaic.  A pre-existing server crop (and its bound
        monitor/client) is restored too, rather than being erased.
        With no remembered lens state this is an exact no-op instead
        of forcing the mosaic.
        """
        state = getattr(self, "_lens_return_state", None)             or self._snapshot_view_state()
        restored = self._lens_return_payload(state)
        lens_monitor = str(self.config.monitor)
        lens_region = self._capture_region_payload()
        self.config.monitor = restored["monitor"]
        self._capture_region = state.get("capture_region")
        self._capture_region_monitor = state.get(
            "capture_region_monitor")
        self._capture_region_client_id = state.get(
            "capture_region_client_id")
        self._transient_lens = bool(state.get("transient_lens"))
        self._lens_return_state = None
        try:
            self._invalidate_ui_cache()
        except Exception:
            pass
        capture_region = self._capture_region_payload()
        restored = {**restored, "capture_region": capture_region,
                    "crop_enabled": capture_region is not None}
        return {
            "returned_to_previous_view": True,
            "lens_returned_to_previous_view": True,
            "returned_to_mosaic": restored["monitor"] == "all",
            "lens_returned_to_mosaic": restored["monitor"] == "all",
            "return_view": restored["return_view"],
            "restored_view": restored["return_view"],
            "previous_view": restored["previous_view"],
            "selected_monitor": restored["monitor"],
            "monitor": restored["monitor"],
            "return_monitor": restored["monitor"],
            "previous_monitor": restored["monitor"],
            "restored_state": restored,
            "previous_state": restored,
            "lens_monitor": lens_monitor,
            "lens_capture_region": lens_region,
            "capture_region": capture_region,
            "crop_enabled": capture_region is not None,
            "transient_lens": self._transient_lens,
            "reason": reason,
            "mosaic": self.mosaic_state(),
        }

    def return_to_mosaic(self, reason: str = "lens") -> dict[str, Any]:
        """Compatibility alias; v81 restores the previous view."""
        return self.return_to_previous_view(reason)

    def _transient_lens_click(self, action: str) -> bool:
        return bool(getattr(self, "_transient_lens", False)) and action in {
            "direct_click", "click", "double_click", "context_menu",
            "semantic_click"}

    def _finish_transient_lens_click(self, result):
        if not isinstance(result, dict):
            return result
        returned = self.return_to_previous_view("lens_click")
        inner = result.get("result")
        target = inner if isinstance(inner, dict) else result
        target.update({
            "transient_lens": True,
            "lens_returned_to_previous_view": True,
            "returned_to_previous_view": True,
            "lens_returned_to_mosaic": returned["returned_to_mosaic"],
            "returned_to_mosaic": returned["returned_to_mosaic"],
            "return_view": returned["return_view"],
            "restored_view": returned["restored_view"],
            "previous_view": returned["previous_view"],
            "previous_monitor": returned["previous_monitor"],
            "return_monitor": returned["return_monitor"],
            "selected_monitor": returned["selected_monitor"],
            "capture_region": returned["capture_region"],
            "lens_return": returned})
        return result

    def set_capture_region(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Crop server intorno a un punto % del MONITOR INTERO.

        La base è sempre il monitor completo, anche se un crop è già
        attivo (niente crop-di-crop che si restringe a ogni chiamata).
        La risposta dichiara regione, vista e spazio coordinate così
        semantica e clic restano allineati allo stream ritagliato.
        """
        monitor = self._validate_detected_monitor(self.normalize_monitor(
            str(payload.get("monitor", self.config.monitor))))
        client_id = str(payload.get("client_id") or "")[:128] or None
        bounds = self.monitor_bounds(monitor)
        if payload.get("clear"):
            previous = self._capture_region_payload()
            dezoom = bool(payload.get("return_to_previous_view")
                          or payload.get("dezoom")
                          or payload.get("return_to_mosaic")
                          or getattr(self, "_transient_lens", False))
            if dezoom and getattr(self, "_lens_return_state", None) is not None:
                returned = self.return_to_previous_view(
                    str(payload.get("reason") or "lens_dezoom"))
                restored_monitor = returned["selected_monitor"]
                restored_bounds = self.monitor_bounds(restored_monitor)
                restored_region = returned["capture_region"]
                if restored_region:
                    view = {"left": restored_region["x"],
                            "top": restored_region["y"],
                            "width": restored_region["width"],
                            "height": restored_region["height"]}
                else:
                    view = restored_bounds
                return {"region": restored_region,
                        "capture_region": restored_region,
                        "previous_capture_region": previous,
                        "crop_enabled": restored_region is not None,
                        "crop_applied": restored_region is not None,
                        "monitor": restored_monitor,
                        "selected_monitor": restored_monitor,
                        "bound_monitor": (restored_region or {}).get(
                            "bound_monitor"),
                        "client_id": client_id,
                        "monitor_bounds": restored_bounds,
                        "view_bounds": view,
                        "returned_to_previous_view": True,
                        "lens_returned_to_previous_view": True,
                        "returned_to_mosaic": returned["returned_to_mosaic"],
                        "return_view": returned["return_view"],
                        "restored_view": returned["restored_view"],
                        "previous_view": returned["previous_view"],
                        "previous_monitor": returned["previous_monitor"],
                        "return_monitor": returned["return_monitor"],
                        "lens_return": returned,
                        "coordinate_space": {
                            "units": "virtual_screen_pixels",
                            "view_origin": [view["left"], view["top"]],
                            "view_width": view["width"],
                            "view_height": view["height"],
                            "monitor_bounds": restored_bounds,
                            "crop_applied": restored_region is not None,
                            "semantic_to_absolute":
                                "absolute = view_origin + semantic_xy"},
                        "note": "dezoom: exact previous view restored"}
            self._capture_region = None
            self._capture_region_monitor = None
            self._capture_region_client_id = None; self._transient_lens = False; self._lens_return_state = None
            return {"region": None, "capture_region": None,
                    "previous_capture_region": previous,
                    "crop_enabled": False,
                    "crop_applied": False, "monitor": monitor,
                    "selected_monitor": self.config.monitor,
                    "bound_monitor": None, "client_id": client_id,
                    "monitor_bounds": bounds,
                    "view_bounds": bounds,
                    "returned_to_previous_view": False,
                    "returned_to_mosaic": False,
                    "coordinate_space": {
                        "units": "virtual_screen_pixels",
                        "view_origin": [bounds["left"], bounds["top"]],
                        "view_width": bounds["width"],
                        "view_height": bounds["height"],
                        "monitor_bounds": bounds, "crop_applied": False,
                        "semantic_to_absolute":
                            "absolute = view_origin + semantic_xy"},
                    "note": "crop server rimosso: vista monitor intero"}
        # Legato al monitor selezionato: un crop per un altro monitor
        # non si applica allo stream corrente, va rifiutato dichiarato.
        if self._canonical_monitor_id(monitor) != \
                self._canonical_monitor_id(self.config.monitor) \
                and monitor != "all" and self.config.monitor != "all":
            raise AgentError(
                f"Crop per monitor {monitor} rifiutato: monitor "
                f"selezionato {self.config.monitor} (switch prima)",
                409)
        width, height = bounds["width"], bounds["height"]
        left, top = bounds["left"], bounds["top"]
        explicit = payload.get("region")
        if isinstance(explicit, dict):
            try:
                x = int(explicit["x"]); y = int(explicit["y"])
                rw = int(explicit["width"]); rh = int(explicit["height"])
            except (KeyError, TypeError, ValueError):
                raise AgentError("Regione crop esplicita non valida")
            if rw < 16 or rh < 16 or x < left or y < top \
                    or x + rw > left + width or y + rh > top + height:
                raise AgentError(
                    "Regione crop fuori dal monitor legato o troppo "
                    f"piccola: {explicit} per bounds {bounds}")
            x_percent = (x + rw / 2 - left) / width * 100
            y_percent = (y + rh / 2 - top) / height * 100
            fraction = rw / width
            frac = fraction
        else:
            try:
                x_percent = float(payload.get("x_percent", 50))
                y_percent = float(payload.get("y_percent", 50))
                fraction = float(payload.get("fraction", 0.4))
            except (TypeError, ValueError):
                raise AgentError("Coordinate crop non numeriche")
            if not all(math.isfinite(value) for value in
                       (x_percent, y_percent, fraction)):
                raise AgentError("Coordinate crop non finite")
            if not (0.0 <= x_percent <= 100.0
                    and 0.0 <= y_percent <= 100.0):
                raise AgentError(
                    "Percentuali crop fuori intervallo 0-100: "
                    f"{x_percent}, {y_percent}")
            if not (0.0 < fraction <= 1.0):
                raise AgentError(
                    f"Frazione crop fuori intervallo (0,1]: {fraction}")
            frac = max(0.1, fraction)
            cx = x_percent / 100.0
            cy = y_percent / 100.0
            rw = max(16, int(width * frac))
            rh = max(16, int(height * frac))
            x = max(left, min(left + width - rw,
                              left + int(width * cx) - rw // 2))
            y = max(top, min(top + height - rh,
                             top + int(height * cy) - rh // 2))
        if Region is None:
            raise AgentError("Modulo cattura assente", 500)
        transient_requested = bool(
            payload.get("transient_lens")
            or payload.get("return_to_previous_view")
            or payload.get("return_to_mosaic"))
        if transient_requested:
            self._remember_lens_return_state()
        else:
            # An explicit new crop is the new chosen view.
            self._lens_return_state = None
        previous_client = self._capture_region_client_id
        self._capture_region = Region(x, y, rw, rh)
        self._capture_region_monitor = monitor
        self._capture_region_client_id = client_id
        self._transient_lens = transient_requested
        region = self._capture_region_payload()
        view = {"left": x, "top": y, "width": rw, "height": rh}
        return {
            "region": region, "capture_region": region,
            "crop_enabled": True, "crop_applied": True,
            "monitor": monitor, "bound_monitor": monitor,
            "client_id": client_id,
            "previous_client_id": previous_client,
            "selected_monitor": self.config.monitor,
            "monitor_bounds": bounds,
            "view_bounds": view,
            "center_requested_percent": [x_percent, y_percent],
            "center_applied_percent": [
                round((x + rw / 2 - left) / width * 100, 2),
                round((y + rh / 2 - top) / height * 100, 2)],
            "fraction_requested": fraction, "fraction_applied": frac,
            "coordinate_space": {
                "units": "virtual_screen_pixels",
                "view_origin": [x, y], "view_width": rw,
                "view_height": rh, "monitor_bounds": bounds,
                "bound_monitor": monitor, "client_id": client_id,
                "crop_applied": True,
                "semantic_to_absolute":
                    "absolute = view_origin + semantic_xy"},
            "transient_lens": self._transient_lens,
            "return_to_previous_view": self._transient_lens,
            "return_to_mosaic": bool(region and region.get("return_to_mosaic")),
            "return_monitor": (region or {}).get("return_monitor"),
            "return_view": (region or {}).get("return_view"),
            "previous_monitor": (region or {}).get("previous_monitor"),
            "previous_view": (region or {}).get("previous_view"),
            "lens_return_state": (region or {}).get("lens_return_state"),
            "lens_gesture": "Shift+click",
            "note": "momentary lens: click/Esc restores the exact previous view" if self._transient_lens else "crop lato server attivo sullo stream",
        }


    def concrete_monitor(self, value: Any = None) -> str:
        """Monitor fisico per move/snap: mosaico -> primary.

        Spostare una finestra "sul mosaico" non ha senso: con vista
        all il bersaglio concreto e' il monitor primario.
        """
        selected = self.normalize_monitor(
            str(value) if value not in (None, "") else None)
        if selected != "all":
            return selected
        for item in self.mosaic_state()["monitors"]:
            if item["primary"] and item["number"]:
                return str(item["number"])
        return "primary"

    def monitor_at_absolute(
            self, ax: int, ay: int,
            monitors: list[dict[str, Any]] | None = None
    ) -> dict[str, Any] | None:
        """Monitor che contiene il punto assoluto, o None (zona morta)."""
        state = self.mosaic_state(monitors)
        for entry in state["monitors"]:
            b = entry["bounds"]
            if (b["left"] <= ax < b["right"]
                    and b["top"] <= ay < b["bottom"]):
                return entry
        return None

    def point_mapping(self, x: int, y: int,
                      monitor: str | None = None) -> dict[str, Any]:
        """Punto vista -> assoluto globale -> monitor giusto.

        Solleva AgentError se fuori vista o nella zona morta del
        mosaico (dentro il bounding box ma su nessuno schermo).
        """
        selected = self.normalize_monitor(monitor)
        view = self._view_bounds(selected)
        if not (0 <= x < view["width"] and 0 <= y < view["height"]):
            raise AgentError(
                f"Coordinate fuori vista: ({x},{y}) per monitor "
                f"{selected} vista {view['width']}x{view['height']} "
                f"origine ({view['left']},{view['top']})",
                400, details={"kind": "point_outside_view",
                              "executed": False})
        ax, ay = view["left"] + x, view["top"] + y
        owner = self.monitor_at_absolute(ax, ay)
        monitors_known = bool(self.mosaic_state()["monitors"])
        if monitors_known and owner is None:
            raise AgentError(
                f"Punto ({ax},{ay}) nella zona morta del mosaico: "
                "dentro il bounding box virtuale ma su nessuno "
                "schermo; nessun input inviato",
                400, details={"kind": "point_outside_monitors",
                              "executed": False,
                              "absolute_x": ax, "absolute_y": ay,
                              "view": selected})
        return {
            "view": selected,
            "mosaic": selected == "all",
            "view_x": x, "view_y": y,
            "view_bounds": dict(view),
            "absolute_x": ax, "absolute_y": ay,
            "coordinate_space": "virtual_screen_pixels",
            "monitor_number": owner["number"] if owner else None,
            "monitor_label": owner["label"] if owner else None,
            "monitor_bounds": owner["bounds"] if owner else None,
            "inside_monitor": owner is not None,
            "monitors_known": monitors_known,
        }

    # -- OCR onesto ----------------------------------------------------
    def _ocr_capability(self) -> dict[str, Any]:
        cached = getattr(self, "_ocr_capability_cache", None)
        if cached is not None:
            return dict(cached)
        exe = shutil.which("tesseract")
        if exe:
            cap = {"available": True, "engine": "tesseract",
                   "path": exe,
                   "reason": "tesseract su PATH; frame via stdin, "
                             "mai scritto su disco"}
        else:
            cap = {"available": False, "engine": None, "path": None,
                   "reason": ("nessun motore OCR rilevato "
                              "(tesseract assente da PATH; WinRT OCR "
                              "non verificato in questo build): "
                              "testo letto solo da UIA/finestre")}
        self._ocr_capability_cache = cap
        return dict(cap)

    def _ocr_frame_text(self, jpeg: bytes) -> dict[str, Any]:
        cap = self._ocr_capability()
        if not cap["available"] or not jpeg:
            return {**cap, "text": None, "ran": False}
        try:
            done = subprocess.run(
                [cap["path"], "stdin", "stdout", "--psm", "11"],
                input=jpeg, capture_output=True, timeout=10,
                check=False)
            text = done.stdout.decode("utf-8", "replace")
            if done.returncode != 0:
                return {**cap, "available": False, "ran": True,
                        "text": None,
                        "reason": ("tesseract exit "
                                   f"{done.returncode}: "
                                   + done.stderr.decode(
                                       "utf-8", "replace")[:200])}
            return {**cap, "ran": True, "text": text,
                    "chars": len(text)}
        except Exception as exc:
            return {**cap, "available": False, "ran": True,
                    "text": None,
                    "reason": f"OCR fallito: {type(exc).__name__}: {exc}"}

    # -- snapshot semantico -------------------------------------------
    @staticmethod
    def _frame_similarity(jpeg1: bytes, jpeg2: bytes) -> dict[str, Any]:
        """Perceptual stability: cursor/clock/small animation tolerated.

        Exact JPEG hashes change for a blinking caret, taskbar clock,
        cursor compositing or a small animated badge.  Downsampled
        grayscale comparison declares the changed fraction; only a
        near-identical frame counts as tolerant-stable.
        """
        try:
            from PIL import Image
            frames=[]
            for jpeg in (jpeg1,jpeg2):
                image=Image.open(io.BytesIO(jpeg)).convert("L")
                image=image.resize((96,54))
                frames.append(list(image.getdata()))
            diffs=[abs(a-b) for a,b in zip(*frames)]
            changed=sum(1 for d in diffs if d>12)/max(1,len(diffs))
            mean=sum(diffs)/max(1,len(diffs))
            return {"available":True,"mean_abs_diff":round(mean,4),
                    "changed_fraction":round(changed,6),
                    "tolerant_stable":bool(changed<=0.02 and mean<=2.0)}
        except Exception as exc:
            return {"available":False,"mean_abs_diff":None,
                    "changed_fraction":None,"tolerant_stable":False,
                    "error":f"{type(exc).__name__}: {exc}"}

    def _stable_frame_pair(self, monitor: str,
                           timeout_ms: int) -> dict[str, Any]:
        """Frame stability: exact hash or near-identical pixels.

        Cursor/clock/caret/small animations do not make the screen
        unreadable.  Metrics are declared; large changes stay unstable.
        """
        deadline = time.monotonic() + max(0, timeout_ms) / 1000.0
        attempts = 0
        hashes: list[str] = []
        last_info: dict[str, Any] = {}
        last_jpeg = b""
        error = ""
        similarity: dict[str, Any] = {}
        while True:
            attempts += 1
            try:
                jpeg1, info1 = self.capture_frame(
                    monitor, force_fresh=True)
                jpeg2, info2 = self.capture_frame(
                    monitor, force_fresh=True)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                break
            last_jpeg, last_info = jpeg2, dict(info2 or {})
            hashes = [hashlib.sha256(jpeg1).hexdigest(),
                      hashlib.sha256(jpeg2).hexdigest()]
            similarity=self._frame_similarity(jpeg1,jpeg2) if jpeg1 and jpeg2 else {}
            exact=bool(hashes[0]==hashes[1] and jpeg1)
            tolerant=bool(similarity.get("tolerant_stable"))
            if exact or tolerant:
                return {"stable": True, "exact_stable":exact,
                        "tolerant_stable":tolerant,
                        "stability_kind":"exact" if exact else "tolerant_animation_cursor_clock",
                        "similarity":similarity,
                        "attempts": attempts,
                        "frame_hashes": hashes,
                        "frame_hash": hashes[0] if exact else None,
                        "frame_bytes": len(jpeg2),
                        "info": last_info, "_jpeg": last_jpeg,
                        "error": ""}
            if time.monotonic() >= deadline:
                break
            time.sleep(0.12)
        return {"stable": False, "exact_stable":False,
                "tolerant_stable":False,"stability_kind":"unstable",
                "similarity":similarity,
                "attempts": attempts,
                "frame_hashes": hashes, "frame_hash": None,
                "frame_bytes": len(last_jpeg), "info": last_info,
                "_jpeg": last_jpeg, "error": error}

    def read_snapshot(self, payload: dict[str, Any] | None = None
                      ) -> dict[str, Any]:
        """Snapshot semantico UIA + frame stabile + OCR se disponibile.

        Non solleva per schermo illeggibile: dichiara
        ``readable=false`` con motivo. Chi agisce (guard) si ferma.
        """
        payload = dict(payload or {})
        args = payload.get("args") if isinstance(
            payload.get("args"), dict) else {}
        merged = {**args, **{k: v for k, v in payload.items()
                             if k != "args"}}
        monitor = self.normalize_monitor(
            str(merged.get("monitor") or "") or None)
        budget_ms = merged.get("snapshot_budget_ms")
        budget_ms = int(budget_ms) if isinstance(
            budget_ms, int) and not isinstance(budget_ms, bool) else 1500
        stable_timeout = merged.get("stable_timeout_ms")
        stable_timeout = int(stable_timeout) if isinstance(
            stable_timeout, int) and not isinstance(
                stable_timeout, bool) else 1500
        stable_timeout = max(0, min(5000, stable_timeout))
        started = time.monotonic()

        ui: dict[str, Any] = {}
        ui_error = ""
        try:
            ui = self.ui_tree(force=True, budget_ms=budget_ms) or {}
        except Exception as exc:
            ui_error = f"{type(exc).__name__}: {exc}"
        elements = [e for e in (ui.get("elements") or [])
                    if isinstance(e, dict)]
        windows = [w for w in (ui.get("windows") or [])
                   if isinstance(w, dict)]
        if not windows:
            try:
                windows = [w for w in self.list_windows()
                           if isinstance(w, dict)]
            except Exception:
                windows = []
        foreground = next(
            (w for w in windows if w.get("foreground")), None)
        if foreground is None:
            probe = getattr(self, "_foreground_window", None)
            if callable(probe):
                try:
                    foreground = probe()
                except Exception:
                    foreground = None

        frame = self._stable_frame_pair(monitor, stable_timeout)
        jpeg = frame.pop("_jpeg", b"")
        info = frame.pop("info", {})
        ocr = self._ocr_frame_text(jpeg) if jpeg else {
            **self._ocr_capability(), "text": None, "ran": False}

        uia_readable = bool(
            elements or windows) and ui.get("supported") is not False \
            and not ui_error
        readable = bool(uia_readable or ocr.get("text"))
        reasons = []
        if ui_error:
            reasons.append(f"UIA errore: {ui_error}")
        elif ui.get("error"):
            reasons.append(f"UIA: {ui.get('error')}")
        if not elements and not windows:
            reasons.append("UIA vuota: 0 elementi, 0 finestre")
        if frame["error"]:
            reasons.append(f"frame non catturabile: {frame['error']}")
        ocr_note = "" if ocr["available"] else f"OCR unavailable (declared): {ocr['reason']}"
        if not ocr["available"] and not uia_readable:
            reasons.append(ocr_note)

        # Testi semantici cercabili (nome/valore elemento, titoli).
        texts: list[dict[str, Any]] = []
        for item in elements:
            for field in ("name", "value", "label", "text"):
                value = str(item.get(field) or "").strip()
                if value:
                    texts.append({
                        "text": value, "source": f"uia.{field}",
                        "role": item.get("role"),
                        "bounds": item.get("bounds") or {
                            "left": item.get("x"), "top": item.get("y"),
                            "width": item.get("width"),
                            "height": item.get("height")},
                        "owner_monitor": item.get("owner_monitor"),
                        "native_handle": item.get("native_handle")})
                    break
        for win in windows:
            title = str(win.get("title") or "").strip()
            if title:
                texts.append({
                    "text": title, "source": "window.title",
                    "role": "Window",
                    "process_name": win.get("process_name"),
                    "native_handle": win.get("native_handle"),
                    "foreground": bool(win.get("foreground"))})

        snapshot = {
            "read_before_act": True,
            "monitor": monitor,
            "mosaic": self.mosaic_state(selected=monitor),
            "readable": readable,
            "uia": {
                "supported": ui.get("supported"),
                "complete": ui.get("complete"),
                "stale": bool(ui.get("stale")),
                "error": ui_error or ui.get("error") or "",
                "element_count": len(elements),
                "window_count": len(windows),
                "incomplete_reason": ui.get("incomplete_reason") or "",
            },
            "elements": texts[:200],
            "elements_shown": min(len(texts), 200),
            "elements_total": len(texts),
            "windows": [{
                "title": w.get("title"),
                "process_name": w.get("process_name"),
                "native_handle": w.get("native_handle"),
                "foreground": bool(w.get("foreground")),
                "bounds": w.get("bounds") or {
                    "left": w.get("x"), "top": w.get("y"),
                    "width": w.get("width"), "height": w.get("height")},
            } for w in windows[:80]],
            "foreground_window": ({
                "title": foreground.get("title"),
                "process_name": foreground.get("process_name"),
                "native_handle": foreground.get("native_handle"),
            } if isinstance(foreground, dict) else None),
            "frame": {
                **frame,
                "view_bounds": info.get("view_bounds") or {
                    "left": info.get("left"), "top": info.get("top"),
                    "width": info.get("width"),
                    "height": info.get("height")},
                "capture_engine": info.get("capture_engine"),
                "fallback_used": bool(info.get("fallback_used")),
            },
            "ocr": {k: v for k, v in ocr.items() if k != "text"},
            "ocr_text_chars": len(ocr.get("text") or ""),
            "unreadable_reasons": reasons,
            "notes": [ocr_note] if ocr_note else [],
            "ocr_unavailable_declared": not ocr["available"],
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }
        # Verifica attese (se dichiarate) sullo snapshot appena letto.
        verification = self._verify_expected(merged, snapshot, texts,
                                             windows, foreground,
                                             ocr.get("text") or "")
        snapshot["verification"] = verification
        snapshot["semantic_stable"] = bool(
            readable and verification["ok"] and (elements or windows))
        snapshot["frame_stable"] = bool(frame["stable"])
        snapshot["verified"] = bool(
            snapshot["semantic_stable"]
            and (frame["stable"] or verification["expected_declared"]))
        return snapshot

    @staticmethod
    def _expected_texts(payload: dict[str, Any]) -> list[str]:
        raw = payload.get("expected_text")
        if isinstance(raw, str):
            return [raw] if raw.strip() else []
        if isinstance(raw, list):
            return [str(v) for v in raw if str(v).strip()]
        return []

    def _verify_expected(self, payload, snapshot, texts, windows,
                         foreground, ocr_text) -> dict[str, Any]:
        checks: list[dict[str, Any]] = []
        ok = True
        for wanted in self._expected_texts(payload):
            needle = _norm_text(wanted)
            match = next(
                (t for t in texts
                 if needle and needle in _norm_text(t["text"])), None)
            via = match["source"] if match else None
            if match is None and needle and needle in _norm_text(
                    ocr_text):
                match, via = {"text": wanted}, "ocr"
            found = match is not None
            ok = ok and found
            checks.append({"kind": "expected_text", "wanted": wanted,
                           "found": found, "via": via,
                           "match": match})
        expected_window = payload.get("expected_window")
        if expected_window not in (None, "", {}):
            spec = ({"title": expected_window}
                    if isinstance(expected_window, str)
                    else dict(expected_window))
            want_title = _norm_text(spec.get("title"))
            want_proc = _norm_text(
                spec.get("process_name") or spec.get("process"))
            want_handle = int(spec.get("native_handle") or 0)
            pool = windows
            if spec.get("foreground") is True:
                pool = [foreground] if isinstance(
                    foreground, dict) else []

            def _matches(win):
                if not isinstance(win, dict):
                    return False
                if want_handle and int(
                        win.get("native_handle") or 0) != want_handle:
                    return False
                if want_proc:
                    proc = _norm_text(win.get("process_name"))
                    if proc.removesuffix(".exe") != \
                            want_proc.removesuffix(".exe"):
                        return False
                if want_title and want_title not in _norm_text(
                        win.get("title")):
                    return False
                return bool(want_handle or want_proc or want_title)

            match = next((w for w in pool if _matches(w)), None)
            found = match is not None
            ok = ok and found
            checks.append({
                "kind": "expected_window", "wanted": spec,
                "found": found,
                "match": ({
                    "title": match.get("title"),
                    "process_name": match.get("process_name"),
                    "native_handle": match.get("native_handle"),
                    "foreground": bool(match.get("foreground")),
                } if match else None)})
        return {"ok": ok, "checks": checks,
                "expected_declared": bool(checks)}


    # -- v81 lens / zoom (no coordinates, no HUD controls) ----------
    @staticmethod
    def _lens_bounds(item: dict[str, Any]) -> dict[str, int] | None:
        raw = item.get("bounds") if isinstance(item.get("bounds"), dict) else {}
        def pick(*keys):
            for key in keys:
                value = raw.get(key, item.get(key))
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    return int(value)
            return None
        left, top = pick("left", "x"), pick("top", "y")
        width, height = pick("width", "w"), pick("height", "h")
        if width is None and pick("right") is not None and left is not None:
            width = pick("right") - left
        if height is None and pick("bottom") is not None and top is not None:
            height = pick("bottom") - top
        if None in (left, top, width, height) or width <= 0 or height <= 0:
            return None
        return {"left": left, "top": top, "width": width,
                "height": height, "right": left + width,
                "bottom": top + height}

    def _lens_target_summary(self, item, kind, bounds):
        return {
            "kind": kind,
            "name": item.get("name") or item.get("title") or item.get("label"),
            "title": item.get("title"),
            "role": item.get("role") or ("Window" if kind == "window" else None),
            "automation_id": item.get("automation_id"),
            "element_id": item.get("element_id"),
            "native_handle": item.get("native_handle"),
            "process_name": item.get("process_name") or item.get("process"),
            "source": item.get("source"),
            "bounds": bounds,
            "center_absolute": [bounds["left"] + bounds["width"] // 2,
                                bounds["top"] + bounds["height"] // 2],
            "owner_monitor": item.get("owner_monitor"),
        }

    def _resolve_lens_target(self, args, ui):
        query = str(args.get("text") or args.get("query") or
                    args.get("name") or args.get("element") or
                    args.get("label") or "").strip()
        title = str(args.get("window") or args.get("title") or "").strip()
        process = str(args.get("process") or args.get("process_name") or "").strip()
        role = _norm_text(args.get("role"))
        automation_id = str(args.get("automation_id") or "").strip()
        element_id = str(args.get("element_id") or "").strip()
        handle = int(args.get("native_handle") or 0)
        elements = [e for e in (ui.get("elements") or []) if isinstance(e, dict)]
        windows = [w for w in (ui.get("windows") or []) if isinstance(w, dict)]
        if not windows:
            try: windows = [w for w in self.list_windows() if isinstance(w, dict)]
            except Exception: windows = []
        candidates = []
        def add(item, kind, score, why):
            bounds = self._lens_bounds(item)
            if bounds:
                candidates.append((score, why, kind, item, bounds))
        for item in elements:
            if role and _norm_text(item.get("role")) != role: continue
            if automation_id and str(item.get("automation_id") or "") != automation_id: continue
            if element_id and str(item.get("element_id") or "") != element_id: continue
            if handle and int(item.get("native_handle") or 0) != handle: continue
            names = [str(item.get(k) or "") for k in ("name", "value", "label", "text")]
            if query:
                nq = _norm_text(query)
                if any(_norm_text(n) == nq for n in names): add(item, "element", 100, "exact_text")
                elif any(nq in _norm_text(n) for n in names if n): add(item, "element", 70, "contains_text")
            elif automation_id or element_id:
                add(item, "element", 100, "exact_identity")
        # Window explicitly requested, or text fallback if no element.
        if title or process or (query and not candidates):
            wanted = title or query
            for item in windows:
                if handle and int(item.get("native_handle") or 0) != handle: continue
                if process and _norm_text(item.get("process_name")).removesuffix(".exe") != _norm_text(process).removesuffix(".exe"): continue
                wt = str(item.get("title") or "")
                if wanted and _norm_text(wt) == _norm_text(wanted): add(item, "window", 95, "exact_window")
                elif wanted and _norm_text(wanted) in _norm_text(wt): add(item, "window", 65, "contains_window")
                elif process and not wanted: add(item, "window", 90, "exact_process")
        if not candidates and not any((query, title, process, automation_id, element_id, handle)):
            last = getattr(self, "_last_lens_target", None)
            if isinstance(last, dict) and last.get("bounds"):
                return {**last, "resolved_via": "last_target"}, []
            direct = getattr(self, "_direct_target", None)
            if isinstance(direct, dict):
                bounds = self._lens_bounds(direct)
                if bounds:
                    return {**self._lens_target_summary(direct, "element", bounds),
                            "resolved_via": "last_direct_target"}, []
            fg = next((w for w in windows if w.get("foreground")), None)
            if fg is None:
                probe = getattr(self, "_foreground_window", None)
                if callable(probe):
                    try: fg = probe()
                    except Exception: fg = None
            if isinstance(fg, dict) and self._lens_bounds(fg):
                return {**self._lens_target_summary(fg, "window", self._lens_bounds(fg)),
                        "resolved_via": "foreground_window"}, []
        if not candidates:
            raise AgentError(
                "Zoom STOP: target not found semantically; no coordinates guessed and no input sent",
                404, details={"kind": "lens_target_not_found", "executed": False,
                              "query": query or title or process,
                              "hint": "zoom <visible text>, zoom window=<title>, or zoom alone for last/foreground target"})
        candidates.sort(key=lambda c: c[0], reverse=True)
        top = candidates[0][0]
        best = [c for c in candidates if c[0] == top]
        summaries = [self._lens_target_summary(c[3], c[2], c[4]) for c in candidates[:12]]
        if len(best) > 1:
            # Same exact identity duplicated by scan is not ambiguity.
            identities = {(s.get("name"), s.get("role"), s.get("automation_id"),
                           tuple(sorted((s.get("bounds") or {}).items()))) for s in summaries[:len(best)]}
            if len(identities) > 1:
                raise AgentError(
                    "Zoom STOP: ambiguous semantic target; refine text/role/window, no click sent",
                    409, details={"kind": "lens_target_ambiguous", "executed": False,
                                  "candidates": summaries})
        _score, why, kind, item, bounds = best[0]
        return {**self._lens_target_summary(item, kind, bounds),
                "resolved_via": why}, summaries

    def zoom_lens(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """One simple lens command for the web engine.

        ``zoom Salva`` / ``{verb:zoom,args:{text:Salva}}`` reads first,
        resolves the element/window semantically, switches the shared
        stream to a native-pixel crop around it and returns that crop.
        ``click:true`` (or ``zoom click Salva``) then semantic-invokes
        the same identity and re-reads. No coordinates or HUD controls
        are ever requested from the caller.
        """
        payload = dict(payload or {})
        args = dict(payload.get("args") or {}) if isinstance(payload.get("args"), dict) else {}
        args = {**args, **{k: v for k, v in payload.items() if k not in {"args", "action", "verb"}}}
        click = bool(args.get("click") or args.get("invoke") or
                     str(payload.get("verb") or "").lower() in {"zoom_click", "lens_click"} or
                     str(payload.get("action") or "").lower() in {"zoom_click", "lens_click"})
        monitor = self.normalize_monitor(str(args.get("monitor") or "") or None)
        # Read-before-act is intrinsic, not opt-in, for lens+click.
        guard_args = {**args, "monitor": monitor, "read_before_act": True, "allow_animated_frame": True}
        if args.get("text") or args.get("query") or args.get("name"):
            guard_args.setdefault("expected_text", str(args.get("text") or args.get("query") or args.get("name")))
        if args.get("window") or args.get("title"):
            guard_args.setdefault("expected_window", str(args.get("window") or args.get("title")))
        snapshot = self.read_before_act_guard("zoom_click" if click else "zoom", guard_args)
        ui = self.ui_tree(force=True, budget_ms=int(args.get("snapshot_budget_ms") or 1500)) or {}
        target, candidates = self._resolve_lens_target(args, ui)
        bounds = target["bounds"]
        owner = self.monitor_at_absolute(bounds["left"] + bounds["width"] // 2,
                                         bounds["top"] + bounds["height"] // 2)
        if owner is None:
            raise AgentError("Zoom STOP: target center is on no monitor; no input sent", 409,
                             details={"kind": "lens_target_offscreen", "executed": False, "target": target})
        mb = owner["bounds"]
        # Native readable crop: generous context, never upscale mosaic.
        lens_w = min(mb["width"], max(480, min(960, bounds["width"] * 6)))
        lens_h = min(mb["height"], max(270, min(540, bounds["height"] * 10)))
        cx, cy = target["center_absolute"]
        left = max(mb["left"], min(mb["right"] - lens_w, cx - lens_w // 2))
        top = max(mb["top"], min(mb["bottom"] - lens_h, cy - lens_h // 2))
        lens = {"left": int(left), "top": int(top), "width": int(lens_w),
                "height": int(lens_h), "right": int(left + lens_w),
                "bottom": int(top + lens_h)}
        owner_value = str(owner["number"]) if owner.get("number") else "primary"
        keep_lens = bool(args.get("keep_lens") or args.get("hold"))
        # Exact dezoom state, captured before borrowing the target
        # monitor. Nested lens use preserves the original view.
        prior_state = self._remember_lens_return_state()
        prior_view = self._lens_return_payload(prior_state)
        self.config.monitor = owner_value
        try:
            crop = self.set_capture_region({"monitor": owner_value, "region": {
                "x": lens["left"], "y": lens["top"], "width": lens["width"],
                "height": lens["height"]}, "client_id": args.get("client_id"),
                "transient_lens": not keep_lens,
                "return_to_previous_view": not keep_lens,
                "return_to_mosaic": not keep_lens})
            # set_capture_region may have remembered the borrowed
            # monitor; the authoritative state is the one above.
            self._lens_return_state = prior_state
            jpeg, info = self.capture_frame(owner_value, force_fresh=True)
        except Exception:
            if not keep_lens:
                self.return_to_previous_view("zoom_error")
            raise
        image_w = image_h = None; image_url = None; native = False
        try:
            from PIL import Image
            image = Image.open(io.BytesIO(jpeg)); image.load()
            view = info.get("view_bounds") or {}
            # If capture ignored crop (fallback/fake), crop bytes here.
            if int(view.get("width") or 0) != lens["width"] or int(view.get("left") or 0) != lens["left"]:
                sx = image.width / max(1, int(view.get("width") or image.width))
                sy = image.height / max(1, int(view.get("height") or image.height))
                box = (max(0, int((lens["left"] - int(view.get("left") or 0)) * sx)),
                       max(0, int((lens["top"] - int(view.get("top") or 0)) * sy)),
                       min(image.width, int((lens["right"] - int(view.get("left") or 0)) * sx)),
                       min(image.height, int((lens["bottom"] - int(view.get("top") or 0)) * sy)))
                if box[2] - box[0] >= 16 and box[3] - box[1] >= 16:
                    image = image.crop(box)
                    buf = io.BytesIO(); image.save(buf, format="JPEG", quality=88)
                    jpeg = buf.getvalue()
            image_w, image_h = image.width, image.height
            native = image_w >= lens["width"] * 0.95 and image_h >= lens["height"] * 0.95
        except Exception:
            pass
        if args.get("include_image", True) is not False and jpeg:
            image_url = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
        self._last_lens_target = dict(target)
        result = {
            "verified": bool(snapshot and snapshot.get("verified")),
            "readable": bool(snapshot and snapshot.get("readable")),
            "read_before_act": snapshot,
            "target": target, "candidates": candidates,
            "lens": lens, "monitor": owner_value,
            "monitor_label": owner.get("label"), "monitor_bounds": mb,
            "crop": crop, "capture_region": crop.get("capture_region"),
            "image_data_url": image_url, "image_width": image_w,
            "image_height": image_h, "image_bytes": len(jpeg or b""),
            "native_pixels": native,
            "readability": "native crop captured for this click; previous view restored" if native else "crop captured; native scale not proven by capture metadata",
            "transient_lens": not keep_lens,
            "lens_gesture": "Shift+click",
            "previous_monitor": prior_view["monitor"],
            "previous_view": prior_view["return_view"],
            "return_monitor": prior_view["monitor"],
            "return_view": prior_view["return_view"],
            "returned_to_previous_view": False,
            "returned_to_mosaic": False,
            "coordinates_requested": False, "hud_controls_used": False,
            "mouse_used": False, "keyboard_used": False, "hud_used": False,
            "input_mode": "lens-semantic", "click_requested": click,
            "next": "zoom click <same text> clicks semantically, then previous view" if not click else "previous view restored",
        }
        try:
            if click:
                if target["kind"] != "element":
                    raise AgentError("Zoom click STOP: resolved target is a window, not a clickable element; no click sent, previous view restored",
                                     409, details={"kind": "lens_click_window_target", "executed": False,
                                                   "lens": result,
                                                   "returned_to_previous_view": not keep_lens,
                                                   "returned_to_mosaic": bool(not keep_lens and prior_view["monitor"] == "all"),
                                                   "return_view": prior_view["return_view"],
                                                   "return_monitor": prior_view["monitor"]})
                invoked = self.semantic_invoke(
                    str(target.get("name") or ""), str(target.get("role") or ""),
                    str(target.get("automation_id") or ""),
                    element_id=str(target.get("element_id") or ""),
                    native_handle=int(target.get("native_handle") or 0),
                    source=str(target.get("source") or ""),
                    expected_bounds=bounds, allow_physical=False,
                    monitor=owner_value)
                after = self.read_snapshot({"monitor": owner_value})
                result.update({"click": invoked, "after_snapshot": after,
                               "verified": bool(invoked.get("verified") and after.get("readable")),
                               "executed": True})
            else:
                result["executed"] = False
        finally:
            if not keep_lens:
                returned = self.return_to_previous_view(
                    "zoom_click" if click else "zoom")
                result.update({
                    "returned_to_previous_view": True,
                    "lens_returned_to_previous_view": True,
                    "returned_to_mosaic": returned["returned_to_mosaic"],
                    "lens_returned_to_mosaic": returned["returned_to_mosaic"],
                    "return_view": returned["return_view"],
                    "restored_view": returned["restored_view"],
                    "selected_monitor": returned["selected_monitor"],
                    "capture_region_after": returned["capture_region"],
                    "lens_return": returned})
            else:
                result.update({"returned_to_previous_view": False,
                               "returned_to_mosaic": False,
                               "selected_monitor": owner_value,
                               "capture_region_after":
                                   result.get("capture_region")})
        return result

    def read_before_act_guard(self, action: str,
                              payload: dict[str, Any]
                              ) -> dict[str, Any] | None:
        """None se guard non richiesto; report se ok; STOP se no.

        Stop = AgentError 409 con snapshot allegato ed
        ``executed=false``: l'azione non parte proprio.
        """
        if not guard_requested(payload):
            return None
        if action not in READ_BEFORE_ACT_ACTIONS:
            raise AgentError(
                f"read-before-act non applicabile a {action}: "
                "expected_text/expected_window richiedono un'azione "
                "GUI/comando, non un'azione file/script",
                400, details={"kind": "read_before_act_unsupported",
                              "executed": False, "action": action})
        snapshot = self.read_snapshot(payload)
        problems = []
        if not snapshot["readable"]:
            problems.append(
                "schermo non leggibile: "
                + "; ".join(snapshot["unreadable_reasons"]
                            or ["nessuna fonte semantica"]))
        animated_tolerated = bool(
            not snapshot["frame"]["stable"] and snapshot["readable"]
            and snapshot["verification"]["ok"]
            and (payload.get("allow_animated_frame") is True
                 or action in {"zoom", "lens", "zoom_click"}))
        snapshot["frame"]["animated_tolerated"] = animated_tolerated
        snapshot["animated_frame_tolerated"] = animated_tolerated
        if animated_tolerated:
            snapshot["verified"] = True
            snapshot.setdefault("notes", []).append(
                "animated frame tolerated: semantic target verified")
        if not snapshot["frame"]["stable"] and not animated_tolerated:
            problems.append(
                "frame non stabile dopo "
                f"{snapshot['frame']['attempts']} coppie "
                f"(hash {snapshot['frame']['frame_hashes']})"
                + (f": {snapshot['frame']['error']}"
                   if snapshot["frame"]["error"] else ""))
        for check in snapshot["verification"]["checks"]:
            if not check["found"]:
                problems.append(
                    f"{check['kind']} non trovato: {check['wanted']!r} "
                    "(cercato in UIA/finestre"
                    + ("/OCR" if snapshot["ocr"]["available"]
                       else "; OCR non disponibile, dichiarato")
                    + ")")
        if problems:
            kind = ("read_before_act_unreadable"
                    if not snapshot["readable"] else
                    "read_before_act_frame_unstable"
                    if not snapshot["frame"]["stable"] else
                    "read_before_act_expected_not_found")
            raise AgentError(
                "Read-before-act STOP, nessuna azione eseguita: "
                + "; ".join(problems),
                409, details={"kind": kind, "executed": False,
                              "action": action,
                              "read_before_act": snapshot,
                              "mouse_used": False,
                              "keyboard_used": False,
                              "hint": ("rileggi lo snapshot, correggi "
                                       "expected_*/vista, poi riprova; "
                                       "mai aggirare con clic ciechi")})
        return snapshot
