#!/usr/bin/env python3
"""Dump esatto dei payload PowerShell generati a runtime (gate v71).

Non estrae costanti via AST: esercita i percorsi reali di generazione
(frame worker/one-shot, semantic invoke/pattern, delete, lnk, StartApps,
clipboard, WGC probe, media drawing, audio, worker UIA) con
subprocess mockato e platform forzata a Windows dove serve. Ogni
payload passa dal registro centrale (muse_ps_registry) e viene scritto
byte-esatto in --out con manifest.jsonl (nome, sorgente, sha256, righe).
Il gate CI parsa poi ogni file con Windows PowerShell 5.1.

Uso: python tests/dump_ps_payloads.py --out DIR
Exit != 0 se manca un payload atteso: un percorso di generazione nuovo
non registrato deve rompere il gate, non passare in silenzio.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import pathlib
import subprocess
import sys
import tempfile
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

EXPECTED = {
    "uia-worker", "frame-worker", "semantic-invoke", "semantic-pattern",
    "delete", "lnk-targets", "start-apps", "clipboard-clear",
    "clipboard-set", "clipboard-get", "wgc-probe", "media-drawing",
    "audio-meter", "start-windows",
}


def _completed(stdout: str = "", returncode: int = 0):
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr="")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    out = pathlib.Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    os.environ["MUSE_CONTROL_PS_DUMP_DIR"] = str(out)

    import agent as agent_mod
    import muse_agent_apps as apps_mod
    import muse_agent_files as files_mod
    import muse_agent_project as project_mod
    import muse_agent_semantic as semantic_mod
    import muse_media as media_mod
    import muse_uia as uia_mod
    from muse_ps_registry import (clear_recorded_payloads,
                                  record_powershell_payload,
                                  recorded_payloads)

    clear_recorded_payloads()
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="muse-ps-dump-"))
    config = agent_mod.Config(
        roots=[tmp], runtime_dir=tmp / "runtime", token="dump-token-0123456789abcdef01234",
        enable_input=True, enable_write=True, enable_scripts=True,
        enable_clipboard=True)
    agent = agent_mod.LocalAgent(config)
    agent.uia_client = None  # forza fallback PowerShell semantico
    agent.capture_service = None  # forza WGC probe PowerShell

    def fake_run(command, **kwargs):
        joined = " ".join(str(part) for part in command)
        if "clipboard-get" in joined:
            return _completed(base64.b64encode(b"dump").decode())
        if "clipboard" in joined:
            return _completed("true")
        if "start-apps" in joined:
            return _completed("[]")
        if "lnk-targets" in joined:
            return _completed("{}")
        if "semantic-invoke" in joined:
            return _completed("invoke")
        if "semantic-pattern" in joined:
            return _completed("set-value")
        if "wgc-probe" in joined:
            return _completed("no")
        return _completed("{}")

    class FakePopen:
        def __init__(self, *a, **k):
            self.stdout = None
            self.stderr = None
            self.stdin = None

        def poll(self):
            return 0

        def kill(self):
            pass

    win = mock.patch("platform.system", return_value="Windows")
    patches = [win]
    for mod in (agent_mod, apps_mod, files_mod, project_mod, semantic_mod):
        patches.append(mock.patch.object(mod.subprocess, "run", fake_run))
        patches.append(mock.patch.object(
            mod.platform, "system", return_value="Windows"))
    patches.append(mock.patch.object(agent_mod.subprocess, "Popen",
                                     FakePopen))
    for patcher in patches:
        patcher.start()
    errors: list[str] = []
    try:
        def attempt(label, fn):
            try:
                fn()
            except Exception as exc:  # payload registrato prima dell'esito
                errors.append(f"{label}: {type(exc).__name__}: {exc}")

        attempt("frame-worker", agent._start_windows_frame_worker)
        attempt("frame-oneshot",
                lambda: agent._capture_windows_frame_oneshot("1"))
        attempt("wgc-probe", agent.capture_capabilities)
        attempt("semantic-invoke", lambda: agent._semantic_invoke_once(
            "Start", "Button", "StartButton", "", 0))
        attempt("semantic-pattern", lambda: agent._semantic_pattern_action(
            "Cerca", "Edit", "searchBox", "", 0,
            mode="set_value", text="testo"))
        victim = tmp / "victim.txt"
        victim.write_text("x", encoding="utf-8")
        attempt("delete", lambda: agent.delete_file(str(victim)))
        attempt("lnk-targets", lambda: agent._resolve_lnk_targets(
            [{"path": str(tmp / "app.lnk")}]))
        attempt("start-apps", lambda: agent.app_catalog(refresh=True))
        for op in ("clear", "get"):
            attempt(f"clipboard-{op}", lambda op=op: agent.clipboard(op))
        attempt("clipboard-set",
                lambda: agent.clipboard("set", "dump"))
    finally:
        for patcher in reversed(patches):
            patcher.stop()

    # Payload generati da builder/costanti runtime degli altri moduli:
    # stessi oggetti stringa che il processo consegna a PowerShell.
    uia_mod._script_file(uia_mod.build_worker_script())
    media_mod._temp_script_file(
        "media-drawing", media_mod._WINDOWS_DRAWING_SCRIPT, ".ps1")
    record_powershell_payload(media_mod._AUDIO_SCRIPT, "audio-meter",
                              "muse_media")
    record_powershell_payload(
        (ROOT / "tools" / "start-windows.ps1").read_text(encoding="utf-8-sig"),
        "start-windows", "start-windows.ps1")

    records = recorded_payloads()
    names = {record["name"] for record in records}
    missing = sorted(EXPECTED - names)
    summary = {
        "payloads": sorted(records, key=lambda r: r["name"]),
        "missing": missing,
        "generation_errors": errors,
    }
    (out / "dump-summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    for record in summary["payloads"]:
        print(f"{record['name']}: {record['lines']} righe "
              f"sha256={record['sha256'][:16]} {record['file']}")
    if missing:
        print(f"PAYLOAD MANCANTI: {missing}", file=sys.stderr)
        return 1
    print(f"dump ok: {len(records)} payload runtime in {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
