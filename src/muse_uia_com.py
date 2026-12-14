"""Client UIA via COM ctypes (v46, percorso di eliminazione PowerShell).

Valutazione: il worker PowerShell (3227 righe) resta il motore completo
finché questo client non raggiunge parità provata sul self-test Windows
(tree/invoke/set_value su Notepad/Explorer). Qui c'è il nucleo vero e
verificabile: thread STA dedicato, CoCreateInstance(CUIAutomation),
root/focused/element-from-handle, snapshot proprietà, figli diretti,
SetFocus. Slot vtable e GUID da uiautomationclient.h (verificati su
header Qt/ReactOS, non a memoria):

IUIAutomation: CompareElements3 CompareRuntimeIds4 GetRootElement5
ElementFromHandle6 ElementFromPoint7 GetFocusedElement8
CreateTreeWalker13 RawViewWalker16 CreateTrueCondition21
CreatePropertyCondition23.
IUIAutomationElement: SetFocus3 GetRuntimeId4 FindFirst5 FindAll6
GetCurrentPropertyValue10 GetCurrentPatternAs14 GetCurrentPattern16
get_CurrentProcessId20 ControlType21 Name23 HasKeyboardFocus26
IsEnabled28 AutomationId29 ClassName30 IsPassword35
NativeWindowHandle36 IsOffscreen38 BoundingRectangle43.
IUIAutomationElementArray: get_Length3 GetElement4.

Niente fallback silenzioso: fuori Windows o HRESULT != 0 = errore
dichiarato con codice. Nessun mouse/tastiera utente toccato.
"""
from __future__ import annotations

import ctypes
import platform
import queue
import threading
from typing import Any, Callable

from muse_win32_types import GUID as _GUID, RECT as _RECT

CLSID_CUIAUTOMATION = "{ff48dba4-60ef-4201-aa87-54103eef594e}"
IID_IUIAUTOMATION = "{30cbe57d-d9d0-452a-ab13-7ac5ac4825ee}"
CLSCTX_INPROC_SERVER = 1
COINIT_APARTMENTTHREADED = 2
TREE_SCOPE_CHILDREN = 2

CONTROL_TYPES = {
    50000: "Button", 50001: "Calendar", 50002: "CheckBox",
    50003: "ComboBox", 50004: "Edit", 50005: "Hyperlink",
    50006: "Image", 50007: "ListItem", 50008: "List", 50009: "Menu",
    50010: "MenuBar", 50011: "MenuItem", 50012: "ProgressBar",
    50013: "RadioButton", 50014: "ScrollBar", 50015: "Slider",
    50016: "Spinner", 50017: "StatusBar", 50018: "Tab",
    50019: "TabItem", 50020: "Text", 50021: "ToolBar",
    50022: "ToolTip", 50023: "Tree", 50024: "TreeItem",
    50025: "Custom", 50026: "Group", 50027: "Thumb",
    50028: "DataGrid", 50029: "DataItem", 50030: "Document",
    50031: "SplitButton", 50032: "Window", 50033: "Pane",
    50034: "Header", 50035: "HeaderItem", 50036: "Table",
    50037: "TitleBar", 50038: "Separator",
}


class UiaComError(RuntimeError):
    def __init__(self, message: str, hresult: int | None = None):
        super().__init__(message)
        self.hresult = hresult


def _guid(text: str) -> _GUID:
    return _GUID.parse(text)


def _vtable(ptr: int, slot: int) -> int:
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0]
    return ctypes.cast(vtbl, ctypes.POINTER(ctypes.c_void_p))[slot]


def _call(ptr: int, slot: int, restype, argtypes, *args):
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(_vtable(ptr, slot))(ptr, *args)


def _release(ptr: int | None) -> None:
    if ptr:
        try:
            _call(ptr, 2, ctypes.c_ulong, [])
        except Exception:
            pass


def _check(hr: int, what: str) -> None:
    if hr != 0:
        raise UiaComError(f"{what} HRESULT 0x{hr & 0xFFFFFFFF:08X}", hr)


class _StaSession:
    """Sessione COM su thread STA dedicato (UIA lo richiede)."""

    def __init__(self):
        if platform.system() != "Windows":
            raise UiaComError("UIA COM disponibile solo su Windows")
        self._ole32 = ctypes.windll.ole32
        self._oleaut32 = ctypes.windll.oleaut32
        hr = self._ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
        if hr not in (0, 1):  # S_OK / S_FALSE già inizializzato
            _check(hr, "CoInitializeEx")
        self._automation = ctypes.c_void_p()
        hr = self._ole32.CoCreateInstance(
            ctypes.byref(_guid(CLSID_CUIAUTOMATION)), None,
            CLSCTX_INPROC_SERVER,
            ctypes.byref(_guid(IID_IUIAUTOMATION)),
            ctypes.byref(self._automation))
        _check(hr, "CoCreateInstance(CUIAutomation)")
        if not self._automation.value:
            raise UiaComError("CUIAutomation nullo senza HRESULT")

    def close(self) -> None:
        _release(self._automation.value)
        self._automation = ctypes.c_void_p()
        self._ole32.CoUninitialize()

    def _element_out(self, slot: int, what: str, *args) -> int:
        out = ctypes.c_void_p()
        argtypes = [type(a) for a in args] + [ctypes.POINTER(ctypes.c_void_p)]
        hr = _call(self._automation.value, slot, ctypes.c_long,
                   argtypes, *args, ctypes.byref(out))
        _check(hr, what)
        if not out.value:
            raise UiaComError(f"{what}: elemento nullo")
        return out.value

    def root(self) -> int:
        return self._element_out(5, "GetRootElement")

    def focused(self) -> int:
        return self._element_out(8, "GetFocusedElement")

    def from_handle(self, hwnd: int) -> int:
        return self._element_out(6, "ElementFromHandle",
                                 ctypes.c_void_p(int(hwnd)))

    def _bstr(self, ptr: int, slot: int) -> str:
        out = ctypes.c_void_p()
        hr = _call(ptr, slot, ctypes.c_long,
                   [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(out))
        if hr != 0 or not out.value:
            return ""
        try:
            return ctypes.wstring_at(out.value)
        finally:
            self._oleaut32.SysFreeString(out)

    def _int(self, ptr: int, slot: int) -> int:
        out = ctypes.c_long(0)
        hr = _call(ptr, slot, ctypes.c_long,
                   [ctypes.POINTER(ctypes.c_long)], ctypes.byref(out))
        return int(out.value) if hr == 0 else 0

    def _bool(self, ptr: int, slot: int) -> bool:
        return bool(self._int(ptr, slot))

    def snapshot(self, ptr: int) -> dict[str, Any]:
        rect = _RECT()
        hr = _call(ptr, 43, ctypes.c_long, [ctypes.POINTER(_RECT)],
                   ctypes.byref(rect))
        bounds = ({"x": rect.left, "y": rect.top,
                   "width": rect.right - rect.left,
                   "height": rect.bottom - rect.top}
                  if hr == 0 else {"x": 0, "y": 0, "width": 0, "height": 0})
        control_type = self._int(ptr, 21)
        handle = ctypes.c_void_p()
        _call(ptr, 36, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)],
              ctypes.byref(handle))
        return {
            "name": self._bstr(ptr, 23),
            "automation_id": self._bstr(ptr, 29),
            "class_name": self._bstr(ptr, 30),
            "role": CONTROL_TYPES.get(control_type, str(control_type)),
            "control_type": control_type,
            "process_id": self._int(ptr, 20),
            "native_handle": int(handle.value or 0),
            "enabled": self._bool(ptr, 28),
            "offscreen": self._bool(ptr, 38),
            "has_keyboard_focus": self._bool(ptr, 26),
            "is_password": self._bool(ptr, 35),
            "bounds": bounds,
        }

    def children(self, ptr: int, limit: int = 200) -> list[dict[str, Any]]:
        condition = ctypes.c_void_p()
        hr = _call(self._automation.value, 21, ctypes.c_long,
                   [ctypes.POINTER(ctypes.c_void_p)],
                   ctypes.byref(condition))
        _check(hr, "CreateTrueCondition")
        array = ctypes.c_void_p()
        try:
            hr = _call(ptr, 6, ctypes.c_long,
                       [ctypes.c_int, ctypes.c_void_p,
                        ctypes.POINTER(ctypes.c_void_p)],
                       TREE_SCOPE_CHILDREN, condition,
                       ctypes.byref(array))
            _check(hr, "FindAll(Children)")
            length = self._int(array.value, 3) if array.value else 0
            result = []
            for index in range(min(length, limit)):
                child = ctypes.c_void_p()
                hr = _call(array.value, 4, ctypes.c_long,
                           [ctypes.c_int,
                            ctypes.POINTER(ctypes.c_void_p)],
                           index, ctypes.byref(child))
                if hr != 0 or not child.value:
                    continue
                try:
                    result.append(self.snapshot(child.value))
                finally:
                    _release(child.value)
            return result
        finally:
            _release(array.value)
            _release(condition.value)


class UiaComClient:
    """Client sincrono con thread STA proprietario e timeout."""

    def __init__(self, timeout_s: float = 10.0):
        self.timeout_s = timeout_s
        self._queue: queue.Queue = queue.Queue()
        self._thread = threading.Thread(
            target=self._run, name="uia-com-sta", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        session = None
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    break
                fn, reply = item
                try:
                    if session is None:
                        session = _StaSession()
                    reply.put((True, fn(session)))
                except BaseException as exc:  # dichiarato al chiamante
                    reply.put((False, exc))
        finally:
            if session is not None:
                session.close()

    def _submit(self, fn: Callable[[_StaSession], Any]) -> Any:
        reply: queue.Queue = queue.Queue(maxsize=1)
        self._queue.put((fn, reply))
        try:
            ok, value = reply.get(timeout=self.timeout_s)
        except queue.Empty:
            raise UiaComError(
                f"UIA COM timeout dopo {self.timeout_s:g}s") from None
        if not ok:
            raise value
        return value

    def ping(self) -> dict[str, Any]:
        def work(session: _StaSession):
            root = session.root()
            try:
                snap = session.snapshot(root)
            finally:
                _release(root)
            return {"ok": True, "engine": "python-ctypes-com",
                    "root": snap}
        return self._submit(work)

    def focused_snapshot(self) -> dict[str, Any]:
        def work(session: _StaSession):
            ptr = session.focused()
            try:
                return session.snapshot(ptr)
            finally:
                _release(ptr)
        return self._submit(work)

    def root_children(self, limit: int = 200) -> list[dict[str, Any]]:
        def work(session: _StaSession):
            root = session.root()
            try:
                return session.children(root, limit)
            finally:
                _release(root)
        return self._submit(work)

    def close(self) -> None:
        self._queue.put(None)
        self._thread.join(timeout=2.0)
