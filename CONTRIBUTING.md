# Contributing

Python 3.12 is the tested version. No third-party runtime dependency is
required; Pillow, ffmpeg and ImageMagick are optional media backends.

Repository layout is described in [README.md](README.md#repository-layout)
and [docs/STRUCTURE.md](docs/STRUCTURE.md).

Before submitting a change, run the local gate:

```bash
python3 tools/gate_local.py
```

It compiles the sources, parses every generated PowerShell payload with
a real PowerShell parser, checks the page JavaScript and runs the full
test suite file by file. See [docs/GATE-WINDOWS.md](docs/GATE-WINDOWS.md).

Windows-specific behaviour (UI Automation, DXGI, WASAPI, taskbar and
Start) also needs a real Windows check via the self-test; fixture tests
and the Windows smoke test do not prove those paths on user hardware.

Guidelines:

- Keep changes focused and add a regression test for every bug fix.
- Every new action or field goes through the shared contract
  (`src/muse_contract.py`): schema, dispatch test and page handling.
- Every Windows action declares how its effect is verified; never
  report success that was not observed.
- Never commit `runtime/`, tokens, audit logs, screenshots of a real
  desktop or personal paths.

By contributing, you agree that your contributions are licensed
under the Apache License, Version 2.0 (see [LICENSE](LICENSE)).
