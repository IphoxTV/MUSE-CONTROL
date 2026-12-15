#!/usr/bin/env python3
"""Self-test Windows automatico MUSE//CONTROL (backend v81).

One-click (default, anche da tools/SELFTEST.bat e dal task ONLOGON):
modo ``quick``/audit — pochi secondi, nessun input fisico/semantico,
nessuna app aperta, nessuna scrittura fuori dalla cartella report
(report.json/html/txt leggibili anche in caso di fail/crash: mai piu'
"nessun report trovato" perche' la batteria pesante non era partita).
Verifica piattaforma, cattura DXGI con evidenza di freschezza
(statico verificato != stale), audio WASAPI con metadata nominati e
monitor. ``--full`` conserva la batteria pesante storica (suite
completa, agente loopback, UIA, Notepad/Explorer temp).

Report in %LOCALAPPDATA%\\MUSE-CONTROL-selftest\\latest\\ senza
scheda browser. Sicurezza quick: sola lettura + frame in memoria
(nessuno screenshot su disco); full: solo temp propri, input fisico
mai armato, screenshot artifact locale mai pubblicato.
"""
from __future__ import annotations

import html
import json
import os
import pathlib
import re
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))


def _app_version() -> str:
    try:
        text = (ROOT / "src" / "muse_agent_common.py").read_text(
            encoding="utf-8", errors="ignore")
        match = re.search(r'APP_VERSION = "([^"]+)"', text)
        return match.group(1) if match else "sconosciuta"
    except Exception:
        return "sconosciuta"


def report_dir() -> pathlib.Path:
    """Prima cartella scrivibile: override, LOCALAPPDATA, TEMP,
    progetto. Il report nasce qui prima di ogni step rischioso."""
    candidates = []
    override = os.environ.get("MUSE_SELFTEST_REPORT_DIR")
    if override:
        candidates.append(pathlib.Path(override))
    for base in (os.environ.get("LOCALAPPDATA"), os.environ.get("TEMP"),
                 tempfile.gettempdir()):
        if base:
            candidates.append(
                pathlib.Path(base) / "MUSE-CONTROL-selftest" / "latest")
    candidates.append(ROOT / "selftest-report" / "latest")
    for path in candidates:
        try:
            path.mkdir(parents=True, exist_ok=True)
            probe = path / ".write-probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return path
        except Exception:
            continue
    raise RuntimeError("nessuna cartella report self-test scrivibile")


def _kill_tree(proc) -> bool:
    if proc.poll() is not None:
        return True
    if platform.system() == "Windows":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True, timeout=15, check=False)
        except Exception:
            pass
    else:
        try:
            os.killpg(os.getpgid(proc.pid), 9)
        except Exception:
            pass
    if proc.poll() is None:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=10)
    except Exception:
        pass
    return proc.poll() is not None


def run(cmd, timeout=600, cwd=ROOT, env=None):
    started = time.time()
    proc = None
    try:
        popen_kwargs = {}
        if platform.system() == "Windows":
            popen_kwargs["creationflags"] = \
                subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, cwd=str(cwd), env=env, **popen_kwargs)
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
            return {"cmd": [str(c) for c in cmd],
                    "exit": proc.returncode,
                    "seconds": round(time.time() - started, 2),
                    "timed_out": False,
                    "process_terminated": proc.poll() is not None,
                    "stdout_tail": (stdout or "")[-8000:],
                    "stderr_tail": (stderr or "")[-8000:]}
        except subprocess.TimeoutExpired:
            terminated = _kill_tree(proc)
            try:
                stdout, stderr = proc.communicate(timeout=10)
            except Exception:
                stdout, stderr = "", ""
            return {"cmd": [str(c) for c in cmd], "exit": 1,
                    "seconds": round(time.time() - started, 2),
                    "timed_out": True, "timeout_seconds": timeout,
                    "process_terminated": terminated,
                    "error": f"timeout dopo {timeout} secondi, albero "
                             f"{'terminato e verificato' if terminated else 'NON verificato terminato'}",
                    "stdout_tail": (stdout or "")[-8000:],
                    "stderr_tail": (stderr or "")[-8000:]}
    except Exception as exc:
        return {"cmd": [str(c) for c in cmd], "exit": 1,
                "seconds": round(time.time() - started, 2),
                "timed_out": False,
                "process_terminated": bool(
                    proc is None or proc.poll() is not None),
                "error": repr(exc)}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _run_quick(out: pathlib.Path, state: dict, step, begin=None) -> int:
    """Audit one-click: sola lettura, niente input, niente app aperte,
    scritture solo nella cartella report (gestita da main/step)."""
    if begin is None:
        def begin(name):
            return None
    windows = platform.system() == "Windows"
    state["safety"] = {
        "input": False, "apps_opened": False,
        "writes": "solo cartella report (json/html/txt)",
        "screenshot_on_disk": False}
    begin("piattaforma")
    step("piattaforma", {
        "exit": 0 if windows else 1,
        "detail": f"sistema={platform.system()} "
                  f"python={sys.version.split()[0]}",
        "error": "" if windows else
                 "self-test quick richiede Windows per DXGI/WASAPI"})
    # Cattura: due frame ravvicinati; il secondo su desktop fermo e'
    # cached statico riverificato (evidenza), non stale. Passa se
    # nessun frame e' stale_unverified.
    begin("capture-frame")
    try:
        import muse_capture
        service = muse_capture.CaptureService()
        try:
            frames = []
            for _ in range(2):
                result = service.capture(monitor="1")
                info = result.info
                frames.append({
                    "bytes": len(result.jpeg),
                    "engine": info.get("capture_engine"),
                    "frame_cached": info.get("frame_cached"),
                    "frame_age_ms": info.get("frame_age_ms"),
                    "frame_freshness": info.get("frame_freshness"),
                    "content_static": info.get("content_static"),
                    "cache_revalidated": info.get("cache_revalidated"),
                    "static_verified": info.get("static_verified"),
                    "content_stale": info.get("content_stale"),
                    "freshness_evidence": info.get(
                        "freshness_evidence"),
                    "fps": info.get("fps")})
                time.sleep(0.2)
        finally:
            service.close()
        stale = [f for f in frames if f["content_stale"]]
        ok = bool(frames) and all(f["bytes"] > 0 for f in frames) \
            and not stale
        last = frames[-1]
        step("capture-frame", {
            "exit": 0 if ok else 1, "frames": frames,
            "detail": (f"{last['engine']} freshness="
                       f"{last['frame_freshness']} eta'="
                       f"{last['frame_age_ms']} ms evidenza="
                       f"{last['freshness_evidence']}"),
            "error": "" if ok else
                     "frame stale senza riverifica o vuoto"},
            required=windows)
    except Exception as exc:
        step("capture-frame", {
            "exit": 1, "error": repr(exc),
            "detail": "cattura non riuscita (dichiarata, peak/report "
                      "non inventati)"}, required=windows)
    # Audio WASAPI: metadata_ok con errori/warning nominati.
    begin("wasapi-audio")
    try:
        import muse_media
        reading = muse_media.AudioMeter(timeout=10.0).read(force=True)
        ok = bool(reading.get("available")
                  and reading.get("metadata_ok") is True)
        step("wasapi-audio", {
            "exit": 0 if ok else 1,
            "detail": (f"device={reading.get('device_name')} "
                       f"peak={reading.get('peak')} "
                       f"channels={reading.get('channels')} "
                       f"volume={reading.get('volume_percent')}% "
                       f"metadata_ok={reading.get('metadata_ok')}"),
            "metadata_errors": reading.get("metadata_errors") or [],
            "metadata_warnings": reading.get(
                "metadata_warnings") or [],
            "error": "" if ok else (
                reading.get("metadata_error_text")
                or reading.get("reason")
                or "WASAPI non disponibile/metadata incompleti")},
            required=windows)
    except Exception as exc:
        step("wasapi-audio", {"exit": 1, "error": repr(exc)},
             required=windows)
    # Monitor: sola lettura.
    begin("monitor")
    try:
        import muse_capture
        monitors = muse_capture.list_monitors()
        step("monitor", {
            "exit": 0 if monitors else 1,
            "detail": f"{len(monitors)} monitor: " + ", ".join(
                f"{m.number} {m.width}x{m.height}"
                for m in monitors),
            "error": "" if monitors else "nessun monitor rilevato"},
            required=False)
    except Exception as exc:
        step("monitor", {"exit": 1, "error": repr(exc)},
             required=False)
    return 0 if state.get("ok") else 1


def _run_full(out: pathlib.Path, state: dict, step, begin=None) -> int:
    if begin is None:
        def begin(name):
            return None

    if platform.system() != "Windows":
        step("piattaforma", {"exit": 1,
                             "error": "self-test richiede Windows"})
        return 1

    # 1. Parser PS 5.1 obbligatorio su payload runtime dumpati.
    with tempfile.TemporaryDirectory(prefix="muse-selftest-ps-") as tmp:
        env = dict(os.environ, MUSE_CONTROL_PS_DUMP_DIR=tmp)
        begin("dump-payload")
        step("dump-payload", run(
            [sys.executable, str(ROOT / "tools" / "dump_ps_payloads.py"), "--out", tmp],
            timeout=180, env=env))
        ps51 = shutil.which("powershell.exe") or "powershell.exe"
        script = (
            "$errs=0; Get-ChildItem -LiteralPath '" + tmp + "' "
            "-Filter *.ps1 | ForEach-Object { $t=$null; $e=$null; "
            "[void][System.Management.Automation.Language.Parser]::"
            "ParseFile($_.FullName,[ref]$t,[ref]$e); "
            "if($e){$errs+=$e.Count; $e | ForEach-Object { "
            "Write-Output ($_.Extent.File + ':' + "
            "$_.Extent.StartLineNumber + ' ' + $_.Message) }} }; "
            "Write-Output ('PSVersion=' + $PSVersionTable.PSVersion); "
            "Write-Output ('parse-errors=' + $errs); if($errs){exit 1}")
        begin("parser-ps51")
        step("parser-ps51", run(
            [ps51, "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-Command", script], timeout=300))
        try:
            shutil.copytree(tmp, out / "payloads", dirs_exist_ok=True)
            step("payloads-report", {"exit": 0})
        except Exception as exc:
            step("payloads-report", {"exit": 1, "error": repr(exc)},
                 required=False)

    # 2. Suite completa per-file.
    for test in sorted((ROOT / "tests").glob("test_*.py")):
        begin(f"suite {test.name}")
        step(f"suite {test.name}",
             run([sys.executable, str(test)], timeout=900))

    # 3. Smoke agente loopback + UIA PS/COM + Notepad/Explorer temp.
    begin("smoke-agent")
    port = free_port()
    token = "selftest-" + "x" * 32
    with tempfile.TemporaryDirectory(prefix="muse-selftest-") as tmp:
        tmp_path = pathlib.Path(tmp)
        runtime = tmp_path / "runtime"
        note = tmp_path / "selftest-notepad.txt"
        note.write_text("MUSE//CONTROL self-test\n", encoding="utf-8")
        try:
            agent = subprocess.Popen(
                [sys.executable, str(SRC / "agent.py"), "--port", str(port),
                 "--runtime-dir", str(runtime), "--root", str(tmp_path),
                 "--monitor", "1"],
                cwd=str(ROOT), stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True,
                env=dict(os.environ, MUSE_CONTROL_TOKEN=token))
        except Exception as exc:
            step("smoke-agent-start", {"exit": 1, "error": repr(exc)})
            return 0 if state.get("ok") else 1
        procs = []
        try:
            deadline = time.time() + 30
            status = None
            while time.time() < deadline:
                try:
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/status",
                        headers={"X-Muse-Control-Token": token})
                    with urllib.request.urlopen(req, timeout=3) as resp:
                        status = json.loads(resp.read().decode("utf-8"))
                    break
                except Exception:
                    time.sleep(0.5)
            step("smoke-agent-status",
                 {"exit": 0 if status else 1, "status": status})
            # UIA PowerShell ping/tree via worker reale.
            try:
                import muse_uia
                client = muse_uia.UIAClient(timeout_s=20)
                tree = client.tree(monitor="1") \
                    if hasattr(client, "tree") else {}
                elements = tree.get("elements") or []
                step("uia-powershell-tree",
                     {"exit": 0 if elements else 1,
                      "elements": len(elements),
                      "error": tree.get("error", "")})
            except Exception as exc:
                step("uia-powershell-tree",
                     {"exit": 1, "error": repr(exc)})
            # UIA COM ctypes: parità dichiarata, non default.
            try:
                import muse_uia_com
                com = muse_uia_com.UiaComClient(timeout_s=15)
                try:
                    ping = com.ping()
                    children = com.root_children(limit=50)
                    focused = com.focused_snapshot()
                finally:
                    com.close()
                step("uia-com-ctypes",
                     {"exit": 0 if ping.get("ok") else 1,
                      "root_children": len(children),
                      "focused_role": focused.get("role", "")},
                     required=False)
            except Exception as exc:
                step("uia-com-ctypes", {"exit": 1, "error": repr(exc)},
                     required=False)
            # Notepad/Explorer solo temp propri, chiusura per PID.
            for name, cmd in (
                    ("notepad-temp", ["notepad.exe", str(note)]),
                    ("explorer-temp", ["explorer.exe", str(tmp_path)])):
                try:
                    proc = subprocess.Popen(cmd)
                    procs.append(proc)
                    time.sleep(2)
                    step(name, {"exit": 0 if proc.poll() is None else 1,
                                "pid": proc.pid}, required=False)
                except Exception as exc:
                    step(name, {"exit": 1, "error": repr(exc)},
                         required=False)
            # Screenshot artifact locale da capture agent (mai pubblicato).
            try:
                import muse_capture
                service = muse_capture.CaptureService()
                frame = service.capture(monitor="1") \
                    if hasattr(service, "capture") else None
                data = getattr(frame, "jpeg", None) or \
                    (frame.get("jpeg") if isinstance(frame, dict) else None)
                if data:
                    (out / "screenshot.jpg").write_bytes(data)
                step("screenshot-artifact",
                     {"exit": 0 if data else 1,
                      "bytes": len(data) if data else 0},
                     required=False)
            except Exception as exc:
                step("screenshot-artifact",
                     {"exit": 1, "error": repr(exc)}, required=False)
        finally:
            for proc in procs:
                try:
                    proc.terminate()
                except Exception:
                    pass
            try:
                agent.terminate()
            except Exception:
                pass
            try:
                agent.wait(timeout=10)
            except Exception:
                try:
                    agent.kill()
                except Exception:
                    pass

    return 0 if state.get("ok") else 1


def _render_html(state: dict) -> str:
    rows = "".join(
        f"<tr><td>{'OK' if item.get('exit') == 0 else 'FAIL'}</td>"
        f"<td>{html.escape(str(item.get('name', '')))}</td>"
        f"<td>{html.escape(str(item.get('seconds', '')))}</td>"
        f"<td>{html.escape(str(item.get('detail', '')))} "
        f"{html.escape(str(item.get('error', '')))}</td></tr>"
        for item in state.get("steps", []))
    return (
        "<!doctype html><meta charset=utf-8>"
        "<title>MUSE//CONTROL self-test</title>"
        f"<h1>Self-test {html.escape(str(state.get('status', '')))}</h1>"
        f"<p>{html.escape(str(state.get('summary', '')))}</p>"
        f"<p>Versione {html.escape(str(state.get('app_version', '')))} · "
        f"avvio {html.escape(str(state.get('started_at', '')))} · "
        f"aggiornato {html.escape(str(state.get('updated_at', '')))} · "
        f"step corrente {html.escape(str(state.get('current_step') or '-'))} · "
        f"report {html.escape(str(state.get('report_dir', '')))}</p>"
        f"<table>{rows}</table>"
        + (f"<pre>{html.escape(str(state.get('traceback') or ''))}</pre>"
           if state.get("traceback") else ""))


def _render_txt(state: dict) -> str:
    lines = [
        f"MUSE//CONTROL self-test {state.get('status')}",
        str(state.get("summary") or ""),
        f"versione={state.get('app_version')} root={state.get('root')}",
        f"started_at={state.get('started_at')} "
        f"finished_at={state.get('finished_at')} "
        f"updated_at={state.get('updated_at')}",
        f"current_step={state.get('current_step')} "
        f"last_step={state.get('last_step')} "
        f"steps={state.get('steps_passed')}/"
        f"{state.get('steps_total')} OK, "
        f"{state.get('steps_failed')} FAIL",
        f"report_dir={state.get('report_dir')}",
        f"mode={state.get('mode')} safety={state.get('safety')}",
    ]
    for item in state.get("steps", []):
        lines.append(
            f"[{'OK' if item.get('exit') == 0 else 'FAIL'}] "
            f"{item.get('name')} {item.get('detail', '')} "
            f"{item.get('error', '')}".rstrip())
    if state.get("traceback"):
        lines.append(str(state["traceback"]))
    return "\n".join(lines) + "\n"


def _refresh_state(state: dict) -> None:
    steps = state.get("steps") or []
    passed = sum(1 for item in steps if item.get("exit") == 0)
    failed = sum(1 for item in steps if item.get("exit") != 0)
    status = str(state.get("status") or "running")
    state["steps_total"] = len(steps)
    state["steps_passed"] = passed
    state["steps_failed"] = failed
    state["failed_steps"] = [str(item.get("name")) for item in steps
                             if item.get("exit") != 0][:20]
    state["terminal"] = status in {
        "pass", "fail", "crash", "interrupted"}
    state["running"] = status == "running"
    state["summary"] = (
        f"Self-test {status}: {passed} OK, {failed} FAIL, "
        f"{len(steps)} step registrati"
        + (f", step corrente: {state.get('current_step')}"
           if status == "running" and state.get("current_step")
           else "")
        + f" · report {state.get('report_dir')}")


def _write_report(out: pathlib.Path, state: dict) -> bool:
    """Scrittura atomica incrementale; non solleva mai."""
    state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    state["heartbeat_at"] = time.time()
    _refresh_state(state)
    payloads = (
        ("report.json", json.dumps(
            state, indent=2, ensure_ascii=False, default=str)),
        ("report.html", _render_html(state)),
        ("report.txt", _render_txt(state)),
    )
    all_ok = True
    for name, payload in payloads:
        try:
            tmp = out / (name + ".tmp")
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, out / name)
        except Exception as exc:
            all_ok = False
            print(f"ATTENZIONE: impossibile scrivere {name}: {exc!r}",
                  file=sys.stderr, flush=True)
    return all_ok


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    args = list(sys.argv[1:] if argv is None else argv)
    mode = "quick"
    unknown = []
    for arg in args:
        if arg in ("--quick", "--audit"):
            mode = "quick"
        elif arg == "--full":
            mode = "full"
        elif arg in ("-h", "--help"):
            print("Uso: selftest_windows.py [--quick|--audit|--full] "
                  "(default --quick one-click senza input)")
            return 0
        else:
            unknown.append(arg)
    out = report_dir()
    state = {
        "status": "running", "ok": None, "mode": mode,
        "app_version": _app_version(),
        "root": str(ROOT), "python_executable": sys.executable,
        "python": sys.version, "platform": platform.platform(),
        "pid": os.getpid(), "argv": sys.argv, "args": args,
        "report_dir": str(out),
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "finished_at": None, "error": None, "traceback": None,
        "steps": [], "current_step": None, "last_step": None,
        "terminal": False, "running": True,
        "report_html": str(out / "report.html"),
        "report_json": str(out / "report.json"),
        "report_txt": str(out / "report.txt"),
    }
    # Artefatti stale della run precedente mai spacciati per correnti.
    try:
        (out / "screenshot.jpg").unlink(missing_ok=True)
    except Exception:
        pass
    shutil.rmtree(out / "payloads", ignore_errors=True)
    print(f"Report self-test: {out / 'report.html'}", flush=True)
    _write_report(out, state)  # stub immediato: esiste anche su crash

    def begin(name):
        state["current_step"] = name
        state["current_step_started_at"] = \
            time.strftime("%Y-%m-%dT%H:%M:%S")
        print(f"[..] {name}", flush=True)
        _write_report(out, state)

    def step(name, result, required=True):
        item = {"name": name, "required": required, **result}
        state["steps"].append(item)
        state["last_step"] = name
        if state.get("current_step") == name:
            state["current_step"] = None
        passed = item.get("exit", 1) == 0
        if required and not passed:
            state["ok"] = False
        elif state.get("ok") is None:
            state["ok"] = True
        print(f"[{'OK' if passed else 'FAIL'}] {name}", flush=True)
        _write_report(out, state)
        return item

    code = 1
    try:
        if unknown:
            step("argv", {"exit": 1,
                          "error": f"argomenti sconosciuti: {unknown} "
                                   "(usa --quick o --full)"})
            code = 2
        elif mode == "full":
            code = _run_full(out, state, step, begin)
        else:
            code = _run_quick(out, state, step, begin)
        state["status"] = "pass" if code == 0 else "fail"
    except KeyboardInterrupt:
        state["status"], code = "interrupted", 130
        state["traceback"] = traceback.format_exc()
    except BaseException as exc:
        state["status"], code = "crash", 1
        state["error"] = repr(exc)
        state["traceback"] = traceback.format_exc()
        step("crash", {"exit": 1, "error": repr(exc)})
    finally:
        if state.get("ok") is None:
            state["ok"] = state.get("status") == "pass"
        if state.get("status") != "pass":
            state["ok"] = False
        state["current_step"] = None
        state["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        _write_report(out, state)
    print("SELFTEST", state["status"].upper(), "report:",
          out / "report.html", flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
