#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from agent import AgentError, Config, LocalAgent
TOKEN = "test-token-that-is-long-enough-for-the-agent"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def request(port: int, path: str, payload=None, token: str | None = TOKEN):
    headers = {"X-Muse-Control-Action": "1"}
    if token:
        headers["X-Muse-Control-Token"] = token
    data = None
    method = "GET"
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
        method = "POST"
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()


def main() -> int:
    port = free_port()
    with tempfile.TemporaryDirectory() as tmp:
        allowed = Path(tmp) / "allowed"
        allowed.mkdir()
        (allowed / "hello.txt").write_text("ciao locale", encoding="utf-8")
        runtime = Path(tmp) / "runtime"
        env = dict(os.environ)
        env["MUSE_CONTROL_AGENT_TOKEN"] = TOKEN
        env.pop("DISPLAY", None)
        process = subprocess.Popen(
            [
                sys.executable,
                str(ROOT / "src" / "agent.py"),
                "--port",
                str(port),
                "--root",
                str(allowed),
                "--runtime-dir",
                str(runtime),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            env=env,
        )
        try:
            deadline = time.time() + 10
            while time.time() < deadline:
                try:
                    status, _, body = request(port, "/api/status")
                    if status == 200:
                        break
                except Exception:
                    time.sleep(0.1)
            else:
                raise AssertionError("agente non avviato")

            status_data = json.loads(body)
            assert status_data["input_enabled"] is False
            assert status_data["roots"] == [str(allowed.resolve())]

            status, _, _ = request(port, "/api/status", token=None)
            assert status == 401, status

            status, _, body = request(port, "/")
            assert status == 200, body
            page = body.decode("utf-8")
            assert 'id="stage"' in page and 'id="keys"' in page
            assert 'id="semantic"' in page and "/api/ui-tree" in page
            assert "Azioni strutturate" not in page
            assert "Editor codice" not in page
            # Capture must include layered windows (CaptureBlt) and draw the
            # hardware cursor into the frame, in worker and one-shot alike.
            agent_source = "\n".join(p.read_text(encoding="utf-8") for p in [*sorted((ROOT / "src").glob("muse_agent_*.py")), ROOT / "src" / "agent.py", ROOT / "src" / "muse_uia.py", ROOT / "src" / "muse_uia_worker.ps1"])
            assert agent_source.count("CaptureScreen($bounds.Left") == 2
            assert "0x00CC0020 | 0x40000000" in agent_source
            assert agent_source.count("DrawCursor($hdc") == 2
            assert agent_source.count("cursor_drawn=[bool]$cursorDrawn") == 2
            assert "cursor drawn in frame" in page
            assert "cursore non disegnato" not in page
            assert (ROOT / "src" / "page.html").exists()
            assert "pathActions" in page and "wsClipText" in page
            assert "Shell_SecondaryTrayWnd" in agent_source
            assert "Walk-Element $menu 0 'menu'" in agent_source
            assert "top menus" in agent_source
            assert "wgc_active" in agent_source

            status, _, body = request(port, "/api/screen-info?monitor=1")
            assert status == 200, body
            screen = json.loads(body)["screen"]
            assert screen["width"] > 0 and screen["monitor"] == "1"
            assert screen["format"] == "jpeg-stream"
            assert not (runtime / "screen.png").exists()

            # MJPEG stream: read only the first chunk, then disconnect.
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                sock.sendall(
                    (
                        "GET /api/stream.mjpg?monitor=1 HTTP/1.1\r\n"
                        f"Host: 127.0.0.1:{port}\r\n"
                        f"X-Muse-Control-Token: {TOKEN}\r\n\r\n"
                    ).encode("ascii")
                )
                chunk = b""
                while b"\xff\xd8" not in chunk and len(chunk) < 300000:
                    part = sock.recv(65536)
                    if not part:
                        break
                    chunk += part
            assert b"multipart/x-mixed-replace" in chunk
            assert b"image/jpeg" in chunk
            assert b"\xff\xd8" in chunk  # JPEG SOI marker
            assert not (runtime / "screen.png").exists()

            status, _, body = request(port, "/api/ui-tree")
            assert status == 200, body
            ui = json.loads(body)["ui"]
            assert "elements" in ui and "supported" in ui

            status, _, _ = request(port, "/api/screen-info?monitor=2")
            assert status == 400, status

            status, _, body = request(
                port,
                "/api/action",
                {"action": "list_dir", "path": str(allowed)},
            )
            assert status == 200, body
            assert json.loads(body)["result"]["entries"][0]["name"] == "hello.txt"

            status, _, body = request(
                port,
                "/api/action",
                {"action": "read_text", "path": str(allowed / "hello.txt")},
            )
            assert status == 200, body
            assert json.loads(body)["result"]["text"] == "ciao locale"

            status, _, _ = request(
                port,
                "/api/action",
                {"action": "read_text", "path": str(Path(tmp) / "outside.txt")},
            )
            assert status == 403, status

            click_payload = {
                "action": "click",
                "x": 10,
                "y": 10,
                "command_id": "test-click-0001",
                "client_id": "test-client-0001",
                "seq": 1,
            }
            # Non-delete commands have no identical-command loop guard.
            for _ in range(3):
                status, _, _ = request(port, "/api/action", click_payload)
                assert status == 403, status

            write_payload = {
                "action": "write_text",
                "path": str(allowed / "new.txt"),
                "text": "non deve scrivere",
            }
            for _ in range(3):
                status, _, _ = request(port, "/api/action", write_payload)
                assert status == 403, status
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "project"
        root.mkdir()
        agent = LocalAgent(
            Config(
                roots=[root],
                runtime_dir=Path(tmp) / "runtime",
                token=TOKEN,
                enable_write=True,
            )
        )
        target = root / "main.py"
        created = agent.write_text(str(target), "print('uno')\n")
        assert target.read_text(encoding="utf-8") == "print('uno')\n"
        replaced = agent.replace_text(str(target), "uno", "due",
                                      expected_sha256=created["sha256"])
        assert target.read_text(encoding="utf-8") == "print('due')\n"
        assert replaced["backup"] and Path(replaced["backup"]).exists()
        try:
            agent.write_text(
                str(target),
                "conflitto",
                expected_sha256=created["sha256"],
            )
        except AgentError as exc:
            assert exc.status == 409
        else:
            raise AssertionError("conflitto SHA non rilevato")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "project"
        root.mkdir()
        agent = LocalAgent(
            Config(
                roots=[root],
                runtime_dir=Path(tmp) / "runtime",
                token=TOKEN,
                enable_write=True,
            )
        )
        # Ordinary identical commands are not blocked anymore.
        identical = {
            "action": "write_text",
            "path": str(root / "prova.txt"),
            "text": "stesso comando",
        }
        for _ in range(3):
            assert agent.perform(identical)["ok"] is True

        # Delete guard: first delete executes, the next one within ten
        # seconds is blocked, and ten attempts in one second lock the agent.
        victim = root / "da-eliminare.txt"
        victim.write_text("x", encoding="utf-8")
        assert agent.perform(
            {"action": "delete_file", "path": str(victim)}
        )["ok"] is True
        assert not victim.exists()
        statuses = []
        for _ in range(9):
            try:
                agent.perform({"action": "delete_file", "path": str(victim)})
            except AgentError as exc:
                statuses.append(exc.status)
        assert statuses[:8] == [409] * 8, statuses
        assert statuses[8] == 423, statuses
        assert agent.agent_locked is True
        try:
            agent.perform(identical)
        except AgentError as exc:
            assert exc.status == 423
        else:
            raise AssertionError("agente bloccato non ha rifiutato il comando")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "project"
        root.mkdir()
        agent = LocalAgent(
            Config(
                roots=[root],
                runtime_dir=Path(tmp) / "runtime",
                token=TOKEN,
                enable_input=False,
            )
        )
        payload = {
            "action": "mouse_down",
            "button": "right",
            "x": 10,
            "y": 10,
            "command_id": "stream-test-0001",
            "client_id": "stream-client-01",
            "seq": 1,
        }
        try:
            agent.perform(payload)
        except AgentError as exc:
            assert exc.status == 403  # input disabled
        else:
            raise AssertionError("mouse_down senza input non rifiutato")
        # Repeating a non-delete command is not loop-blocked.
        for _ in range(3):
            try:
                agent.perform(payload)
            except AgentError as exc:
                assert exc.status == 403
            else:
                raise AssertionError("mouse_down senza input non rifiutato")
        sequence = agent.perform(
            {
                "action": "sequence",
                "steps": [
                    {"action": "wait", "ms": 1},
                    {"action": "release_all"},
                ],
            }
        )
        assert sequence["result"]["steps"] == 2
        released = agent.perform(
            {
                "action": "release_all",
                "command_id": "stream-test-0003",
                "client_id": "stream-client-01",
                "seq": 2,
            }
        )
        assert released["ok"] is True

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "project"
        (root / "sub").mkdir(parents=True)
        (root / "README.md").write_text("ciao README\n", encoding="utf-8")
        (root / "sub" / "code.py").write_text("x = 'needle'\n", encoding="utf-8")
        agent = LocalAgent(Config(roots=[root], runtime_dir=Path(tmp) / "runtime",
                                  token="t" * 40))
        found = agent.search_text(str(root), "README")
        assert found["truncated"] is False and found["scanned"] >= 2
        assert any(m["kind"] == "filename" and m["preview"] == "README.md"
                   for m in found["matches"]), found
        snap = agent.project_snapshot(str(root))
        assert snap["truncated"] is False and snap["scanned"] >= 3
        assert snap["git_status"]["is_repository"] is False
        caps = agent.capture_capabilities()
        assert caps["wgc_active"] is False and "engine" in caps
        state = agent.fast_state()
        assert state["capture"]["wgc_active"] is False

    print("test_agent: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
