#!/usr/bin/env python3
"""Local gate MUSE//CONTROL v72 (no GitHub Actions).

Runtime-generated PowerShell payload dump + real local pwsh parser
(or powershell.exe 5.1 on Windows) + full per-file suite + compile
+ page JS check + clean release zip check (no runtime/token/log/
report/personal residue). JSON report, exit code = gate.
Usage: python tools/gate_local.py [--skip-suite] [--report PATH]
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


def find_parser() -> str | None:
    env = os.environ.get("MUSE_PWSH", "")
    if env and pathlib.Path(env).is_file():
        return env
    for cand in sorted((ROOT.parent / "tools").glob("powershell-*/pwsh")):
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    for name in ("pwsh", "powershell.exe", "powershell"):
        found = shutil.which(name)
        if found:
            return found
    return None


def run(cmd, timeout=900, cwd=ROOT, env=None):
    started = time.time()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              cwd=str(cwd), timeout=timeout, env=env)
        return {"cmd": [str(c) for c in cmd], "exit": proc.returncode,
                "seconds": round(time.time() - started, 2),
                "stdout_tail": proc.stdout[-6000:],
                "stderr_tail": proc.stderr[-6000:]}
    except Exception as exc:
        return {"cmd": [str(c) for c in cmd], "exit": 1,
                "seconds": round(time.time() - started, 2),
                "stdout_tail": "", "stderr_tail": "",
                "error": repr(exc)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-suite", action="store_true")
    parser.add_argument("--report", default="")
    args = parser.parse_args(argv)
    steps = []
    ok = True
    report_path = pathlib.Path(args.report) if args.report else (
        ROOT / "runtime" / "gate-latest.json")

    def write_report(status="running"):
        report = {"ok": ok if status != "running" else None,
                  "status": status, "root": str(ROOT), "steps": steps,
                  "started_at": started_at,
                  "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                  "finished_at": (time.strftime("%Y-%m-%dT%H:%M:%S")
                                  if status != "running" else None)}
        try:
            report_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = report_path.with_suffix(report_path.suffix + ".tmp")
            tmp.write_text(json.dumps(
                report, indent=2, ensure_ascii=False, default=str),
                encoding="utf-8")
            os.replace(tmp, report_path)
        except Exception as exc:
            print(f"WARNING gate report: {exc!r}", file=sys.stderr)

    started_at = time.strftime("%Y-%m-%dT%H:%M:%S")
    print("Gate report:", report_path, flush=True)
    write_report()

    def step(name, result):
        nonlocal ok
        result = {"name": name, **result}
        steps.append(result)
        if result.get("exit", 1) != 0:
            ok = False
        print(f"[{'OK' if result.get('exit') == 0 else 'FAIL'}] {name} "
              f"({result.get('seconds', 0)}s)", flush=True)
        if result.get("exit", 1) != 0:
            print(str(result.get("stdout_tail", ""))[-2000:])
            print(str(result.get("stderr_tail", ""))[-2000:],
                  file=sys.stderr)
        write_report()
        return result

    # 1. Compile sorgenti
    step("compile", run([sys.executable, "-m", "py_compile",
                         *sorted(str(p) for p in SRC.glob("*.py")),
                         *sorted(str(p) for p in (ROOT / "tools").glob("*.py")),
                         *sorted(str(p) for p in (ROOT / "release").glob("*.py"))],
                        timeout=120))
    # 2. Dump payload runtime + parser vero
    with tempfile.TemporaryDirectory(prefix="muse-ps-dump-") as tmp:
        env = dict(os.environ, MUSE_CONTROL_PS_DUMP_DIR=tmp)
        step("dump-payload", run(
            [sys.executable, str(ROOT / "tools" / "dump_ps_payloads.py"), "--out", tmp],
            timeout=180, env=env))
        payloads = sorted(pathlib.Path(tmp).glob("*.ps1"))
        worker = [p for p in payloads if p.name.startswith("uia-worker")]
        steps.append({"name": "payload-count", "exit":
                      0 if len(payloads) >= 14 and worker
                      and worker[0].stat().st_size > 100_000 else 1,
                      "seconds": 0, "count": len(payloads),
                      "files": [p.name for p in payloads]})
        if steps[-1]["exit"]:
            ok = False
        print(f"[{'OK' if not steps[-1]['exit'] else 'FAIL'}] "
              f"payload-count ({len(payloads)} payloads)")
        write_report()
        pwsh = find_parser()
        if pwsh is None:
            steps.append({"name": "parser-powershell", "exit": 1,
                          "seconds": 0,
                          "error": "no pwsh/powershell found: "
                                   "parser gate NOT executed"})
            ok = False
            print("[FAIL] parser-powershell: no parser found")
            write_report()
        else:
            script = (
                "$errs=0; Get-ChildItem -LiteralPath '" + tmp + "' "
                "-Filter *.ps1 | ForEach-Object { $t=$null; $e=$null; "
                "[void][System.Management.Automation.Language.Parser]::"
                "ParseFile($_.FullName,[ref]$t,[ref]$e); "
                "if($e){$errs+=$e.Count; $e | ForEach-Object { "
                "Write-Output ($_.Extent.File + ':' + "
                "$_.Extent.StartLineNumber + ' ' + $_.Message) }} }; "
                "Write-Output ('parse-errors=' + $errs); "
                "if($errs){exit 1}")
            step(f"parser-powershell ({pwsh})",
                 run([pwsh, "-NoProfile", "-Command", script], timeout=300))
    # 3. JS pagina
    node = shutil.which("node")
    if node:
        page = (SRC / "page.html").read_text(encoding="utf-8")
        scripts = re.findall(r"<script>(.*?)</script>", page, re.S)
        with tempfile.TemporaryDirectory() as tmp:
            js = pathlib.Path(tmp) / "page.js"
            js.write_text("\n".join(scripts), encoding="utf-8")
            step("js-check", run([node, "--check", str(js)], timeout=60))
    else:
        steps.append({"name": "js-check", "exit": 0, "seconds": 0,
                      "skipped": "node missing"})
        print("[SKIP] js-check: node missing")
        write_report()
    # 4. Clean release zip: allowlist only, no runtime/token/log/
    # report/personal residue (make_release.collect enforces it).
    with tempfile.TemporaryDirectory(prefix="muse-release-") as tmp:
        result = run([sys.executable,
                      str(ROOT / "release" / "make_release.py"), tmp],
                     timeout=180)
        zips = sorted(pathlib.Path(tmp).glob("*.zip"))
        bad = []
        if zips:
            with zipfile.ZipFile(zips[0]) as zf:
                names = zf.namelist()
            bad = [n for n in names if "/runtime/" in n
                   or "__pycache__" in n or n.endswith(
                       ("/token.txt", "/audit.jsonl", ".log", ".pyc"))]
            result["zip_entries"] = len(names)
            result["zip_bad_entries"] = bad
        if bad or not zips:
            result["exit"] = 1
        step("release-clean", result)
    # 5. Full per-file suite (as in the Windows self-test)
    if not args.skip_suite:
        for test in sorted((ROOT / "tests").glob("test_*.py")):
            step(f"suite {test.name}",
                 run([sys.executable, str(test)], timeout=600))
    write_report("pass" if ok else "fail")
    print("GATE", "OK" if ok else "FAIL",
          f"({sum(1 for s in steps if s.get('exit') == 0)}/{len(steps)} steps)",
          "report:", report_path)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
