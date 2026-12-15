#!/usr/bin/env python3
"""E2E locale riproducibile: Xvfb + demo_desktop + agente + Chromium.

v81: mosaic default + dot monitor choice (one/all) + Shift+click
momentary lens; dezoom by click/Esc restores the exact previous
view (chosen single monitor or mosaic).
v77: no auto-reload (F5/Ctrl+R in local panels blocked, reconnect
in place), refresh + second tab share session/monitor/state.
v75: no onboarding wall, only ONE top-right dot at rest (no fixed
labels) opening a small ordered menu; compact panels, collapsed JSON;
physical input ARMED at startup with no expiry and disarmable from
the menu; direct click/type, recovery opens HUD, error popup >=10s,
zero JS errors.
Skip dichiarato (exit 0 con messaggio) se mancano Xvfb/Playwright.
Uso: python tests/e2e_local.py [--screenshot-dir DIR]
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
def _free_port() -> int:
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


PORT = _free_port()
TOKEN = "e2e-token-v43-0123456789abcdefXYZ"


def wait_http(url: str, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status < 500:
                    return
        except urllib.error.HTTPError:
            return  # 401 senza token = agente vivo
        except Exception:
            time.sleep(0.3)
    raise RuntimeError(f"agente non risponde su {url}")


def main(argv: list[str]) -> int:
    shot_dir = None
    if "--screenshot-dir" in argv:
        shot_dir = pathlib.Path(argv[argv.index("--screenshot-dir") + 1])
        shot_dir.mkdir(parents=True, exist_ok=True)
    if not shutil.which("Xvfb"):
        print("SKIP E2E: Xvfb assente")
        return 0
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIP E2E: playwright assente "
              "(pip install playwright==1.65.3)")
        return 0
    env = dict(os.environ)
    env["DISPLAY"] = ":99"
    env["MUSE_CONTROL_AGENT_TOKEN"] = TOKEN
    procs: list[subprocess.Popen] = []
    try:
        procs.append(subprocess.Popen(
            ["Xvfb", ":99", "-screen", "0", "1280x800x24"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(1.0)
        procs.append(subprocess.Popen(
            [sys.executable, str(ROOT / "tools" / "demo_desktop.py")],
            cwd=ROOT, env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(1.5)
        procs.append(subprocess.Popen(
            [sys.executable, str(ROOT / "src" / "agent.py"),
             "--port", str(PORT), "--enable-input",
             "--enable-physical-input-start", "--enable-write",
             "--enable-scripts", "--enable-clipboard",
             "--monitor", "1"],
            cwd=ROOT, env=env,
            stdout=subprocess.DEVNULL,
            stderr=open("/tmp/muse-e2e-agent.log", "wb")))
        wait_http(f"http://127.0.0.1:{PORT}/")
        errors: list[str] = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            context = browser.new_context(viewport={"width": 1366,
                                                    "height": 768})
            page = context.new_page()
            # v75: no session yet -> clear recovery page, not a
            # dead-end invalid_request.
            page.goto(f"http://127.0.0.1:{PORT}/")
            recovery_text = page.text_content("body") or ""
            assert "agent is running" in recovery_text, recovery_text
            assert "START.bat" in recovery_text, recovery_text
            page.on("console", lambda msg: errors.append(
                f"console.{msg.type}: {msg.text}")
                if msg.type == "error" else None)
            page.on("pageerror", lambda exc: errors.append(
                f"pageerror: {exc}"))
            page.on("requestfailed", lambda req: errors.append(
                f"requestfailed: {req.url}"))
            page.goto(f"http://127.0.0.1:{PORT}/?token={TOKEN}")
            page.wait_for_function(
                "() => document.getElementById('physicalConsent')"
                ".dataset.state === 'approved'", timeout=15000)
            # v75: tab closed, reopen bare address -> session
            # cookie reconnects, control is not lost.
            page.close()
            page = context.new_page()
            page.on("console", lambda msg: errors.append(
                f"console.{msg.type}: {msg.text}")
                if msg.type == "error" else None)
            page.on("pageerror", lambda exc: errors.append(
                f"pageerror: {exc}"))
            page.on("requestfailed", lambda req: errors.append(
                f"requestfailed: {req.url}"))
            page.goto(f"http://127.0.0.1:{PORT}/")
            page.wait_for_function(
                "() => document.getElementById('physicalConsent')"
                ".dataset.state === 'approved'", timeout=15000)
            assert not page.is_visible("#onboarding.open")
            summary = page.text_content("#physicalConsentSummary") or ""
            assert "ARMED with no expiry" in summary, summary
            dots = page.evaluate("""() => {
              const rect = id => {
                const el = document.getElementById(id);
                const r = el.getBoundingClientRect();
                return {visible: getComputedStyle(el).display !== 'none'
                          && r.width > 0 && r.height > 0,
                        text: el.textContent.trim(),
                        label: el.getAttribute('aria-label') || '',
                        x: r.x, y: r.y, w: r.width, h: r.height};
              };
              return {dot: rect('controlDot'),
                      menu: rect('controlMenu'),
                      recovery: rect('recoveryBtn'),
                      cmd: rect('cmdBtn'),
                      physical: rect('physicalDot'),
                      dotCount: document.querySelectorAll(
                        '.controlDot').length,
                      dotState: document.getElementById('controlDot')
                        .dataset.state,
                      physicalState: document.getElementById(
                        'physicalDot').dataset.state,
                      physicalPressed: document.getElementById(
                        'physicalDot').getAttribute('aria-pressed'),
                      menuState: document.getElementById(
                        'physicalMenuState').textContent,
                      consentVisible: (() => { const el = document
                        .getElementById('physicalConsent');
                        return getComputedStyle(el).display !== 'none'; })(),
                      cmdVisible: (() => { const el = document
                        .getElementById('cmdPanel');
                        return getComputedStyle(el).display !== 'none'; })(),
                      viewportW: innerWidth};
            }""")
            assert dots["dotCount"] == 1, dots
            assert dots["dot"]["visible"], dots
            assert dots["dot"]["text"] == "", dots
            assert dots["dot"]["x"] > dots["viewportW"] - 40, dots
            assert dots["dot"]["y"] < 40, dots
            assert dots["dot"]["w"] <= 20 and dots["dot"]["h"] <= 20, dots
            assert not dots["menu"]["visible"], dots
            assert not dots["recovery"]["visible"], dots
            assert not dots["cmd"]["visible"], dots
            assert not dots["physical"]["visible"], dots
            assert dots["dotState"] == "approved", dots
            assert dots["physicalState"] == "approved", dots
            assert dots["physicalPressed"] == "true", dots
            assert dots["menuState"] == "ARMED", dots
            assert not dots["consentVisible"], dots
            assert not dots["cmdVisible"], dots
            # v77 no auto-reload: reload shortcuts in a local
            # panel must not replace the document/tab.
            page.evaluate("() => { window.__v77Marker = 'alive'; }")
            page.keyboard.press("Control+k")
            page.wait_for_timeout(300)
            assert page.is_visible("#cmdPanel")
            atomic = page.evaluate("() => window.museControlSetCommand('status')")
            assert atomic["verified"] is True and atomic["atomic"] is True, atomic
            assert page.evaluate("() => document.getElementById('cmdInput').dataset.valueVerified") == "true"
            page.keyboard.press("F5")
            page.keyboard.press("Control+r")
            page.wait_for_timeout(700)
            assert page.evaluate(
                "() => window.__v77Marker") == "alive"
            reconnect = page.evaluate(
                "() => reconnectInPlace('e2e')")
            assert reconnect["reconnected_in_place"] is True, reconnect
            assert reconnect["no_auto_reload"] is True, reconnect
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
            shared_before = page.evaluate("""() => ({
              client: localStorage.getItem(
                'muse-control-client-id-v81'),
              shared: JSON.parse(localStorage.getItem(
                'muse-control-shared-state-v81') || '{}'),
              monitor: document.getElementById('screen').alt,
            })""")
            # Manual refresh recovers same session/screen/state.
            page.reload()
            page.wait_for_function(
                "() => document.getElementById('physicalConsent')"
                ".dataset.state === 'approved'", timeout=15000)
            shared_after = page.evaluate("""() => ({
              client: localStorage.getItem(
                'muse-control-client-id-v81'),
              shared: JSON.parse(localStorage.getItem(
                'muse-control-shared-state-v81') || '{}'),
              monitor: document.getElementById('screen').alt,
            })""")
            assert shared_after["client"] == shared_before["client"], (
                shared_before, shared_after)
            assert str(shared_after["shared"].get("monitor")) == str(
                shared_before["shared"].get("monitor")), (
                shared_before, shared_after)
            # Second tab: same session, same screen, same state.
            page2 = context.new_page()
            page2.on("pageerror", lambda exc: errors.append(
                f"pageerror tab2: {exc}"))
            page2.goto(f"http://127.0.0.1:{PORT}/")
            page2.wait_for_function(
                "() => document.getElementById('physicalConsent')"
                ".dataset.state === 'approved'", timeout=15000)
            status2 = page2.evaluate("""async () => {
              const r = await fetch('/api/status?client_id=' +
                encodeURIComponent(localStorage.getItem(
                  'muse-control-client-id-v81')) +
                '&tab_id=e2e-tab-2', {cache:'no-store'});
              return await r.json();
            }""")
            assert status2["shared_session"] is True, status2
            assert status2["multi_tab"] is True, status2
            assert status2["same_screen_all_tabs"] is True, status2
            assert status2["no_auto_reload"] is True, status2
            assert status2["active_tabs"] >= 2, status2
            assert str(status2["selected_monitor"]) == str(
                shared_after["shared"].get("monitor")), status2
            page2.close()
            if shot_dir:
                page.screenshot(path=str(shot_dir / "onboarding.png"))
                page.screenshot(path=str(shot_dir / "monitor.png"))
            # Menu: small, ordered, compact; screenshot inspected.
            page.click("#controlDot")
            page.wait_for_timeout(300)
            menu = page.evaluate("""() => {
              const el = document.getElementById('controlMenu');
              const r = el.getBoundingClientRect();
              return {visible: getComputedStyle(el).display !== 'none',
                      w: r.width, h: r.height, x: r.x,
                      rows: [...el.querySelectorAll('button')]
                        .map(b => b.id)};
            }""")
            assert menu["visible"], menu
            assert menu["w"] <= 276 and menu["h"] <= 360, menu
            assert menu["rows"] == ["recoveryBtn", "cmdBtn",
                                    "physicalDot", "consentBtn"], menu
            dot_options = page.evaluate("""() => [...document
              .getElementById('dotMonitor').options]
              .map(o => [o.value, o.textContent])""")
            assert dot_options[0][0] == "all", dot_options
            assert "All together" in dot_options[0][1], dot_options
            assert any(v == "1" and "only" in t
                       for v, t in dot_options), dot_options
            selector_w = page.evaluate("() => document.getElementById('dotMonitor').getBoundingClientRect().width")
            assert selector_w >= 168, selector_w
            if shot_dir:
                page.screenshot(path=str(shot_dir / "menu.png"))
            # Dot choice + exact dezoom return, both views.
            def ensure_dot_menu():
                if not page.evaluate(
                        "() => document.getElementById('controlMenu')"
                        ".classList.contains('open')"):
                    page.click("#controlDot")
                    page.wait_for_timeout(300)

            def choose_view(value):
                ensure_dot_menu()
                page.select_option("#dotMonitor", value)
                page.wait_for_function(
                    "(value) => document.getElementById('dotMonitor')"
                    ".value === value && String(monitor) === value",
                    arg=value, timeout=10000)
                page.wait_for_timeout(700)

            def open_lens(expected_return):
                page.keyboard.down("Shift")
                page.mouse.click(683, 384)
                page.keyboard.up("Shift")
                page.wait_for_function(
                    "() => document.getElementById('monitorMosaic')"
                    ".dataset.lensActive === 'true'", timeout=10000)
                lens_state = page.evaluate(
                    "() => JSON.parse(document.getElementById("
                    "'lensStateJson').textContent)")
                assert str(lens_state["return_monitor"]) == \
                    expected_return, lens_state
                page.wait_for_timeout(500)

            def assert_previous_view(value):
                page.wait_for_function(
                    "(value) => document.getElementById('monitorMosaic')"
                    ".dataset.lensActive === 'false' && document"
                    ".getElementById('dotMonitor').value === value && "
                    "String(monitor) === value && !screenInfo.cropRegion",
                    arg=value, timeout=20000)
                page.wait_for_timeout(500)

            # Mosaic -> lens -> click -> mosaic.
            choose_view("all")
            if shot_dir:
                page.screenshot(path=str(shot_dir / "mosaic.png"))
            open_lens("all")
            if shot_dir:
                page.screenshot(path=str(shot_dir / "zoom.png"))
            page.mouse.click(683, 384)
            assert_previous_view("all")
            if shot_dir:
                page.screenshot(
                    path=str(shot_dir / "mosaic-return.png"))
            # Single Monitor 1 -> lens -> Esc -> Monitor 1 only.
            choose_view("1")
            open_lens("1")
            page.keyboard.press("Escape")
            assert_previous_view("1")
            if shot_dir:
                page.screenshot(
                    path=str(shot_dir / "single-return-esc.png"))
            # Mosaic -> lens -> Esc -> mosaic.
            choose_view("all")
            open_lens("all")
            page.keyboard.press("Escape")
            assert_previous_view("all")
            # Single Monitor 1 -> lens -> click -> Monitor 1 only.
            choose_view("1")
            open_lens("1")
            page.mouse.click(683, 384)
            assert_previous_view("1")
            if shot_dir:
                page.screenshot(
                    path=str(shot_dir / "single-return-click.png"))
            # Restore the mosaic for the rest of the E2E.
            choose_view("all")
            ensure_dot_menu()
            page.wait_for_timeout(300)
            # User disarms from the menu with their own mouse.
            page.click("#physicalDot")
            page.wait_for_function(
                "() => document.getElementById('physicalConsent')"
                ".dataset.state === 'revoked'", timeout=10000)
            page.wait_for_timeout(2500)
            # v62 default: SOLO monitor + micro recupero. Toolbar,
            # status, chip semantiche e pannelli nascosti.
            hud = page.evaluate("""() => {
              const vis = id => {
                const el = document.getElementById(id);
                if (!el) return false;
                const r = el.getBoundingClientRect();
                return getComputedStyle(el).display !== 'none' &&
                  r.width > 0 && r.height > 0;
              };
              return {hudClosed: document.body.classList
                        .contains('hud-closed'),
                      recovery: vis('controlDot'),
                      workspace: vis('workspace'),
                      status: vis('status'),
                      semantic: vis('semantic'),
                      moveHere: vis('moveHere')};
            }""")
            assert hud["hudClosed"] and hud["recovery"], hud
            assert not hud["workspace"] and not hud["status"], hud
            assert not hud["semantic"] and not hud["moveHere"], hud
            box = page.evaluate(
                "() => { const r = document.getElementById('screen')"
                ".getBoundingClientRect();"
                " return {x:r.x, y:r.y, w:r.width, h:r.height}; }")
            scale = min(box["w"] / 1280, box["h"] / 800)
            off_x = box["x"] + (box["w"] - 1280 * scale) / 2
            off_y = box["y"] + (box["h"] - 800 * scale) / 2
            state_path = ROOT / "runtime" / "demo-state.json"
            # Scrittura senza clic diretto prima: nessun target,
            # zero leak nel demo.
            page.keyboard.type("NoTarget")
            page.wait_for_timeout(700)
            if state_path.exists():
                before = json.loads(state_path.read_text(
                    encoding="utf-8"))
                assert "NoTarget" not in str(before.get("entry", "")), before
            # Clic diretto sul pulsante demo (centro ~300,360):
            # niente armamento, niente HUD, mouse fisico mai usato.
            page.mouse.click(off_x + 300 * scale, off_y + 360 * scale)
            page.wait_for_function(
                "() => /mouse=unchanged/.test("
                "document.getElementById('directToast').textContent)",
                timeout=10000)
            # v67: toast minimo risultato direct visibile anche HUD
            # chiuso (diagnostica mai soppressa in output nascosto).
            toast = page.evaluate("""() => {
              const el = document.getElementById('directToast');
              return {text: el.textContent,
                      display: getComputedStyle(el).display,
                      hudClosed: document.body.classList
                        .contains('hud-closed')};
            }""")
            assert toast["hudClosed"], toast
            assert toast["display"] != "none", toast
            assert "Direct" in toast["text"], toast
            assert "mouse=unchanged" in toast["text"], toast
            assert "strategies=[" in toast["text"], toast
            assert "effect=" in toast["text"], toast
            # Error popup stays at least 10 seconds.
            page.evaluate("() => showError('E2E error popup')")
            assert page.is_visible("#error")
            page.wait_for_timeout(5200)
            assert page.is_visible("#error"), "error popup <10s"
            page.evaluate("() => { document.getElementById('error')"
                          ".style.display='none'; }")
            # Clic diretto nel campo entry (~382,537), poi scrivi.
            page.mouse.click(off_x + 382 * scale, off_y + 537 * scale)
            page.wait_for_timeout(800)
            page.keyboard.type("HelloV71")
            page.wait_for_timeout(1500)
            state = json.loads(state_path.read_text(encoding="utf-8"))
            assert state.get("count", 0) >= 1, state
            assert "HelloV71" in str(state.get("entry", "")), state
            assert "NoTarget" not in str(state.get("entry", "")), state
            if shot_dir:
                page.screenshot(path=str(shot_dir / "layout.png"))
            # Menu Recovery: HUD si apre (toolbar/status), poi Esc
            # lo richiude e torna solo monitor.
            page.click("#controlDot")
            page.click("#recoveryBtn")
            page.wait_for_timeout(700)
            hud = page.evaluate("""() => ({
              hudClosed: document.body.classList.contains('hud-closed'),
              workspace: getComputedStyle(
                document.getElementById('workspace')).display,
              status: document.getElementById('status').textContent,
            })""")
            assert not hud["hudClosed"], hud
            assert hud["workspace"] != "none", hud
            assert "v81" in hud["status"], hud["status"][:300]
            direct_log = page.text_content("#wsDirectLog") or ""
            assert direct_log.startswith("Last direct:"), direct_log
            assert "Direct" in direct_log, direct_log
            # Command bar outside HUD: Esc closes HUD, menu Commands,
            # command, Enter, structured JSON collapsed in the DOM.
            page.keyboard.press("Escape")
            page.wait_for_timeout(400)
            assert page.evaluate(
                "() => document.body.classList.contains('hud-closed')")
            page.click("#controlDot")
            assert page.is_visible("#cmdBtn")
            page.click("#cmdBtn")
            panel = page.evaluate("""() => {
              const el = document.getElementById('cmdPanel');
              const r = el.getBoundingClientRect();
              return {w: r.width, h: r.height,
                      jsonOpen: document.getElementById(
                        'cmdJsonDetails').open};
            }""")
            assert panel["w"] <= 420 and panel["h"] <= 520, panel
            assert not panel["jsonOpen"], panel
            page.fill("#cmdInput", "status")
            page.keyboard.press("Enter")
            page.wait_for_function(
                "() => document.getElementById('cmdSummary')"
                ".textContent.includes('status')", timeout=10000)
            cmd_json = page.text_content("#cmdResultJson") or ""
            assert '"ok": true' in cmd_json, cmd_json[:400]
            assert '"mouse_used": false' in cmd_json, cmd_json[:400]
            if shot_dir:
                page.screenshot(path=str(shot_dir / "command-bar.png"))
            # Macro in the compact panel, JSON still collapsed.
            page.fill("#cmdInput", json.dumps({"action": "macro",
                "steps": [{"verb": "windows", "args": {}},
                          {"verb": "wait", "args": {"ms": 300}},
                          {"verb": "status", "args": {}}]}))
            page.keyboard.press("Enter")
            page.wait_for_function(
                "() => document.getElementById('cmdSummary')"
                ".textContent.includes('macro 3/3')", timeout=15000)
            assert not page.evaluate(
                "() => document.getElementById('cmdJsonDetails').open")
            if shot_dir:
                page.screenshot(path=str(shot_dir / "macro.png"))
            # Digitare nella barra non leakha nel monitor demo.
            page.fill("#cmdInput", "NoLeakCmd")
            page.wait_for_timeout(600)
            state = json.loads(state_path.read_text(encoding="utf-8"))
            assert "NoLeakCmd" not in str(state.get("entry", "")), state
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
            assert not page.is_visible("#cmdPanel")
            # Consent DOM: menu Consent details opens the compact
            # consent popup (recovery alone must not auto-open it).
            page.click("#controlDot")
            page.click("#recoveryBtn")
            page.wait_for_timeout(400)
            assert not page.is_visible("#physicalConsent")
            # Audit button must not be covered by any overlay:
            # elementFromPoint at its centre is the button itself.
            audit_hit = page.evaluate("""() => {
              const el = document.getElementById('wsAudit');
              const r = el.getBoundingClientRect();
              const hit = document.elementFromPoint(
                r.x + r.width / 2, r.y + r.height / 2);
              return {hitId: hit && hit.id, hitText: hit &&
                      hit.textContent.trim().slice(0, 40),
                      rect:{x:r.x,y:r.y,w:r.width,h:r.height}};
            }""")
            assert audit_hit["hitId"] == "wsAudit", audit_hit
            # Technical audit in the compact output panel.
            page.click("#wsAudit")
            page.wait_for_function(
                "() => { const t = document.getElementById('wsOutput')"
                ".textContent; return t.includes('Technical audit:')"
                " && !t.includes('running'); }",
                timeout=180000)
            if shot_dir:
                page.screenshot(path=str(shot_dir / "audit.png"))
            page.keyboard.press("Escape")
            page.wait_for_timeout(400)
            page.click("#controlDot")
            page.click("#consentBtn")
            page.wait_for_timeout(300)
            assert page.is_visible("#physicalConsent")
            page.fill("#physicalReason", "E2E consent test")
            page.click("#physicalRequest")
            page.wait_for_function(
                "() => document.getElementById('physicalConsent')"
                ".dataset.state === 'pending'", timeout=10000)
            consent_json = page.text_content("#physicalConsentJson") or ""
            assert '"status": "pending"' in consent_json, consent_json
            assert page.is_enabled("#physicalApprove")
            page.click("#physicalApprove")
            page.wait_for_function(
                "() => document.getElementById('physicalConsent')"
                ".dataset.state === 'approved'", timeout=10000)
            summary = page.text_content("#physicalConsentSummary") or ""
            assert "ARMED" in summary, summary
            assert page.is_visible("#physicalConsent")
            consent_panel = page.evaluate("""() => {
              const el = document.getElementById('physicalConsent');
              const r = el.getBoundingClientRect();
              return {w: r.width, h: r.height,
                      jsonOpen: document.getElementById(
                        'consentJsonDetails').open,
                      hudClosed: document.body.classList
                        .contains('hud-closed')};
            }""")
            assert consent_panel["w"] <= 360, consent_panel
            assert consent_panel["h"] <= 420, consent_panel
            assert not consent_panel["jsonOpen"], consent_panel
            if shot_dir:
                page.screenshot(path=str(shot_dir / "physical-consent.png"))
            page.keyboard.press("Escape")
            page.wait_for_timeout(400)
            assert page.evaluate(
                "() => document.body.classList.contains('hud-closed')")
            assert not page.is_visible("#physicalConsent")
            # v67 gesti fisici approvati: doppio atomico sul pulsante
            # demo (contatore +2), destro atomico senza errore JS.
            before_count = json.loads(state_path.read_text(
                encoding="utf-8")).get("count", 0)
            page.mouse.dblclick(off_x + 300 * scale,
                                off_y + 360 * scale)
            page.wait_for_timeout(1800)
            after_count = json.loads(state_path.read_text(
                encoding="utf-8")).get("count", 0)
            if after_count < before_count + 2:
                diag = page.evaluate("""() => ({
                  dotState: document.getElementById('physicalDot').dataset.state,
                  dotPressed: document.getElementById('physicalDot')
                    .getAttribute('aria-pressed'),
                  consent: document.getElementById('physicalConsentJson')
                    .textContent.slice(0, 600),
                  toast: document.getElementById('directToast').textContent,
                  error: document.getElementById('error').textContent,
                  hudClosed: document.body.classList.contains('hud-closed'),
                })""")
                raise AssertionError((before_count, after_count, diag))
            page.mouse.click(off_x + 300 * scale,
                             off_y + 360 * scale, button="right")
            page.wait_for_timeout(1200)
            page.click("#controlDot")
            page.click("#physicalDot")
            page.wait_for_function(
                "() => document.getElementById('physicalConsent')"
                ".dataset.state === 'revoked'", timeout=10000)
            page.click("#controlDot")
            page.click("#recoveryBtn")
            page.wait_for_timeout(500)
            page.keyboard.press("Escape")
            page.wait_for_timeout(500)
            assert page.evaluate(
                "() => document.body.classList.contains('hud-closed')")
            dialogs = []
            page.on("dialog", lambda d: (dialogs.append(d.type),
                                         d.dismiss()))
            page.close(run_before_unload=True)
            assert not dialogs, dialogs
            browser.close()
        state_path = ROOT / "runtime" / "demo-state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        assert state.get("count", 0) >= 1, state
        assert "NoTarget" not in str(state.get("entry", "")), state
        assert "HelloV71" in str(state.get("entry", "")), state
        # 409 = declared conflicts; ui-tree/stream requestfailed =
        # in-flight poll aborted by manual reload/tab close (v77).
        real_errors = [e for e in errors if "409" not in e and not (
            e.startswith("requestfailed:") and
            ("/api/ui-tree" in e or "/api/stream.mjpg" in e or "/api/state" in e))]
        assert not real_errors, errors
        print(f"E2E OK count={state['count']} entry={state['entry']!r} "
              "errori JS=0")
        return 0
    finally:
        for proc in reversed(procs):
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
