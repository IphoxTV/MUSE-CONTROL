#!/usr/bin/env python3
"""Session recovery / bootstrap reopening (v75).

Tab closed or session lost must never be a dead end: recovery page
with reason + steps, health probe, and START-rerun reopening an
already-running agent authenticated instead of dying on the port.
Extracted from agent.py so the core stays focused (v37 refactor).
"""
from __future__ import annotations

import html as html_lib
import http.client
import json
import os
import hmac
import platform
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any

from muse_agent_common import APP_NAME, APP_VERSION, Config


SESSION_COOKIE_NAME = "muse_control_session"
# v75: 24 h cookie meant "tab closed yesterday = control lost".
# The token itself is persistent (runtime/token.txt); the browser
# session now lasts 30 days and is renewed on every page visit.
SESSION_COOKIE_MAX_AGE = 30 * 24 * 3600

_RECOVERY_REASONS = {
    "missing_session": (
        "No browser session yet",
        "This browser has no MUSE//CONTROL session cookie for this "
        "exact address (127.0.0.1). That happens after clearing "
        "browser data, in a new browser/profile, or when the tab was "
        "opened as localhost instead of 127.0.0.1: cookies are "
        "per-address, so the old session is invisible here."),
    "stale_session": (
        "Browser session no longer matches the agent",
        "The saved session cookie does not match the agent now "
        "running on this port (older agent/folder, regenerated "
        "token, or expired session). The stale cookie has been "
        "cleared; reconnect with one step below."),
    "bad_bootstrap_token": (
        "That bootstrap link/token was not accepted",
        "The token in the link you opened does not match the agent "
        "now running (it may come from an older folder/console). "
        "Use the current START.bat or the current console line."),
    "bad_token": (
        "That token was not accepted",
        "It does not match the agent now running. Paste the whole "
        "bootstrap address printed by the current agent console, "
        "or simply run START.bat again."),
    "stale_agent": (
        "An older agent is already running on this port",
        "START.bat found a MUSE//CONTROL agent already running, "
        "but its token differs from this folder, so it could not "
        "reopen your tab authenticated. Close the old black agent "
        "console window, then run START.bat from this folder again."),
}


def recovery_html(reason: str = "missing_session",
                  canonical_url: str = "") -> str:
    """v75: recovery is a page with a way out, never a dead end.

    The old login page only asked for a token the user never sees
    (bootstrap strips it from the address bar), in Italian, with no
    reason and no next step: reopening 127.0.0.1:47831 after
    closing the tab looked like ``invalid_request`` / control lost.
    """
    title, explanation = _RECOVERY_REASONS.get(
        reason, _RECOVERY_REASONS["missing_session"])
    canonical = html_lib.escape(canonical_url or "/", quote=True)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MUSE//CONTROL — Reconnect</title>
<style>body{{font-family:system-ui;background:#111318;color:#f4f6fb;display:grid;place-items:center;min-height:100vh;margin:0;padding:16px;box-sizing:border-box}}main{{background:#1b1f27;border:1px solid #343b49;border-radius:14px;padding:24px;max-width:520px;width:100%;box-sizing:border-box}}h1{{margin:0 0 4px;font-size:22px}}h2{{font-size:16px;margin:18px 0 6px}}p,li{{line-height:1.45;color:#d7dce8}}code{{background:#0d0f13;padding:1px 5px;border-radius:5px;word-break:break-all}}input,button{{width:100%;padding:10px;margin-top:10px;border-radius:8px;box-sizing:border-box}}button{{background:#ff7a00;border:0;font-weight:700;cursor:pointer}}a{{color:#ffb066}}.reason{{border-left:3px solid #ff7a00;padding-left:12px}}</style></head>
<body><main>
<h1>MUSE//CONTROL</h1>
<p><strong>The local agent is running.</strong> Only the browser
session needs reconnecting — control is not lost.</p>
<div class="reason"><h2>{html_lib.escape(title)}</h2>
<p>{html_lib.escape(explanation)}</p></div>
<h2>Fastest fix</h2>
<ol>
<li>Run <code>START.bat</code> again from the MUSE//CONTROL folder.
Even if the agent is already running, it reopens this tab
authenticated (v75).</li>
<li>Or paste the whole bootstrap address printed in the agent
console (<code>http://127.0.0.1:47831/?token=...</code>) — or just
the token from <code>runtime/token.txt</code> — below.</li>
<li>Always use <a href="{canonical}">{canonical}</a>, not
<code>localhost</code>: the session cookie belongs to that exact
address.</li>
</ol>
<form method="post" action="/login">
<label>Bootstrap address or token
<input name="token" type="password" autocomplete="off"
placeholder="http://127.0.0.1:47831/?token=... or token" required></label>
<button>Reconnect</button></form>
<p>Still stuck? Close the black agent console window, run
<code>START.bat</code> once, and use the tab it opens.</p>
</main></body></html>
"""


LOGIN_HTML = recovery_html()



def open_local_page(url: str) -> bool:
    """Open the local page, preferring Brave on Windows.

    v75: returns success and never raises: a failed browser launch
    must fall back to printed instructions, not a traceback with
    the tab still closed.
    """
    try:
        if platform.system() == "Windows":
            candidates = [
                Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
                / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
                Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
                / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
                Path(os.environ.get("LOCALAPPDATA", ""))
                / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
            ]
            for brave in candidates:
                if brave.is_file():
                    subprocess.Popen([str(brave), url], close_fds=True)
                    return True
        import webbrowser

        return bool(webbrowser.open(url))
    except Exception:
        return False


def _probe_existing_agent(config: Config, token: str) -> dict[str, Any]:
    """Ask whatever holds the port: are you MUSE//CONTROL? whose token?

    v75 root fix: START.bat rerun while the agent was already
    running (tab closed, control "lost") died on port-in-use and
    reopened nothing. Probe health + authenticated status with
    this folder's token before deciding.
    """
    host = "::1" if config.host == "::1" else "127.0.0.1"
    result: dict[str, Any] = {"is_muse_control": False,
                              "authenticated": False,
                              "app_version": None}
    try:
        conn = http.client.HTTPConnection(host, config.port, timeout=2.5)
        conn.request("GET", "/api/health",
                     headers={"Host": f"127.0.0.1:{config.port}"})
        response = conn.getresponse()
        body = response.read(65_536)
        conn.close()
        if response.status == 200:
            health = json.loads(body.decode("utf-8", "replace"))
            if health.get("app") == APP_NAME:
                result["is_muse_control"] = True
                result["app_version"] = health.get("app_version")
    except Exception:
        return result
    if not result["is_muse_control"] or not token:
        return result
    try:
        conn = http.client.HTTPConnection(host, config.port, timeout=2.5)
        conn.request("GET", "/api/status", headers={
            "Host": f"127.0.0.1:{config.port}",
            "X-Muse-Control-Token": token})
        response = conn.getresponse()
        response.read(65_536)
        conn.close()
        result["authenticated"] = response.status == 200
    except Exception:
        pass
    return result


def _reopen_existing_agent(config: Config, agent: Any) -> int:
    """Port already held: reopen the tab instead of dying (v75)."""
    host_for_url = "[::1]" if config.host == "::1" else config.host
    base = f"http://{host_for_url}:{config.port}"
    probe = _probe_existing_agent(config, str(agent.config.token or ""))
    if probe["is_muse_control"] and probe["authenticated"]:
        print(
            f"{APP_NAME} {probe.get('app_version') or ''} is already "
            f"running on port {config.port}: reopening your tab "
            "authenticated. The running agent keeps control; this "
            "START window can be closed.", flush=True)
        bootstrap = (f"{base}/?token="
                     + urllib.parse.quote(str(agent.config.token)))
        if config.open_browser and open_local_page(bootstrap):
            return 0
        print("Open this address once in your local browser:",
              flush=True)
        print(bootstrap, flush=True)
        return 0
    if probe["is_muse_control"]:
        print(
            f"Port {config.port} is held by a MUSE//CONTROL agent "
            f"({probe.get('app_version') or 'unknown version'}) "
            "whose token differs from this folder, so the tab "
            "cannot be reopened authenticated from here. Close "
            "its black console window, then run START.bat from "
            f"the {APP_VERSION} folder again. Opening the "
            "recovery page with these steps.", file=sys.stderr,
            flush=True)
        if config.open_browser:
            open_local_page(f"{base}/recovery?reason=stale_agent")
        return 3
    print(
        f"Port {config.port} is in use by another program (not "
        "MUSE//CONTROL). Close it or free the port, then run "
        "START.bat again.", file=sys.stderr, flush=True)
    return 3



def canonical_url(config: Config, path: str = "/") -> str:
    host = "[::1]" if config.host == "::1" else config.host
    return f"http://{host}:{config.port}{path}"


def recovery_details(config: Config, reason: str) -> dict[str, Any]:
    """v75: every auth/origin refusal carries the way out."""
    return {
        "kind": "session_recovery",
        "reason": reason,
        "agent_running": True,
        "app_version": APP_VERSION,
        "canonical_url": canonical_url(config, "/"),
        "recovery_url": canonical_url(config, "/recovery"),
        "recovery_steps": [
            "Run START.bat again: it reopens the tab authenticated "
            "even if the agent is already running.",
            "Or open the bootstrap address printed in the agent "
            f"console (http://127.0.0.1:{config.port}/?token=...).",
            "Use 127.0.0.1, not localhost: the session cookie is "
            "per-address.",
        ],
    }


def token_matches(value: str | None, token: str) -> bool:
    if not value:
        return False
    return hmac.compare_digest(
        str(value).encode("utf-8", "replace"),
        str(token).encode("utf-8"))


def cookie_values(raw: str) -> list[str]:
    """v75: one malformed unrelated cookie must not drop ours."""
    values = re.findall(
        r"(?:^|;)\s*" + SESSION_COOKIE_NAME + r"=([^;\s]+)",
        raw or "")
    return [urllib.parse.unquote(v.strip("\""))
            for v in values if v]


def auth_state(headers: Any, token: str) -> str:
    """authenticated | stale_session | missing_session."""
    if token_matches(headers.get("X-Muse-Control-Token"), token):
        return "authenticated"
    values = cookie_values(headers.get("Cookie", "") or "")
    if any(token_matches(v, token) for v in values):
        return "authenticated"
    return "stale_session" if values else "missing_session"


def session_cookie_header(token: str) -> str:
    return (f"{SESSION_COOKIE_NAME}={token}; HttpOnly; "
            "SameSite=Strict; Path=/; "
            f"Max-Age={SESSION_COOKIE_MAX_AGE}")


def clear_cookie_header() -> str:
    return (f"{SESSION_COOKIE_NAME}=; HttpOnly; SameSite=Strict; "
            "Path=/; Max-Age=0")


def submitted_token_candidate(submitted: str) -> str:
    """Accept whole pasted bootstrap address or bare token (v75)."""
    text = (submitted or "").strip()
    found = re.search(r"[?&]token=([^&\s\"']+)", text)
    return (urllib.parse.unquote(found.group(1)) if found
            else text.strip("\"' "))


def page_recovery_reason(path: str, query: dict, state: str,
                         has_token: bool) -> str:
    if has_token:
        return "bad_bootstrap_token"
    asked = (query.get("reason") or [""])[0]
    if path == "/recovery" and asked in _RECOVERY_REASONS:
        return asked
    return state
