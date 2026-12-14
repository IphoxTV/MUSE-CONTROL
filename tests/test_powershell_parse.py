"""Gate parser PowerShell locale (v46, niente GitHub Actions).

Causa v45: parentesi chiusa in eccesso alla riga 1488 del worker
embedded -> ParserError -> UIA 0/0. Il gate ora:
1. dumpa i payload ESATTI generati a runtime (tools/dump_ps_payloads.py,
   percorsi reali con subprocess mockato, registro centrale);
2. li parsa con un parser PowerShell vero (pwsh locale
   ~/workspace/tools/powershell-*/pwsh, $MUSE_PWSH, pwsh nel PATH, o
   powershell.exe 5.1 su Windows) via Parser::ParseFile, senza eseguire;
3. scanner bilanciamento parentesi/quadre/graffe consapevole di
   stringhe/commenti/here-string, che gira ovunque anche senza pwsh;
4. regex interpolazioni pericolose ($var:) su payload e .ps1 spediti.
"""
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
BAD = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*):(?![A-Za-z0-9_])")
SCOPED = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*):([A-Za-z_][A-Za-z0-9_]*)")
ALLOWED = {"script", "env", "global", "local", "private", "using"}


def find_parser() -> str | None:
    env = os.environ.get("MUSE_PWSH", "").strip()
    if env and pathlib.Path(env).is_file():
        return env
    tools = ROOT.parent / "tools"
    for candidate in sorted(tools.glob("powershell-*/pwsh"),
                            reverse=True):
        if candidate.is_file():
            return str(candidate)
    for name in ("pwsh", "powershell.exe", "powershell"):
        found = shutil.which(name)
        if found:
            return found
    return None


def dump_payloads(folder: pathlib.Path) -> list[pathlib.Path]:
    done = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "dump_ps_payloads.py"),
         "--out", str(folder)],
        capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=180, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    files = sorted(folder.glob("*.ps1"))
    assert len(files) >= 14, [f.name for f in files]
    assert any(f.stat().st_size > 100_000 for f in files), \
        "worker UIA assente dal dump runtime"
    return files


def balance_errors(text: str) -> list[str]:
    """Bilanciamento () [] {} fuori da stringhe/commenti PS.

    State machine con contesti: code/single/double/here/block/line.
    $( dentro stringa doppia apre subexpression e alla ) corrispondente
    si torna in stringa. @{} hashtable e @() array sono codice normale.
    """
    errors=[]; stack=[]; pairs={")":"(","]":"[","}":"{"}
    i,line,n=0,1,len(text); mode="code"; here_closer=""
    while i<n:
        ch=text[i]
        if ch=="\n": line+=1
        if mode=="line":
            if ch=="\n": mode="code"
            i+=1; continue
        if mode=="block":
            if text.startswith("#>",i): mode="code"; i+=2; continue
            i+=1; continue
        if mode in ("here-single","here-double"):
            closer="'@" if mode=="here-single" else '"@'
            if (i==0 or text[i-1]=="\n") and text.startswith(closer,i):
                mode="code"; i+=2; continue
            i+=1; continue
        if mode=="single":
            if ch=="'":
                if i+1<n and text[i+1]=="'": i+=2; continue
                mode="code"
            i+=1; continue
        if mode=="double":
            if ch=="`": i+=2; continue
            if text.startswith("$(",i):
                stack.append(("$(",line)); mode="code"; i+=2; continue
            if ch=='"': mode="code"
            i+=1; continue
        # code
        if text.startswith("<#",i): mode="block"; i+=2; continue
        if ch=="#" and (i==0 or text[i-1] in " \t\r\n;|&("):
            mode="line"; i+=1; continue
        if text.startswith('@"',i) and (i+2>=n or text[i+2] in "\r\n"):
            mode="here-double"; i+=2; continue
        if text.startswith("@'",i) and (i+2>=n or text[i+2] in "\r\n"):
            mode="here-single"; i+=2; continue
        if ch=="'": mode="single"; i+=1; continue
        if ch=='"': mode="double"; i+=1; continue
        if ch=="`": i+=2; continue
        if ch in "([{": stack.append((ch,line))
        elif ch in ")]}":
            if stack and stack[-1][0]=="$(" and ch==")":
                stack.pop(); mode="double"
            elif not stack or stack[-1][0]!=pairs[ch]:
                errors.append(f"riga {line}: '{ch}' senza apertura corrispondente")
                if stack: stack.pop()
            else: stack.pop()
        i+=1
    if mode not in ("code","line"):
        errors.append(f"riga {line}: contesto {mode} non chiuso")
    for opener,open_line in stack:
        errors.append(f"riga {open_line}: '{opener}' mai chiuso")
    return errors

def test_balance_scanner_catches_v45_bug():
    bad = "if ($a -or ($b -and (([string]$x) -match 'y')))) { }"
    assert balance_errors(bad), "scanner cieco sulla parentesi v45"
    good = "if ($a -or ($b -and (([string]$x) -match 'y'))) { }"
    assert not balance_errors(good), balance_errors(good)


def test_runtime_payloads_parse():
    with tempfile.TemporaryDirectory() as tmp:
        files = dump_payloads(pathlib.Path(tmp))
        offenders = []
        for path in files:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
            for err in balance_errors(text):
                offenders.append(f"{path.name}: {err}")
            for match in BAD.finditer(text):
                offenders.append(f"{path.name}: interpolazione {match.group(0)}")
            for match in SCOPED.finditer(text):
                if match.group(1) not in ALLOWED:
                    offenders.append(f"{path.name}: scoped {match.group(0)}")
        assert not offenders, offenders[:20]
        parser = find_parser()
        if parser is None:
            print("skip parser vero: pwsh/powershell assenti "
                  "(bilanciamento+regex eseguiti)")
            return
        manifest = pathlib.Path(tmp) / "manifest.txt"
        manifest.write_text("\n".join(str(f) for f in files),
                            encoding="utf-8")
        script = (
            "param([string]$Manifest) $fail=0; "
            "foreach($path in Get-Content -LiteralPath $Manifest){"
            "$tokens=$null; $errors=$null; "
            "[void][System.Management.Automation.Language.Parser]::"
            "ParseFile($path,[ref]$tokens,[ref]$errors); "
            "foreach($e in @($errors)){$fail++; Write-Host "
            "(\"{0}:{1}:{2} {3} [{4}]\" -f $path,"
            "$e.Extent.StartLineNumber,$e.Extent.StartColumnNumber,"
            "$e.Message,$e.ErrorId)}}; "
            "Write-Host \"parse-errors=$fail\"; "
            "exit ([int]($fail -gt 0))")
        script_path = pathlib.Path(tmp) / "parse-manifest.ps1"
        script_path.write_text(script, encoding="utf-8-sig")
        done = subprocess.run(
            [parser, "-NoProfile", "-File", str(script_path),
             "-Manifest", str(manifest)],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=180, check=False)
        assert done.returncode == 0, done.stdout + done.stderr
        print(f"parser vero ok ({parser}): {len(files)} payload runtime")


if __name__ == "__main__":
    test_balance_scanner_catches_v45_bug()
    test_runtime_payloads_parse()
    print("test_powershell_parse: OK")
