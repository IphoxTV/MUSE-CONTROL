"""Pointer touch/pen separato v62 (vietato percorso normale).

GitHub/Microsoft research in docs/RESEARCH-GITHUB-DIRECT-SHELL.md:
nessun progetto prova StartButton Toggle/Invoke affidabile Win11;
il canale nuovo e' synthetic pointer touch/pen, distinto dal mouse.
Evidenza reale v60: touch su shell promosso a mouse, cursore
utente mosso, Start non aperto. Anche pen e' WM_POINTER e puo'
essere promossa da DefWindowProc; nessuna garanzia cursore fermo.
Touch/pen vietati nel percorso normale v62. Se un tap futuro su
superficie provata promuove, ripristino immediato SetCursorPos
alla posizione originale e fallimento dichiarato. Mai SendInput.
"""
from __future__ import annotations

import ctypes
import time
from typing import Any

from muse_win32_types import POINT, RECT

PT_POINTER = 1
PT_TOUCH = 2
PT_PEN = 3

POINTER_FLAG_NEW = 0x00000001
POINTER_FLAG_INRANGE = 0x00000002
POINTER_FLAG_INCONTACT = 0x00000004
POINTER_FLAG_FIRSTBUTTON = 0x00000010
POINTER_FLAG_PRIMARY = 0x00002000
POINTER_FLAG_DOWN = 0x00010000
POINTER_FLAG_UPDATE = 0x00020000
POINTER_FLAG_UP = 0x00040000

POINTER_FEEDBACK_DEFAULT = 1
POINTER_FEEDBACK_INDIRECT = 2
POINTER_FEEDBACK_NONE = 3
TOUCH_FEEDBACK_INDIRECT = 2

TOUCH_MASK_CONTACTAREA = 0x00000001
TOUCH_MASK_ORIENTATION = 0x00000002
TOUCH_MASK_PRESSURE = 0x00000004
PEN_MASK_PRESSURE = 0x00000001
PEN_FLAG_FIRSTBUTTON = 0x00000001


class POINTER_INFO(ctypes.Structure):
    _fields_ = [
        ("pointerType", ctypes.c_uint32),
        ("pointerId", ctypes.c_uint32),
        ("frameId", ctypes.c_uint32),
        ("pointerFlags", ctypes.c_uint32),
        ("sourceDevice", ctypes.c_void_p),
        ("hwndTarget", ctypes.c_void_p),
        ("ptPixelLocation", POINT),
        ("ptHimetricLocation", POINT),
        ("ptPixelLocationRaw", POINT),
        ("ptHimetricLocationRaw", POINT),
        ("dwTime", ctypes.c_uint32),
        ("historyCount", ctypes.c_uint32),
        ("InputData", ctypes.c_int32),
        ("dwKeyStates", ctypes.c_uint32),
        ("PerformanceCount", ctypes.c_uint64),
        ("ButtonChangeType", ctypes.c_int32),
    ]


class POINTER_TOUCH_INFO(ctypes.Structure):
    _fields_ = [
        ("pointerInfo", POINTER_INFO),
        ("touchFlags", ctypes.c_uint32),
        ("touchMask", ctypes.c_uint32),
        ("rcContact", RECT),
        ("rcContactRaw", RECT),
        ("orientation", ctypes.c_uint32),
        ("pressure", ctypes.c_uint32),
    ]


class POINTER_PEN_INFO(ctypes.Structure):
    _fields_ = [
        ("pointerInfo", POINTER_INFO),
        ("penFlags", ctypes.c_uint32),
        ("penMask", ctypes.c_uint32),
        ("pressure", ctypes.c_uint32),
        ("rotation", ctypes.c_uint32),
        ("tiltX", ctypes.c_int32),
        ("tiltY", ctypes.c_int32),
    ]


class _POINTER_TYPE_UNION(ctypes.Union):
    _fields_ = [
        ("touchInfo", POINTER_TOUCH_INFO),
        ("penInfo", POINTER_PEN_INFO),
    ]


class POINTER_TYPE_INFO(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("union", _POINTER_TYPE_UNION),
    ]


def _fill_pointer_info(info: POINTER_INFO, pointer_type: int,
                       x: int, y: int, flags: int,
                       pointer_id: int = 1) -> None:
    info.pointerType = int(pointer_type)
    info.pointerId = int(pointer_id)
    info.frameId = 0
    info.pointerFlags = int(flags)
    info.sourceDevice = None
    info.hwndTarget = None
    info.ptPixelLocation = POINT(int(x), int(y))
    info.ptHimetricLocation = POINT(int(x), int(y))
    info.ptPixelLocationRaw = POINT(int(x), int(y))
    info.ptHimetricLocationRaw = POINT(int(x), int(y))
    info.dwTime = 0
    info.historyCount = 1
    info.InputData = 0
    info.dwKeyStates = 0
    info.PerformanceCount = 0
    info.ButtonChangeType = 0


def _touch_info(x: int, y: int, flags: int) -> POINTER_TOUCH_INFO:
    item = POINTER_TOUCH_INFO()
    _fill_pointer_info(item.pointerInfo, PT_TOUCH, x, y, flags)
    item.touchFlags = 0
    item.touchMask = (TOUCH_MASK_CONTACTAREA | TOUCH_MASK_ORIENTATION
                      | TOUCH_MASK_PRESSURE)
    item.rcContact = RECT(int(x) - 4, int(y) - 4,
                          int(x) + 4, int(y) + 4)
    item.rcContactRaw = item.rcContact
    item.orientation = 90
    item.pressure = 512
    return item


def _pen_info(x: int, y: int, flags: int,
              pen_flags: int) -> POINTER_PEN_INFO:
    item = POINTER_PEN_INFO()
    _fill_pointer_info(item.pointerInfo, PT_PEN, x, y, flags)
    item.penFlags = int(pen_flags)
    item.penMask = PEN_MASK_PRESSURE
    item.pressure = 512
    item.rotation = 0
    item.tiltX = 0
    item.tiltY = 0
    return item


def tap_sequence(x: int, y: int, pointer_type: int = PT_TOUCH):
    """Sequenza down/update/up dichiarata, testabile senza Windows."""
    down = (POINTER_FLAG_NEW | POINTER_FLAG_INRANGE
            | POINTER_FLAG_INCONTACT | POINTER_FLAG_DOWN
            | POINTER_FLAG_PRIMARY)
    update = (POINTER_FLAG_INRANGE | POINTER_FLAG_INCONTACT
              | POINTER_FLAG_UPDATE | POINTER_FLAG_PRIMARY)
    up = POINTER_FLAG_INRANGE | POINTER_FLAG_UP | POINTER_FLAG_PRIMARY
    if pointer_type == PT_PEN:
        down |= POINTER_FLAG_FIRSTBUTTON
        update |= POINTER_FLAG_FIRSTBUTTON
        return [
            _pen_info(x, y, down, PEN_FLAG_FIRSTBUTTON),
            _pen_info(x, y, update, PEN_FLAG_FIRSTBUTTON),
            _pen_info(x, y, up, 0),
        ]
    return [_touch_info(x, y, down), _touch_info(x, y, update),
            _touch_info(x, y, up)]


class SyntheticPointer:
    """Tap touch (preferito) / pen, con misura cursore utente."""

    def __init__(self, user32=None):
        self.user32 = user32

    def _dll(self):
        if self.user32 is not None:
            return self.user32
        return ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]

    @staticmethod
    def _last_error() -> int:
        try:
            return int(ctypes.get_last_error())
        except Exception:
            return 0

    def cursor_pos(self, user32=None) -> tuple[int, int] | None:
        user32 = user32 or self._dll()
        point = POINT(0, 0)
        try:
            fn = user32.GetCursorPos
            self._proto(fn, [ctypes.POINTER(POINT)], ctypes.c_bool)
            if fn(ctypes.byref(point)):
                return int(point.x), int(point.y)
        except Exception:
            pass
        return None

    def capabilities(self) -> dict[str, Any]:
        """Dry-run audit: simboli/struct, nessuna iniezione."""
        result = {
            "pointer_info_size": ctypes.sizeof(POINTER_INFO),
            "pointer_touch_info_size": ctypes.sizeof(POINTER_TOUCH_INFO),
            "pointer_pen_info_size": ctypes.sizeof(POINTER_PEN_INFO),
            "pointer_type_info_size": ctypes.sizeof(POINTER_TYPE_INFO),
            "synthetic_device": False, "legacy_touch": False,
            "injected": False,
        }
        try:
            user32 = self._dll()
            result["synthetic_device"] = bool(
                hasattr(user32, "CreateSyntheticPointerDevice")
                and hasattr(user32, "InjectSyntheticPointerInput"))
            result["legacy_touch"] = bool(
                hasattr(user32, "InitializeTouchInjection")
                and hasattr(user32, "InjectTouchInput"))
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {exc}"
        return result

    @staticmethod
    def _proto(fn, argtypes, restype):
        try:
            fn.argtypes = argtypes; fn.restype = restype
        except Exception:
            pass
        return fn

    def _inject_synthetic(self, user32, x: int, y: int,
                          pointer_type: int) -> dict[str, Any]:
        create = self._proto(
            user32.CreateSyntheticPointerDevice,
            [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32],
            ctypes.c_void_p)
        inject = self._proto(
            user32.InjectSyntheticPointerInput,
            [ctypes.c_void_p, ctypes.POINTER(POINTER_TYPE_INFO),
             ctypes.c_uint32], ctypes.c_bool)
        device = create(int(pointer_type), 1, POINTER_FEEDBACK_NONE)
        if not device:
            return {"acted": False, "api": "synthetic-pointer",
                    "error_code": self._last_error(),
                    "error": "CreateSyntheticPointerDevice fallita"}
        try:
            for item in tap_sequence(x, y, pointer_type):
                wrapped = POINTER_TYPE_INFO()
                wrapped.type = int(pointer_type)
                if pointer_type == PT_PEN:
                    wrapped.union.penInfo = item
                else:
                    wrapped.union.touchInfo = item
                if not inject(device, ctypes.byref(wrapped), 1):
                    return {"acted": False, "api": "synthetic-pointer",
                            "error_code": self._last_error(),
                            "error": "InjectSyntheticPointerInput fallita"}
                time.sleep(0.04)
            return {"acted": True, "api": "synthetic-pointer",
                    "error_code": 0, "error": ""}
        finally:
            try:
                destroy = user32.DestroySyntheticPointerDevice
                self._proto(destroy, [ctypes.c_void_p], None)
                destroy(device)
            except Exception:
                pass

    def _inject_legacy_touch(self, user32, x: int,
                             y: int) -> dict[str, Any]:
        init = user32.InitializeTouchInjection
        self._proto(init, [ctypes.c_uint32, ctypes.c_uint32], ctypes.c_bool)
        if not init(1, TOUCH_FEEDBACK_INDIRECT):
            return {"acted": False, "api": "legacy-touch",
                    "error_code": self._last_error(),
                    "error": "InitializeTouchInjection fallita"}
        inject = self._proto(
            user32.InjectTouchInput,
            [ctypes.c_uint32, ctypes.POINTER(POINTER_TOUCH_INFO)],
            ctypes.c_bool)
        for item in tap_sequence(x, y, PT_TOUCH):
            if not inject(1, ctypes.byref(item)):
                return {"acted": False, "api": "legacy-touch",
                        "error_code": self._last_error(),
                        "error": "InjectTouchInput fallita"}
            time.sleep(0.04)
        return {"acted": True, "api": "legacy-touch",
                "error_code": 0, "error": ""}

    def restore_cursor(self, user32, pos) -> bool:
        if not pos:
            return False
        try:
            fn = user32.SetCursorPos
            self._proto(fn, [ctypes.c_int, ctypes.c_int], ctypes.c_bool)
            return bool(fn(int(pos[0]), int(pos[1])))
        except Exception:
            return False

    def tap(self, x: int, y: int,
            pointer_type: int = PT_TOUCH) -> dict[str, Any]:
        user32 = self._dll()
        before = self.cursor_pos(user32)
        result: dict[str, Any] = {"acted": False, "api": "",
                                  "error_code": 0, "error": ""}
        try:
            if hasattr(user32, "CreateSyntheticPointerDevice"):
                result = self._inject_synthetic(
                    user32, int(x), int(y), int(pointer_type))
            if not result.get("acted") and pointer_type == PT_TOUCH \
                    and hasattr(user32, "InitializeTouchInjection"):
                legacy = self._inject_legacy_touch(
                    user32, int(x), int(y))
                if legacy.get("acted") or not result.get("api"):
                    result = legacy
                else:
                    result["legacy_error"] = legacy.get("error")
                    result["legacy_error_code"] = legacy.get("error_code")
        except Exception as exc:
            result = {"acted": False, "api": "synthetic-pointer",
                      "error_code": self._last_error(),
                      "error": f"{type(exc).__name__}: {exc}"}
        time.sleep(0.08)
        after = self.cursor_pos(user32)
        moved = bool(before is not None and after is not None
                     and before != after)
        restored = False
        if moved:
            restored = self.restore_cursor(user32, before)
            # Verifica immediata; moved resta True come evidenza.
            after_restore = self.cursor_pos(user32)
            restored = bool(restored and after_restore == before)
        result.update({
            "pointer_type": "pen" if pointer_type == PT_PEN else "touch",
            "point": {"x": int(x), "y": int(y)},
            "cursor_before": ({"x": before[0], "y": before[1]}
                              if before else None),
            "cursor_after": ({"x": after[0], "y": after[1]}
                             if after else None),
            "cursor_moved": moved,
            "cursor_restored": restored if moved else True,
            "cursor_delta": (
                {"x": after[0] - before[0], "y": after[1] - before[1]}
                if before and after else None),
            "mouse_used": moved,
            "send_input_used": False,
        })
        return result
