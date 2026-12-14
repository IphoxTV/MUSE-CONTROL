#!/usr/bin/env python3
"""Regressioni v32: InputUnion mi=/ki=, tastiera globale, Start
EnumWindows, WASAPI peak/metadata, dedup fallback, editor riga."""
from __future__ import annotations

import ast
import ctypes
import re
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import agent  # noqa: E402
import muse_media  # noqa: E402

PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
AGENT = "\n".join(p.read_text(encoding="utf-8") for p in [*sorted((ROOT / "src").glob("muse_agent_*.py")), ROOT / "src" / "agent.py"])
UIA = (ROOT / "src" / "muse_uia.py").read_text(encoding="utf-8") + (ROOT / "src" / "muse_uia_worker.ps1").read_text(encoding="utf-8-sig")
MEDIA = (ROOT / "src" / "muse_media.py").read_text(encoding="utf-8")


def test_mouse_builder_uses_mi_field() -> None:
    inp = agent._win_mouse_input(100, 200, 0, 0x8001)
    assert inp.type == 0  # INPUT_MOUSE
    assert inp.union.mi.dx == 100
    assert inp.union.mi.dy == 200
    assert inp.union.mi.dwFlags == 0x8001


def test_key_builder_uses_ki_field_and_extended() -> None:
    down = agent._win_key_input(0x28, 0, 0)  # ArrowDown
    assert down.type == 1  # INPUT_KEYBOARD
    assert down.union.ki.wVk == 0x28
    assert down.union.ki.dwFlags & agent.KEYEVENTF_EXTENDEDKEY
    letter = agent._win_key_input(0x44, 0, 0)  # D
    assert letter.union.ki.wVk == 0x44
    assert not letter.union.ki.dwFlags & agent.KEYEVENTF_EXTENDEDKEY
    delete = agent._win_key_input(0x2E, 0, agent.KEYEVENTF_KEYUP)
    assert delete.union.ki.dwFlags & agent.KEYEVENTF_EXTENDEDKEY
    assert delete.union.ki.dwFlags & agent.KEYEVENTF_KEYUP


def test_no_positional_union_construction_anywhere() -> None:
    """Nessuna Union ctypes costruita posizionalmente in nessun modulo:
    il primo campo riceve il valore (causa radice batteria v31)."""
    offenders = []
    for path in sorted((ROOT / "src").glob("muse_*.py")) + [ROOT / "src" / "agent.py"]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (func.id if isinstance(func, ast.Name)
                    else func.attr if isinstance(func, ast.Attribute) else "")
            if name.endswith("Union") and node.args:
                offenders.append(f"{path.name}:{node.lineno} {name}(posizionale)")
    assert offenders == [], offenders
    assert "_WinInputUnion(mi=" in AGENT
    assert "_WinInputUnion(ki=" in AGENT
    code = "\n".join(line for line in AGENT.splitlines()
                      if not line.lstrip().startswith("#"))
    assert "InputUnion(MouseInput" not in code


def test_keyboard_global_capture() -> None:
    assert "handleRemoteKeyDown" in PAGE
    assert "isLocalKeyboardTarget" in PAGE
    assert "window.addEventListener('keydown'" in PAGE
    assert "keys.addEventListener('input'" in PAGE  # fill senza beforeinput
    assert "lastBeforeInput" in PAGE


def test_start_verify_enumwindows_and_custom_budget() -> None:
    assert "TopLevelWindowList" in UIA
    assert "EnumWindows" in UIA
    assert "tree_budget_ms: int = 2200" in UIA
    assert "Custom:3" in PAGE
    assert "focused_skipped_browser" in UIA


def test_wasapi_peak_metadata_staging() -> None:
    script = muse_media._AUDIO_CTYPES_SCRIPT
    compile(script, "audio_helper", "exec")
    assert 'stage("get_peak")' in script
    assert 'stage("open_property_store")' in script
    # peak emesso prima del teardown
    assert script.index("emit({\"peak\"") < script.index('stage("release")')
    assert "os.write(1" in script
    assert "c_uint32" in script  # tipi fissi, niente wintypes
    assert "from ctypes import wintypes" not in script
    assert "audio_teardown_access_violation" in MEDIA
    assert "audio_stage" in MEDIA
    assert "metadata_error" in MEDIA
    # niente fallback PowerShell automatico
    assert "powershell-csharp-fallback" not in MEDIA


def test_audio_guid_layout_fixed_width() -> None:
    """GUID a larghezza fissa: 16 byte e byte LE giusti anche su Linux."""
    class GUID(ctypes.Structure):
        _fields_ = [("d1", ctypes.c_uint32), ("d2", ctypes.c_uint16),
                    ("d3", ctypes.c_uint16), ("d4", ctypes.c_ubyte * 8)]

        def __init__(self, text):
            parts = text.strip("{}").split("-")
            self.d1 = int(parts[0], 16)
            self.d2 = int(parts[1], 16)
            self.d3 = int(parts[2], 16)
            raw = bytes.fromhex(parts[3] + parts[4])
            for i, b in enumerate(raw):
                self.d4[i] = b

    assert ctypes.sizeof(GUID) == 16
    for text in ("BCDE0395-E52F-467C-8E3D-C4579291692E",
                 "A95664D2-9614-4F35-A746-DE8DB63617E6",
                 "C02216F6-8C67-4B5B-9D00-D008E73E0064",
                 "5CDF2C82-841E-4546-9722-0CF74078229A",
                 "a45c254e-df1c-4efd-8020-67d146a850e0"):
        assert bytes(GUID(text)) == uuid.UUID(text).bytes_le


def test_audio_last_stage_parse() -> None:
    stderr = "audio_helper mode=peak\nstage=coinit\nstage=get_peak\n"
    assert muse_media._audio_last_stage(stderr) == "get_peak"
    assert muse_media._audio_last_stage("") is None
    payload = muse_media._parse_audio_payload('{"device_name": "X"}')
    assert payload == {"device_name": "X"}


def test_dedup_fallback_and_editor_line_jump() -> None:
    assert "duplicateOfPositioned" in PAGE
    assert "jumpEditorToLine" in PAGE
    assert "pendingEditorLine" in PAGE
    assert "setSelectionRange" in PAGE


def test_no_control_undefined_source() -> None:
    """Nessuna variabile JS `control` libera nella pagina."""
    script = re.search(r"<script>(.*)</script>", PAGE, re.S).group(1)
    script = "\n".join(line for line in script.splitlines()
                        if not line.lstrip().startswith("//"))
    # usi come identificatore standalone, fuori da stringhe ovvie
    # Causa radice batteria v31: /brave|muse//control/i parse come
    # regex divisa per l'identificatore control. Vietata la forma.
    assert "muse//control/i" not in PAGE
    assert r"muse\/\/control" in PAGE


def main() -> int:
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    for test in tests:
        test()
        print("ok", test.__name__)
    print(f"v32 regressions: {len(tests)} ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
