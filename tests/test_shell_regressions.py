#!/usr/bin/env python3
"""Regressioni shell/stream + problemi similari."""
from __future__ import annotations

import base64
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent import Config, LocalAgent  # noqa: E402
import muse_capture as cap  # noqa: E402
import muse_uia as uia  # noqa: E402
from muse_workspace import Workspace  # noqa: E402


def main() -> int:
    # UIA: script su file, comando corto (WinError 206 regression)
    script = uia.build_worker_script()
    assert len(base64.b64encode(script.encode("utf-16le"))) > 32767
    command = uia._powershell_command("powershell.exe", script)
    assert "-EncodedCommand" not in command and "-File" in command
    assert sum(len(part) for part in command) < 1000
    assert Path(command[-1]).is_file()

    # DXGI vtable DeviceContext corretti
    assert cap.VTABLE["context_map"] == 14
    assert cap.VTABLE["context_unmap"] == 15
    assert cap.VTABLE["context_copy_resource"] == 47  # 45=RSSetScissorRects (access violation v24)

    # Nessun EncodedCommand residuo nei moduli
    for name in ["agent.py", *[p.name for p in sorted((ROOT / "src").glob("muse_*.py"))]]:
        source = (ROOT / "src" / name).read_text(encoding="utf-8")
        assert '"-EncodedCommand", encoded' not in source, name
        assert '"-EncodedCommand",\n' not in source or name == "agent.py" and False, name

    page = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
    for needle in ("renderChips", "wsAppQuery", "streamPaused",
                   "captureEngine", "workspaceBottom", "job_probe",
                   "setCompact", "totale_app"):
        assert needle in page, needle
    assert "items.slice(start, start + 12)" in page  # chip paginati

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "project"
        root.mkdir()
        (root / "a.txt").write_text("ciao", encoding="utf-8")
        agent = LocalAgent(Config(
            roots=[root], runtime_dir=Path(tmp) / "runtime",
            token="x" * 40, enable_write=True, enable_scripts=True,
            enable_clipboard=True))

        # dispatch raise_taskbar esiste (non-Windows: dichiarato)
        result = agent.perform({"action": "raise_taskbar"})["result"]
        assert result["taskbar"] in {"not_windows", "raised"}

        # catalogo app: varianti stesso nome conservate, totale dichiarato
        agent.desktop_files = lambda: [  # type: ignore[method-assign]
            {"name": "Editor.lnk", "path": r"C:\A\Editor.lnk"},
            {"name": "Editor.lnk", "path": r"D:\B\Editor.lnk"},
            {"name": "Editor.lnk", "path": r"C:\A\Editor.lnk"},
            {"name": "Altra.lnk", "path": r"C:\A\Altra.lnk"},
        ]
        catalog = agent.app_catalog(refresh=True)
        assert catalog["total"] == 3, catalog
        assert catalog["truncated"] is False
        assert len([a for a in catalog["apps"] if a["name"] == "Editor"]) == 2
        assert catalog["sources"]["desktop"] == 3

        # clipboard senza newline aggiunto (fallback locale)
        agent.clipboard("set", "testo esatto")
        assert agent.clipboard("get")["clipboard"] == "testo esatto"

        # job_probe cancellabile
        started = agent.start_job("job_probe", str(root))
        assert started["running"] is True
        time.sleep(0.4)
        status = agent.job_status(started["job_id"])
        assert status["running"] is True, status
        cancelled = agent.cancel_job(started["job_id"])
        assert cancelled["cancelled"] is True, cancelled

        # export social: percorso dichiarato, anti-overwrite
        exported = agent.media_action({
            "action": "media_action", "media_action": "social_export",
            "preset": "instagram_story", "fit": "contain"})
        saved = Path(exported["saved_path"])
        assert saved.is_file() and exported["overwritten"] is False
        again = agent.media_action({
            "action": "media_action", "media_action": "social_export",
            "preset": "instagram_story", "fit": "contain",
            "save_path": str(saved)})
        assert Path(again["saved_path"]) != saved
        assert again["overwritten"] is False

        # snapshot/search root assoluta, non '.'
        ws = Workspace([root])
        snap = ws.snapshot(".")
        assert snap["path"] == str(root.resolve()), snap["path"]
        found = ws.search("ciao", ".")
        assert found["root"] == str(root.resolve())
        assert found["total_matches"] >= 1

        # list_dir totale dichiarato
        listing = agent.list_dir(str(root))
        assert listing["total"] >= 1 and listing["truncated"] is False

    print("test_shell_regressions: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
