#!/usr/bin/env python3
"""v55: tipi Win32 ctypes unici (bug reale direct_click v54).

Audit v54 PASS 22/22 ma clic diretto reale:
``TypeError: expected _POINT instance instead of _Point``.
Shell dichiarava WindowFromPoint.argtypes=[_POINT] sul user32
condiviso, direct passava una seconda classe _Point identica.
I fake v54 non imponevano argtypes e StubAgent bypassava
_direct_user32/_win32_prototypes: bug invisibile in locale.
Qui il fake impone i tipi come ctypes e il percorso Windows
direct passa dai prototipi veri shell+direct.
"""
from __future__ import annotations

import ast
import ctypes
import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import muse_agent_direct as direct_module  # noqa: E402
import muse_agent_shell as shell_module  # noqa: E402
import muse_capture as capture_module  # noqa: E402
import muse_media as media_module  # noqa: E402
import muse_uia_com as uia_com_module  # noqa: E402
import muse_win32_types as win32_types  # noqa: E402
from muse_agent_common import APP_VERSION  # noqa: E402
from muse_agent_direct import DirectMixin  # noqa: E402
from muse_agent_shell import ShellMixin  # noqa: E402


def _is_pointer_type(expected) -> bool:
    return (isinstance(expected, type)
            and issubclass(expected, ctypes._Pointer))


class FakeFn:
    """Funzione DLL fake che impone argtypes come ctypes vero."""

    def __init__(self, name, impl):
        self.name = name
        self.impl = impl
        self.argtypes = None
        self.restype = None

    def __call__(self, *args):
        if self.argtypes is not None:
            if len(args) != len(self.argtypes):
                raise TypeError(
                    f"{self.name} takes {len(self.argtypes)} arguments "
                    f"({len(args)} given)")
            for index, (expected, value) in enumerate(
                    zip(self.argtypes, args), start=1):
                self._check(index, expected, value)
        return self.impl(*args)

    def _check(self, index, expected, value):
        if isinstance(expected, type) and issubclass(
                expected, ctypes.Structure):
            if not isinstance(value, expected):
                raise TypeError(
                    f"argument {index}: TypeError: expected "
                    f"{expected.__name__} instance instead of "
                    f"{type(value).__name__}")
            return
        if _is_pointer_type(expected):
            target = getattr(value, "_obj", None)
            if value is None or isinstance(
                    target, expected._type_):
                return
            raise TypeError(
                f"argument {index}: TypeError: expected "
                f"{expected.__name__} instance instead of "
                f"{type(value).__name__}")
        if expected is ctypes.c_wchar_p:
            # create_unicode_buffer e' accettato da ctypes vero.
            if value is None or isinstance(value, str) or hasattr(
                    value, "value"):
                return
            raise TypeError(f"argument {index}: expected wchar_p")
        if expected is ctypes.c_void_p:
            if value is None or isinstance(
                    value, (int, ctypes.c_void_p)) or hasattr(
                        value, "_obj"):
                return
            raise TypeError(f"argument {index}: expected void_p")


class FakeUser32:
    def __init__(self):
        self.posts = []
        self.window_from_point_args = []
        self._fns = {}
        impls = {
            "WindowFromPoint": self._window_from_point,
            "GetAncestor": lambda hwnd, _flag: 200,
            "GetWindowThreadProcessId": self._pid,
            "GetWindowTextW": self._text,
            "GetClassNameW": self._class,
            "ScreenToClient": self._screen_to_client,
            "ClientToScreen": lambda hwnd, ref: True,
            "GetWindowRect": self._rect,
            "PostMessageW": self._post,
            "GetCursorPos": self._cursor,
            "IsWindow": lambda hwnd: int(
                getattr(hwnd, "value", hwnd) or 0) in (200, 201),
        }
        self._impls = impls

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        if name not in self._fns:
            self._fns[name] = FakeFn(
                name, self._impls.get(name, lambda *a: 0))
        return self._fns[name]

    def _window_from_point(self, point):
        self.window_from_point_args.append(point)
        return 201

    @staticmethod
    def _pid(_hwnd, pid_ref):
        pid_ref._obj.value = 42
        return 20

    @staticmethod
    def _text(hwnd, buf, _n):
        buf.value = ("Senza titolo - Blocco note"
                     if int(getattr(hwnd, "value", hwnd) or 0) == 200
                     else "")
        return len(buf.value)

    @staticmethod
    def _class(hwnd, buf, _n):
        buf.value = ("Notepad"
                     if int(getattr(hwnd, "value", hwnd) or 0) == 200
                     else "Edit")
        return len(buf.value)

    @staticmethod
    def _screen_to_client(_hwnd, point_ref):
        point_ref._obj.x -= 100
        point_ref._obj.y -= 50
        return True

    @staticmethod
    def _rect(_hwnd, rect_ref):
        rect = rect_ref._obj
        rect.left, rect.top, rect.right, rect.bottom = 0, 0, 800, 600
        return True

    def _post(self, hwnd, msg, wparam, lparam):
        unwrap = lambda v: int(getattr(v, "value", v) or 0)  # noqa: E731
        self.posts.append((unwrap(hwnd), int(msg),
                           unwrap(wparam), unwrap(lparam)))
        return True

    @staticmethod
    def _cursor(point_ref):
        point_ref._obj.x, point_ref._obj.y = 7, 9
        return True


class StubAgent(ShellMixin, DirectMixin):
    """Niente override _direct_user32/_win32_prototypes: veri."""

    def __init__(self):
        self.uia_client = None
        self._direct_target = None

    def _require_input(self):
        return None

    def _absolute_point(self, x, y, monitor=None):
        return int(x), int(y)

    @staticmethod
    def _process_name_for_pid(pid):
        return "notepad"


def windows_with(user32):
    return (
        mock.patch.object(direct_module.platform, "system",
                          return_value="Windows"),
        mock.patch.object(
            ctypes, "windll",
            SimpleNamespace(user32=user32), create=True),
    )


class DirectHitTestTypeTests(unittest.TestCase):
    def test_direct_click_through_real_prototypes(self):
        user32 = FakeUser32()
        agent = StubAgent()
        win, dll = windows_with(user32)
        with win, dll:
            result = agent.direct_click(300, 200)
        # Il prototipo dichiarato e l'istanza passata: stessa classe.
        declared = user32.WindowFromPoint.argtypes
        self.assertEqual(declared, [win32_types.POINT])
        self.assertEqual(len(user32.window_from_point_args), 1)
        passed = user32.window_from_point_args[0]
        self.assertIs(type(passed), win32_types.POINT)
        self.assertEqual((passed.x, passed.y), (300, 200))
        self.assertTrue(result["verified"])
        self.assertEqual(result["method"], "postmessage-mouse")
        self.assertFalse(result["mouse_used"])
        self.assertFalse(result["cursor_moved"])
        self.assertFalse(result["hud_used"])
        msgs = [p[1] for p in user32.posts]
        self.assertEqual(msgs, [0x0200, 0x0201, 0x0202])

    def test_fake_rejects_duplicate_point_class(self):
        # Il fake deve saper riprodurre il bug v54, altrimenti
        # il test sopra non prova niente.
        class _Point(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        user32 = FakeUser32()
        StubAgent._win32_prototypes(user32)
        with self.assertRaises(TypeError) as ctx:
            user32.WindowFromPoint(_Point(1, 2))
        self.assertIn("expected POINT instance instead of _Point",
                      str(ctx.exception))

    def test_drag_scroll_type_through_real_prototypes(self):
        user32 = FakeUser32()
        agent = StubAgent()
        win, dll = windows_with(user32)
        with win, dll:
            agent.direct_click(300, 200)
            agent.direct_type("Ciao")
            agent.direct_drag(100, 100, 300, 260)
            agent.direct_scroll(200, 200, delta_y=120)
        for point in user32.window_from_point_args:
            self.assertIs(type(point), win32_types.POINT)
        chars = [p[2] for p in user32.posts if p[1] == 0x0102]
        self.assertEqual(chars, [ord(c) for c in "Ciao"])


class SharedTypeIdentityTests(unittest.TestCase):
    def test_one_class_object_everywhere(self):
        self.assertIs(direct_module._POINT, win32_types.POINT)
        self.assertIs(shell_module._POINT, win32_types.POINT)
        self.assertIs(ShellMixin._POINT, win32_types.POINT)
        self.assertIs(capture_module._POINT, win32_types.POINT)
        self.assertIs(shell_module.RECT, win32_types.RECT)
        self.assertIs(capture_module._RECT, win32_types.RECT)
        self.assertIs(uia_com_module._RECT, win32_types.RECT)
        self.assertIs(shell_module.GUID, win32_types.GUID)
        self.assertIs(capture_module._GUID, win32_types.GUID)
        self.assertIs(uia_com_module._GUID, win32_types.GUID)

    def test_layouts_fixed_width(self):
        self.assertEqual(ctypes.sizeof(win32_types.POINT), 8)
        self.assertEqual(ctypes.sizeof(win32_types.RECT), 16)
        self.assertEqual(ctypes.sizeof(win32_types.GUID), 16)
        self.assertEqual(
            ctypes.sizeof(win32_types.PROPERTYKEY), 20)
        guid = win32_types.GUID("{AA509086-5CA9-4C25-8F95-589D3C07B48A}")
        self.assertEqual(guid.data1, 0xAA509086)
        self.assertEqual(guid.Data1, 0xAA509086)
        self.assertEqual(
            win32_types.GUID.parse(
                "770aae78-f26f-4dba-a829-253c83d1b387").data2, 0xF26F)
        with self.assertRaises(ValueError):
            win32_types.GUID.parse("770aae78-f26f-4dba-a829-253c83d1")

    def test_no_duplicate_structure_definitions(self):
        # Sweep AST: POINT/RECT/GUID/PROPERTYKEY definiti solo in
        # muse_win32_types; nessun nome Structure duplicato in src
        # (nested incluse). Lo script WASAPI embedded importa i
        # tipi condivisi, non li ridefinisce.
        seen = {}
        for path in sorted((ROOT / "src").glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ClassDef):
                    continue
                if not any(isinstance(base, ast.Attribute)
                           and base.attr in ("Structure", "Union")
                           for base in node.bases):
                    continue
                key = node.name.lstrip("_").lower()
                if key in ("point", "rect", "guid", "propertykey"):
                    self.assertEqual(
                        path.name, "muse_win32_types.py",
                        f"{node.name} ridefinito in {path.name}")
                self.assertNotIn(
                    key, seen,
                    f"Structure duplicata {node.name}: "
                    f"{seen.get(key)} e {path.name}")
                seen[key] = path.name
        script = media_module._AUDIO_CTYPES_SCRIPT
        self.assertIn("from muse_win32_types import GUID, PROPERTYKEY",
                      script)
        self.assertNotIn("class GUID", script)
        self.assertNotIn("class PROPERTYKEY", script)
        env = media_module._child_env()
        self.assertIn(str(ROOT / "src"), env["PYTHONPATH"])

    def test_version_v55(self):
        self.assertEqual(APP_VERSION, "v72")


if __name__ == "__main__":
    unittest.main()
