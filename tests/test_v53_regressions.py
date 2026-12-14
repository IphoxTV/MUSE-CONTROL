#!/usr/bin/env python3
"""Regressioni v53: prova reale Blocco note v52.

- Foreground resta Brave: SetForegroundWindow nudo rifiutato dal
  foreground lock. Attivazione hwnd unica verificata con
  AllowSetForegroundWindow + AttachThreadInput + Bring/SetActive.
- Campo Blocco note assente da elenco scan stale-cache
  budget:shell: scoperta targeted FromHandle nella sola finestra.
- Overlay off: presentati 72 != componenti 132 per componenti
  render residue del giro precedente.
"""
from __future__ import annotations

import ctypes
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
PAGE = (ROOT / "src" / "page.html").read_text(encoding="utf-8")
SCRIPT = re.search(r"<script>(.*)</script>", PAGE, re.S).group(1)
WORKER = (ROOT / "src" / "muse_uia_worker.ps1").read_text(encoding="utf-8")

import muse_agent_semantic as semantic_module  # noqa: E402
import muse_contract as contract  # noqa: E402
from muse_agent_common import AgentError  # noqa: E402
from muse_agent_semantic import SemanticMixin  # noqa: E402
from muse_agent_shell import ShellMixin  # noqa: E402
from muse_uia import UIAClient  # noqa: E402


def _function_source(name: str) -> str:
    i = SCRIPT.index(f"function {name}(")
    j = SCRIPT.index("{", i)
    depth = 0
    k = j
    while k < len(SCRIPT):
        char = SCRIPT[k]
        nxt = SCRIPT[k + 1] if k + 1 < len(SCRIPT) else ""
        if char in "'\"`":
            quote = char
            k += 1
            while k < len(SCRIPT):
                if SCRIPT[k] == "\\":
                    k += 2
                    continue
                if SCRIPT[k] == quote:
                    break
                k += 1
        elif char == "/" and nxt == "/":
            while k < len(SCRIPT) and SCRIPT[k] != "\n":
                k += 1
            continue
        elif char == "/" and nxt == "*":
            k = SCRIPT.index("*/", k) + 1
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return SCRIPT[i:k + 1]
        k += 1
    raise AssertionError(f"funzione {name} non chiusa")


class FakeUser32:
    def __init__(self, attach_results=None):
        self.foreground = 999  # Brave
        self.attach_results = attach_results or {}
        self.calls = []

    def IsWindow(self, hwnd):
        return int(hwnd) in (200, 999)

    def GetAncestor(self, hwnd, _flag):
        return int(hwnd)

    def GetForegroundWindow(self):
        return self.foreground

    def GetWindowThreadProcessId(self, hwnd, pid_ref):
        pid_ref._obj.value = 42 if int(hwnd) == 200 else 99
        return 20 if int(hwnd) == 200 else 90

    def IsIconic(self, _hwnd):
        return False

    def ShowWindow(self, hwnd, cmd):
        self.calls.append(("show", int(hwnd), cmd))
        return True

    def AttachThreadInput(self, current, thread, attach):
        self.calls.append(("attach", current, thread, bool(attach)))
        if attach:
            return self.attach_results.get(thread, True)
        return True

    def AllowSetForegroundWindow(self, pid):
        self.calls.append(("allow", int(pid)))
        return True

    def BringWindowToTop(self, hwnd):
        self.calls.append(("bring", int(hwnd)))
        return True

    def SetForegroundWindow(self, hwnd):
        self.calls.append(("setfg", int(hwnd)))
        # Foreground lock simulato: senza attach al thread
        # foreground (90) e target (20) Brave resta foreground.
        attached = {c[2] for c in self.calls
                    if c[0] == "attach" and c[3]
                    and self.attach_results.get(c[2], True)}
        if {90, 20} <= attached:
            self.foreground = int(hwnd)
            return True
        return False

    def SetActiveWindow(self, hwnd):
        self.calls.append(("active", int(hwnd)))
        return int(hwnd)


class FakeKernel32:
    @staticmethod
    def GetCurrentThreadId():
        return 7


class FakeAgent(SemanticMixin, ShellMixin):
    def __init__(self):
        self.uia_client = None
        self.invalidated = 0

    def _require_input(self):
        pass

    def _invalidate_ui_cache(self):
        self.invalidated += 1

    def ui_tree(self, force=False):
        raise AssertionError("scan globale non deve essere usato targeted")

    def _foreground_identity(self):
        return {"native_handle": 999, "process_name": "brave.exe",
                "title": "MUSE//CONTROL", "window_key": "hwnd:999"}


class TestActivation(unittest.TestCase):
    def test_activation_verified_attach_allow_bring_active(self):
        fake = FakeAgent()
        user32 = FakeUser32()
        with mock.patch("muse_agent_shell.platform.system",
                        return_value="Windows"):
            result = fake._activate_window_hwnd(
                200, timeout=0.5, user32=user32,
                kernel32=FakeKernel32())
        self.assertTrue(result["verified"])
        self.assertEqual(result["foreground_before"], 999)
        self.assertEqual(result["foreground_after"], 200)
        self.assertIn(("allow", 42), user32.calls)
        self.assertIn(("allow", 0xFFFFFFFF), user32.calls)
        self.assertIn(("bring", 200), user32.calls)
        self.assertIn(("active", 200), user32.calls)
        # Detach solo attach riusciti, sempre.
        self.assertIn(("attach", 7, 90, False), user32.calls)
        self.assertIn(("attach", 7, 20, False), user32.calls)

    def test_activation_detach_only_successful_attach(self):
        fake = FakeAgent()
        user32 = FakeUser32(attach_results={90: False, 20: True})
        with mock.patch("muse_agent_shell.platform.system",
                        return_value="Windows"):
            result = fake._activate_window_hwnd(
                200, timeout=0.25, user32=user32,
                kernel32=FakeKernel32())
        self.assertFalse(result["verified"])
        self.assertEqual(result["abort_reason"], "foreground_lock")
        self.assertNotIn(("attach", 7, 90, False), user32.calls)
        self.assertIn(("attach", 7, 20, False), user32.calls)


class TargetedClient:
    def __init__(self):
        self.calls = []

    def window_fields(self, handle):
        self.calls.append(("window_fields", handle))
        return {
            "verified": True, "native_handle": handle,
            "process_name": "notepad.exe",
            "window_title": "Senza titolo - Blocco note",
            "fields": [
                {"name": "", "role": "Edit", "automation_id": "15",
                 "element_id": "1.2.3", "native_handle": handle,
                 "source": "target-window", "x": 10, "y": 40,
                 "width": 800, "height": 500,
                 "bounds": {"x": 10, "y": 40, "width": 800,
                            "height": 500},
                 "patterns": ["Value", "Text"], "editable": True,
                 "set_value_capable": True, "password": False,
                 "read_only": False},
                {"name": "Contenitore", "role": "Custom",
                 "automation_id": "", "element_id": "9.9",
                 "native_handle": handle, "patterns": [],
                 "editable": False, "set_value_capable": False},
            ]}

    def resolve(self, **kw):
        self.calls.append(("resolve", kw))
        return {"resolved": True, "verified": True,
                "set_value_capable": True}

    def set_value(self, name, role, aid, text=None, **kw):
        self.calls.append(("set_value", name, role, aid, text, kw))
        return {"acted": True, "method": "set-value",
                "verified": True, "value_verified": True,
                "foreground_before": 999, "foreground_after": 200,
                "foreground_changed": True}

    def focus(self, name, role, aid, **kw):
        self.calls.append(("focus", name, role, aid, kw))
        return {"acted": True, "method": "focus", "verified": True,
                "focus_verified": True}


class TestTargetedField(unittest.TestCase):
    def test_select_targeted_bypasses_global_scan(self):
        fake = FakeAgent()
        fake.uia_client = TargetedClient()
        selected = fake.semantic_select_field({"native_handle": 200})
        self.assertTrue(selected["selected"])
        self.assertEqual(selected["discovery"], "uia-from-handle")
        self.assertEqual(selected["identity"]["role"], "Edit")
        self.assertEqual(selected["identity"]["source"], "target-window")
        resolve_kw = fake.uia_client.calls[1][1]
        self.assertTrue(resolve_kw["targeted_window"])
        self.assertEqual(resolve_kw["native_handle"], 200)

    def test_set_value_hwnd_only_discovers_and_activates(self):
        fake = FakeAgent()
        fake.uia_client = TargetedClient()
        fake._activate_window_hwnd = lambda hwnd, timeout=1.8: {
            "verified": True, "root_handle": hwnd,
            "foreground_before": 999, "foreground_after": hwnd}
        with mock.patch.object(semantic_module.platform, "system",
                               return_value="Windows"):
            result = fake.semantic_set_value(
                "", "", "", "checklist v53", native_handle=200)
        self.assertTrue(result["verified"])
        self.assertTrue(result["targeted_window"])
        self.assertEqual(result["discovery"], "uia-from-handle")
        self.assertTrue(result["activation"]["verified"])
        self.assertFalse(result["keyboard_used"])
        set_call = [c for c in fake.uia_client.calls
                    if c[0] == "set_value"][0]
        self.assertTrue(set_call[5]["targeted_window"])
        self.assertEqual(set_call[5]["native_handle"], 200)

    def test_focus_hwnd_only_discovers_and_activates(self):
        fake = FakeAgent()
        fake.uia_client = TargetedClient()
        fake._activate_window_hwnd = lambda hwnd, timeout=1.8: {
            "verified": True, "root_handle": hwnd}
        with mock.patch.object(semantic_module.platform, "system",
                               return_value="Windows"):
            result = fake.semantic_focus("", "", "", native_handle=200)
        self.assertTrue(result["verified"])
        self.assertTrue(result["targeted_window"])
        self.assertTrue(result["activation"]["verified"])

    def test_targeted_ambiguous_refused(self):
        fake = FakeAgent()
        client = TargetedClient()
        original = client.window_fields

        def fields(handle):
            data = original(handle)
            data["fields"].append(dict(data["fields"][0],
                                       element_id="4.5.6",
                                       automation_id="16"))
            return data
        client.window_fields = fields
        fake.uia_client = client
        with self.assertRaises(AgentError) as ctx:
            fake.semantic_select_field({"native_handle": 200})
        self.assertEqual(ctx.exception.details["kind"], "ambiguous")
        self.assertEqual(ctx.exception.details["typed_chars"], 0)


class TestClientWorkerContract(unittest.TestCase):
    def test_uia_client_window_fields_and_targeted_params(self):
        requests = []

        def one_shot(request, timeout):
            requests.append(request)
            if request["op"] == "window_fields":
                return {"verified": True, "fields": [],
                        "native_handle": 200}
            return {"acted": True, "verified": True,
                    "value_verified": True, "method": "set-value"}

        client = UIAClient(is_windows=True, one_shot_runner=one_shot)
        client._disabled_until = 9999999999.0
        fields = client.window_fields(200)
        self.assertTrue(fields["targeted_window"])
        self.assertEqual(fields["discovery"], "uia-from-handle")
        client.set_value("", "", "", text="x", native_handle=200)
        invoke = [r for r in requests if r["op"] == "invoke"][0]
        self.assertTrue(invoke["params"]["targeted_window"])
        self.assertEqual(invoke["params"]["native_handle"], 200)

    def test_worker_from_handle_targeted(self):
        self.assertIn("function Get-WindowFields", WORKER)
        self.assertIn("'window_fields' { return Get-WindowFields", WORKER)
        self.assertIn("AutomationElement]::FromHandle", WORKER)
        self.assertIn("scope = 'target-window'", WORKER)
        self.assertIn("$targetedWindow", WORKER)

    def test_contract_targeted_and_window_action_verified(self):
        self.assertEqual(contract.CONTRACT_VERSION, "v80.1")
        self.assertIn("targeted_window",
                      contract.ACTION_CONTRACTS["semantic_set_value"]
                      ["optional"])
        self.assertTrue(contract.ACTION_CONTRACTS["window_action"]
                        ["verified_required"])
        contract.validate_payload("semantic_set_value", {
            "text": "x", "native_handle": 200,
            "targeted_window": True, "type_source": "field",
            "text_length": 1,
            "text_sha256": __import__("hashlib").sha256(
                b"x").hexdigest()})


class TestPageOverlayCounts(unittest.TestCase):
    def test_version_and_targeted_page_wiring(self):
        self.assertIn("<title>MUSE//CONTROL v80</title>", PAGE)
        self.assertIn("PAGE_VERSION = 'v80'", PAGE)
        self.assertIn("CONTRACT_VERSION = 'v80.1'", PAGE)
        self.assertIn("function targetedWindowFieldIdentity()", PAGE)
        self.assertIn("semanticFieldTargetOrWindow()", PAGE)
        self.assertIn("targeted hwnd discovery", PAGE)
        render = _function_source("renderSemantic")
        self.assertIn("semanticSkippedCount = 0; semanticCapOmitted = 0;",
                      render)
        self.assertIn("semanticHiddenCount = Math.max(0,", render)
        self.assertIn("visualDuplicatesRemoved = 0", render)

    def test_node_overlay_off_accounting_72(self):
        node = shutil.which("node") or shutil.which("nodejs")
        if not node:
            print("skip: node non disponibile")
            return
        functions = ["finiteOrNull", "fmtCount",
                     "semanticCountAccounting"]
        harness = "\n".join(_function_source(n) for n in functions)
        harness += r"""
const assert = require('node:assert');
// Overlay off v53: presentati 72, pre-filtrati 10, nascosti
// overlay 62, componenti render residue azzerate.
const acct = semanticCountAccounting({
  shown:0, skipped:0, capOmitted:0, menuOmitted:0,
  preFiltered:10, hidden:62, visualDuplicates:0,
  serverDuplicates:0, outside:0, presented:72,
  elementCount:72, rawCount:72, selfExcluded:0,
  desktopOmitted:0});
assert.strictEqual(acct.accountedPresented, 72);
assert.strictEqual(acct.consistent, true);
assert.strictEqual(acct.total, 72);
"""
        with tempfile.NamedTemporaryFile(
                "w", suffix=".js", delete=False) as fh:
            fh.write(harness)
            name = fh.name
        try:
            done = subprocess.run([node, name], capture_output=True,
                                  text=True, timeout=30)
            self.assertEqual(done.returncode, 0, done.stderr)
        finally:
            pathlib.Path(name).unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
