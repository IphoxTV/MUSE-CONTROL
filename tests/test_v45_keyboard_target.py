"""Sicurezza v45: tastiera fisica solo su target bloccato.

Incident: typed text landed in other chats while the user was using
il PC. type/key/key_down senza target_identity esplicita
(hwnd+processo+titolo) sono rifiutati; foreground cambiato a meta'
digitazione = abort prima del chunk successivo, zero leak.
"""
from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import agent as agent_module  # noqa: E402
import muse_agent_input as input_module  # noqa: E402
from muse_contract import ContractError, validate_payload  # noqa: E402

TARGET = {"native_handle": 4242, "process_name": "notepad.exe",
          "title": "appunti.txt - Blocco note",
          "window_key": "hwnd:4242"}
BRAVE_CHAT = {"native_handle": 9999, "process_name": "brave.exe",
              "title": "Chat con Brio - Brave",
              "window_key": "hwnd:9999"}


def make_agent(tmp):
    return agent_module.LocalAgent(agent_module.Config(
        roots=[pathlib.Path(tmp)],
        runtime_dir=pathlib.Path(tmp) / "runtime",
        token="test-token-0123456789-abcdefghij", enable_input=True))


class TestKeyboardTargetLock(unittest.TestCase):
    def test_contract_requires_target(self):
        for payload in (
                {"action": "type", "text": "x",
                 "type_source": "keyboard"},
                {"action": "key", "key": "enter"},
                {"action": "key_down", "key": "a", "code": "KeyA"}):
            with self.assertRaises(ContractError):
                validate_payload(payload["action"], payload)
        # Alt+Tab dedicato resta esente (switcher verificato).
        validate_payload("key", {"action": "key", "key": "alt+tab"})
        validate_payload("type", {
            "action": "type", "text": "x", "type_source": "keyboard",
            "target_identity": TARGET})

    def test_no_target_and_brave_target_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = make_agent(tmp)
            local._foreground_probe_identity = lambda: dict(TARGET)
            with self.assertRaises(agent_module.AgentError) as ctx:
                local.type_text("ciao", None)
            self.assertEqual(ctx.exception.details["leak_chars"], 0)
            with self.assertRaises(agent_module.AgentError):
                local.type_text("ciao", BRAVE_CHAT)
            with self.assertRaises(agent_module.AgentError):
                local.press_key("enter", None)
            with self.assertRaises(agent_module.AgentError):
                local.key_button("a", "KeyA", True, None)
            # key_up/release sempre permessi (sicurezza).
            local._xdotool = lambda args: None
            with mock.patch.object(input_module.platform, "system",
                                   return_value="Linux"):
                self.assertEqual(
                    local.key_button("a", "KeyA", False, None), "a")

    def test_foreground_switch_mid_type_aborts_zero_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = make_agent(tmp)
            local.release_all_input = lambda: {"released": True}
            # before, before-first-chunk, chunk1 ok; then the user switches
            # alla chat Brave: abort PRIMA del chunk 2.
            # raise probe + before + before-first-chunk + chunk1 ok
            # v75 focus verify/retry adds raise+require probes
            # before typing: 7 target probes, then the switch.
            foregrounds = iter([dict(TARGET)] * 7 + [dict(BRAVE_CHAT)])
            local._foreground_probe_identity = lambda: next(foregrounds)
            sent = []

            def fake_run(command, **kwargs):
                sent.append(command[-1])
                return mock.Mock(returncode=0, stdout="", stderr="")

            with mock.patch.object(input_module.platform, "system",
                                   return_value="Linux"), \
                    mock.patch.object(input_module.shutil, "which",
                                      return_value="/usr/bin/xdotool"), \
                    mock.patch.object(input_module.subprocess, "run",
                                      side_effect=fake_run):
                with self.assertRaises(agent_module.AgentError) as ctx:
                    local.type_text("A" * 40, TARGET)
            details = ctx.exception.details
            self.assertEqual(details["kind"],
                             "target_foreground_changed")
            self.assertEqual(details["typed_chars"], 16)
            self.assertEqual(details["leak_chars"], 0)
            self.assertEqual(sent, ["A" * 16])  # niente dopo switch

    def test_type_ok_declares_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = make_agent(tmp)
            local.release_all_input = lambda: {"released": True}
            local._foreground_probe_identity = lambda: dict(TARGET)
            with mock.patch.object(input_module.platform, "system",
                                   return_value="Linux"), \
                    mock.patch.object(input_module.shutil, "which",
                                      return_value="/usr/bin/xdotool"), \
                    mock.patch.object(
                        input_module.subprocess, "run",
                        return_value=mock.Mock(
                            returncode=0, stdout="", stderr="")):
                result = local.type_text("ciao target", TARGET)
            self.assertEqual(result["typed_chars"], 11)
            self.assertEqual(result["target"]["native_handle"], 4242)
            self.assertIsNone(result["abort_reason"])
            self.assertEqual(result["leak_chars"], 0)


if __name__ == "__main__":
    unittest.main()
