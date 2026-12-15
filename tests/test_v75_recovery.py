"""v75: tab closed / no tab -> reopening must not lose control.

Real HTTP server: missing/stale/bad session recovery page, 30-day
renewed cookie, localhost canonical redirect, health probe, and
START-rerun reopening an already-running agent.
"""
import http.client
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("MUSE_CONTROL_DEMO", "1")
import agent as agent_mod  # noqa: E402
import muse_agent_recovery as recovery_mod  # noqa: E402
from muse_agent_common import APP_VERSION  # noqa: E402

TOKEN = "v75-test-token-" + "a" * 32
DOCS = (ROOT / "docs" / "ERRORS-WEB-MODE.md").read_text(encoding="utf-8")
START = (ROOT / "START.bat").read_text(encoding="utf-8")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class Server:
    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.port = free_port()
        cfg = agent_mod.Config(
            roots=[Path(self.tmp.name)],
            runtime_dir=Path(self.tmp.name) / "runtime",
            port=self.port, token=TOKEN, open_browser=True)
        self.agent = agent_mod.LocalAgent(cfg)
        self.config = cfg
        self.server = agent_mod.make_server(cfg, self.agent)
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def request(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection(
            "127.0.0.1", self.port, timeout=5)
        hdrs = {"Host": f"127.0.0.1:{self.port}"}
        hdrs.update(headers or {})
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read().decode("utf-8", "replace")
        out = (resp.status, dict(resp.getheaders()), data)
        conn.close()
        return out


class V75Recovery(unittest.TestCase):
    def test_version_and_docs(self):
        self.assertEqual(APP_VERSION, "v81")
        for needle in ("Tab closed", "missing_session",
                       "stale_session", "START.bat",
                       "session_recovery", "/api/health"):
            self.assertIn(needle, DOCS)
        self.assertIn("reopens your tab authenticated", START)

    def test_bare_reopen_missing_session_is_recovery_not_dead_end(self):
        with Server() as srv:
            status, _, body = srv.request("GET", "/")
            self.assertEqual(status, 401)
            self.assertIn("agent is running", body)
            self.assertIn("No browser session yet", body)
            self.assertIn("START.bat", body)
            self.assertIn("127.0.0.1", body)
            self.assertNotIn("invalid_request", body)

    def test_stale_cookie_distinguished_and_cleared(self):
        with Server() as srv:
            status, headers, body = srv.request(
                "GET", "/",
                {"Cookie": "muse_control_session=" + "z" * 40})
            self.assertEqual(status, 401)
            self.assertIn("no longer matches", body)
            self.assertIn("Max-Age=0", headers.get("Set-Cookie", ""))

    def test_valid_session_30_day_renewed_and_malformed_neighbour(self):
        with Server() as srv:
            status, headers, body = srv.request(
                "GET", "/",
                {"Cookie": "broken=;; muse_control_session=" + TOKEN})
            self.assertEqual(status, 200, body[:200])
            cookie = headers.get("Set-Cookie", "")
            self.assertIn("Max-Age=2592000", cookie)
            self.assertIn("HttpOnly", cookie)
            self.assertIn("SameSite=Strict", cookie)

    def test_bootstrap_any_duplicate_token_and_bad_token_recovery(self):
        with Server() as srv:
            status, headers, _ = srv.request(
                "GET", f"/?token={'z' * 40}&token={TOKEN}")
            self.assertEqual(status, 303)
            self.assertEqual(headers.get("Location"), "/")
            self.assertIn("Max-Age=2592000",
                          headers.get("Set-Cookie", ""))
            status, _, body = srv.request(
                "GET", "/?token=" + "z" * 40)
            self.assertEqual(status, 401)
            self.assertIn("not accepted", body)
            self.assertIn("START.bat", body)

    def test_localhost_navigation_redirects_canonical(self):
        with Server() as srv:
            status, headers, _ = srv.request(
                "GET", f"/?token={TOKEN}",
                {"Host": f"localhost:{srv.port}"})
            self.assertEqual(status, 303)
            self.assertEqual(
                headers.get("Location"),
                f"http://127.0.0.1:{srv.port}/?token={TOKEN}")

    def test_login_accepts_whole_bootstrap_address(self):
        with Server() as srv:
            pasted = f"http://127.0.0.1:{srv.port}/?token={TOKEN}"
            body = urllib.parse.urlencode({"token": pasted})
            status, headers, _ = srv.request(
                "POST", "/login",
                {"Content-Type": "application/x-www-form-urlencoded",
                 "Origin": f"http://127.0.0.1:{srv.port}"},
                body=body)
            self.assertEqual(status, 303)
            self.assertIn("muse_control_session=",
                          headers.get("Set-Cookie", ""))
            # Bad paste with a live session must not destroy it.
            status, _, _ = srv.request(
                "POST", "/login",
                {"Content-Type": "application/x-www-form-urlencoded",
                 "Origin": f"http://127.0.0.1:{srv.port}",
                 "Cookie": "muse_control_session=" + TOKEN},
                body=urllib.parse.urlencode({"token": "nope"}))
            self.assertEqual(status, 303)

    def test_health_and_api_401_carry_recovery_steps(self):
        with Server() as srv:
            status, _, body = srv.request("GET", "/api/health")
            self.assertEqual(status, 200)
            health = json.loads(body)
            self.assertTrue(health["ok"])
            self.assertNotIn(TOKEN, body)
            status, _, body = srv.request("GET", "/api/status")
            self.assertEqual(status, 401)
            payload = json.loads(body)
            details = payload["details"]
            self.assertEqual(details["kind"], "session_recovery")
            self.assertEqual(details["reason"], "missing_session")
            self.assertTrue(details["recovery_steps"])
            self.assertIn("127.0.0.1", details["canonical_url"])
            # Foreign origin: still refused, but with the way out.
            status, _, body = srv.request(
                "GET", "/api/status",
                {"Origin": "http://evil.example"})
            self.assertEqual(status, 403)
            self.assertIn("recovery_steps", body)

    def test_start_rerun_reopens_running_agent(self):
        with Server() as srv:
            opened = []
            with mock.patch.object(
                    recovery_mod, "open_local_page",
                    lambda url: opened.append(url) or True):
                code = agent_mod._reopen_existing_agent(
                    srv.config, srv.agent)
            self.assertEqual(code, 0)
            self.assertEqual(len(opened), 1)
            self.assertIn(f"127.0.0.1:{srv.port}/?token=", opened[0])
            self.assertIn(TOKEN, opened[0])

    def test_start_rerun_stale_agent_opens_recovery_not_success(self):
        with Server() as srv:
            other_cfg = agent_mod.Config(
                roots=[Path(srv.tmp.name)],
                runtime_dir=Path(srv.tmp.name) / "other",
                port=srv.port, token="other-token-" + "b" * 32,
                open_browser=True)
            other = agent_mod.LocalAgent(other_cfg)
            opened = []
            with mock.patch.object(
                    recovery_mod, "open_local_page",
                    lambda url: opened.append(url) or True):
                code = agent_mod._reopen_existing_agent(
                    other_cfg, other)
            self.assertEqual(code, 3)
            self.assertEqual(
                opened,
                [f"http://127.0.0.1:{srv.port}"
                 "/recovery?reason=stale_agent"])
            status, _, body = srv.request(
                "GET", "/recovery?reason=stale_agent")
            self.assertEqual(status, 401)
            self.assertIn("older agent is already running", body)


if __name__ == "__main__":
    unittest.main()
