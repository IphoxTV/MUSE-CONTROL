#!/usr/bin/env python3
"""Reproducible MUSE//CONTROL packaging.

Explicit allowlist, versioned root folder inside the zip,
MANIFEST.sha256, and a hard refusal of runtime/__pycache__/token/
log/report files and of personal names, paths or secret-looking
strings in any packaged text file.
Usage: python release/make_release.py [output-folder]
"""
from __future__ import annotations

import hashlib
import os
import pathlib
import re
import sys
import tempfile
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from muse_agent_common import APP_VERSION  # noqa: E402

ALLOWLIST = [
    "START.bat", "README.md", "LICENSE", "SECURITY.md", "CONTRIBUTING.md",
    ".gitignore", ".gitattributes",
    "src/agent.py", "src/page.html", "src/muse_uia_worker.ps1",
    "docs/FOR-MUSE.md", "docs/STRUCTURE.md", "docs/ERRORS-WEB-MODE.md",
    "docs/GATE-WINDOWS.md", "docs/UIA-COM-EVALUATION.md",
    "docs/USAGE-AUDIT.md", "docs/COMMAND-AUDIT.md",
    "docs/RESEARCH-SIMILAR-PROJECTS.md",
    "docs/RESEARCH-VIRTUAL-MOUSE.md",
    "docs/RESEARCH-DIRECT-SHELL-DROPDOWN.md",
    "docs/RESEARCH-GITHUB-DIRECT-SHELL.md",
    "docs/RESEARCH-PEN-TOUCH-PROMOTION.md",
    "docs/RESEARCH-START-COMMAND.md",
    "assets/demo.gif", "assets/monitor.png", "assets/command-bar.png",
    "assets/physical-consent.png", "assets/macro.png",
    "assets/audit.png",
    "tools/start-windows.ps1", "tools/start-linux.sh",
    "tools/demo_desktop.py", "tools/dump_ps_payloads.py", "tools/bench_capture.py", "docs/PERFORMANCE.md",
    "tools/gate_local.py", "tools/selftest_windows.py",
    "tools/SELFTEST.bat", "tools/install_selftest.bat",
    "tools/uninstall_selftest.bat",
    "release/make_release.py",
    "tests/windows_smoke.py", "tests/e2e_local.py",
    "tests/fixtures/scan_replay.json",
    "tests/fixtures/scan_replay_stale_v47.json",
    "tests/fixtures/windows_sim.py",
]
FORBIDDEN_PARTS = {"runtime", "__pycache__", "dist", "exports"}
FORBIDDEN_NAMES = {"token.txt", "audit.jsonl", "gate-latest.json",
                   "demo-state.json", ".env"}
FORBIDDEN_SUFFIXES = {".pyc", ".log", ".zip", ".tmp"}
# Personal residue / secret shapes that must never ship. Synthetic
# test canaries and generic example paths (C:\\Users\\user, \\x,
# \\Public) are allowed; real names and credential shapes are not.
PERSONAL_PATTERNS = [
    re.compile(r"iph" + r"ox", re.I),
    re.compile(r"\bDar" + r"io\b|Sera" + r"fini", re.I),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"BEGIN [A-Z ]*PRIVATE KEY"),
    re.compile(r"(?i)(api[_-]?key|access[_-]?token|auth[_-]?token)"
               r"\s*[:=]\s*[\"'][^\"']{16,}[\"']"),
    re.compile(r"[A-Za-z]:\\Users\\"
               r"(?!(?:user|x|Public|Default)(?:\\|\"|\'|$)|\.\.\.)"
               r"[^\\\s\"']+", re.I),
    re.compile(r"/home/(?!user\b)[a-z][a-z0-9_-]*/"),
    re.compile(r"PER-" + r"MUSE|STRUT" + r"TURA|RICER" + r"CA-|"
               r"AUDIT-" + r"USO|UIA-COM-VALUTA" + r"ZIONE"),
]


def collect() -> list[pathlib.Path]:
    files: list[pathlib.Path] = []
    for pattern in ("src/muse_*.py", "tests/test_*.py"):
        files.extend(sorted(ROOT.glob(pattern)))
    for name in ALLOWLIST:
        path = ROOT / name
        if not path.is_file():
            raise SystemExit(f"Required file missing: {name}")
        files.append(path)
    if (ROOT / ".github").exists():
        raise SystemExit(".github present: no CI Actions, remove it")
    # Operational version gate: mismatch = no package.
    checks = {
        "src/page.html": [f"PAGE_VERSION = '{APP_VERSION}'",
                      f"MUSE//CONTROL {APP_VERSION}",
                      f"muse-control-monitor-{APP_VERSION}",
                      f"muse-editor-draft-{APP_VERSION}",
                      f"muse-control-onboarding-{APP_VERSION}"],
        "START.bat": [APP_VERSION],
        "tools/start-windows.ps1": [APP_VERSION],
        "README.md": ["# MUSE//CONTROL\n", f"Current release: {APP_VERSION}",
                      "assets/demo.gif"],
        "tests/e2e_local.py": [APP_VERSION],
        "tools/gate_local.py": [APP_VERSION],
        "tools/selftest_windows.py": [APP_VERSION],
        "tools/dump_ps_payloads.py": [APP_VERSION],
    }
    for name, needles in checks.items():
        text = (ROOT / name).read_text(encoding="utf-8", errors="ignore")
        for needle in needles:
            if needle not in text:
                raise SystemExit(f"Version gate: {needle!r} missing in {name}")
    contract = (ROOT / "src" / "muse_contract.py").read_text(encoding="utf-8")
    page = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
    m1 = re.search(r'CONTRACT_VERSION = "([^"]+)"', contract)
    m2 = re.search(r"CONTRACT_VERSION = '([^']+)'", page)
    if not m1 or not m2 or m1.group(1) != m2.group(1):
        raise SystemExit("Version gate: page/server CONTRACT_VERSION differ")
    unique = sorted({path.resolve() for path in files},
                    key=lambda p: p.relative_to(ROOT).as_posix())
    for path in unique:
        rel = path.relative_to(ROOT)
        if FORBIDDEN_PARTS & set(rel.parts):
            raise SystemExit(f"Forbidden in package: {rel}")
        if path.name in FORBIDDEN_NAMES or \
                path.suffix in FORBIDDEN_SUFFIXES:
            raise SystemExit(f"Forbidden in package: {rel}")
        if path.suffix in {".py", ".md", ".html", ".bat", ".ps1",
                           ".sh", ".yml", ".json"}:
            text = path.read_text(encoding="utf-8", errors="ignore")
            for pattern in PERSONAL_PATTERNS:
                if pattern.search(text):
                    raise SystemExit(
                        f"Personal/secret residue in {rel}: "
                        f"{pattern.pattern[:40]}")
            # The old Italian launcher name may only survive in the
            # two regression guards asserting its absence.
            if "AVV" + "IA" in text and rel.as_posix() not in {
                    "tests/test_v49_page.py",
                    "tests/test_v68_launch_cwd.py"}:
                raise SystemExit(f"Stale AVV" + f"IA reference in {rel}")
    return unique


def packaged_bytes(path: pathlib.Path) -> bytes:
    """Canonical package bytes: CRLF bat/ps1, LF text, binaries intact."""
    data = path.read_bytes()
    if path.suffix in {".bat", ".ps1"}:
        return data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    if path.suffix in {".py", ".md", ".html", ".sh", ".json"}:
        return data.replace(b"\r\n", b"\n")
    return data


def main(argv: list[str]) -> int:
    out_dir = pathlib.Path(argv[1]) if len(argv) > 1 else ROOT / "dist"
    out_dir.mkdir(parents=True, exist_ok=True)
    files = collect()
    folder = f"muse-control-{APP_VERSION}"
    manifest_lines = []
    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        digest = hashlib.sha256(packaged_bytes(path)).hexdigest()
        manifest_lines.append(f"{digest}  {rel}")
    manifest = ("\n".join(manifest_lines) + "\n").encode("utf-8")
    zip_path = out_dir / f"{folder}.zip"
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{folder}-", suffix=".zip.tmp", dir=str(out_dir))
    os.close(fd)
    tmp_path = pathlib.Path(tmp_name)
    def write_entry(zf, name, data):
        info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        info.create_system = 3
        info.create_version = 20
        info.extract_version = 20
        info.flag_bits = 0
        info.internal_attr = 0
        info.external_attr = 0o644 << 16
        zf.writestr(info, data, compresslevel=9)
    try:
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for path in files:
                rel = path.relative_to(ROOT).as_posix()
                write_entry(zf, f"{folder}/{rel}", packaged_bytes(path))
            write_entry(zf, f"{folder}/MANIFEST.sha256", manifest)
        os.replace(tmp_path, zip_path)
    finally:
        tmp_path.unlink(missing_ok=True)
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    print(f"{zip_path} ({len(files) + 1} entries, folder {folder}/)")
    print(f"SHA-256 {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
