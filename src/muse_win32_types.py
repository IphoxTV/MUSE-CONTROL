"""Tipi Win32 ctypes condivisi: UNA sola classe per struttura.

v55: il clic diretto reale v54 falliva con
``TypeError: expected _POINT instance instead of _Point`` perche'
``ctypes.windll.user32`` e' condiviso nel processo: shell aveva
dichiarato ``WindowFromPoint.argtypes = [_POINT]`` e direct passava
una seconda classe ``_Point`` con lo stesso layout. Per ctypes due
classi Structure con campi identici NON sono intercambiabili quando
argtypes e' dichiarato. Quindi POINT/RECT/GUID vivono solo qui e
ogni modulo li importa; mai ridefinirli localmente (nemmeno nested).
Larghezze fisse (c_int32/c_uint32): LONG/ULONG Win32 sono 32 bit
anche su x64, e fuori Windows c_long cambia misura.
"""
from __future__ import annotations

import ctypes


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int32), ("y", ctypes.c_int32)]


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_int32), ("top", ctypes.c_int32),
                ("right", ctypes.c_int32), ("bottom", ctypes.c_int32)]


class GUID(ctypes.Structure):
    _fields_ = [("data1", ctypes.c_uint32), ("data2", ctypes.c_uint16),
                ("data3", ctypes.c_uint16),
                ("data4", ctypes.c_ubyte * 8)]

    def __init__(self, *args):
        if len(args) == 1 and isinstance(args[0], str):
            parsed = type(self).parse(args[0])
            ctypes.memmove(ctypes.byref(self), ctypes.byref(parsed),
                           ctypes.sizeof(self))
            return
        super().__init__(*args)

    # Alias maiuscoli (nomi header Win32) senza secondi campi.
    @property
    def Data1(self):  # noqa: N802 - nome header
        return self.data1

    @Data1.setter
    def Data1(self, value):  # noqa: N802
        self.data1 = value

    @property
    def Data2(self):  # noqa: N802
        return self.data2

    @Data2.setter
    def Data2(self, value):  # noqa: N802
        self.data2 = value

    @property
    def Data3(self):  # noqa: N802
        return self.data3

    @Data3.setter
    def Data3(self, value):  # noqa: N802
        self.data3 = value

    @property
    def Data4(self):  # noqa: N802
        return self.data4

    @classmethod
    def parse(cls, text: str) -> "GUID":
        parts = str(text).strip().strip("{}").split("-")
        # Lunghezze esatte 8-4-4-4-12: una coda corta veniva
        # zero-padded in silenzio e QueryInterface cercava un IID
        # diverso da quello dichiarato.
        if len(parts) != 5 or [len(part) for part in parts] != \
                [8, 4, 4, 4, 12]:
            raise ValueError(f"GUID non valido: {text}")
        guid = cls()
        guid.data1 = int(parts[0], 16)
        guid.data2 = int(parts[1], 16)
        guid.data3 = int(parts[2], 16)
        tail = bytes.fromhex(parts[3] + parts[4])
        for i, byte in enumerate(tail):
            guid.data4[i] = byte
        return guid


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", ctypes.c_uint32)]


# Alias storici: stesso oggetto classe, mai copie.
_POINT = POINT
_RECT = RECT
_GUID = GUID

__all__ = ["POINT", "RECT", "GUID", "PROPERTYKEY",
           "_POINT", "_RECT", "_GUID"]
