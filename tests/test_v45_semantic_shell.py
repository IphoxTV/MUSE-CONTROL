"""Regressioni v45 semantic/shell: registro finestre, dedup/self,
budget Start/Edit/Desktop, Start fallback, set_value/selezione,
menu stale, AltTab MRU. Fixture comportamentali, niente Windows vero.
"""
from __future__ import annotations

import pathlib
import sys
import threading
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import muse_agent_semantic as semantic_module
import muse_agent_shell as shell_module
import muse_uia
from muse_agent_common import AgentError
from muse_agent_semantic import SemanticMixin
from muse_agent_shell import ShellMixin
from muse_agent_ui_tree import UiTreeMixin


def win(handle, title, **extra):
    return {"native_handle": handle, "title": title, "x": 0, "y": 0,
            "width": 800, "height": 600, "external": True,
            "movable": True, **extra}


class FakeUiTree(UiTreeMixin):
    def __init__(self, sequence):
        self.sequence = list(sequence)
        self._windows_enumeration_ok = True
        self._windows_total_seen = 0
        self._ui_tree_cached_at = 0.0
        self._ui_scanned_at = None
        self.state_lock = threading.Lock()
        self._last_external_window = None

    def list_windows(self):
        windows = self.sequence.pop(0) if self.sequence else []
        self._windows_total_seen = len(windows)
        return [dict(w) for w in windows]

    def desktop_files(self):
        return [{"name": "a.txt"}, {"name": "b.txt"}]


class TestWindowRegistryAgent(unittest.TestCase):
    def test_transient_under_1s_never_promoted_known_carried(self):
        a, b = win(11, "A"), win(22, "B")
        fake = FakeUiTree([[a], [a, b], [a, b], [a], []])
        # t=0,0.2,0.4: B transitoria <1s, mai Porta qui; A non ancora.
        self.assertEqual(fake._merge_windows([], now=0.0), [])
        titles = [w["title"] for w in fake._merge_windows([], now=0.2)]
        self.assertNotIn("B", titles)
        titles = [w["title"] for w in fake._merge_windows([], now=0.4)]
        self.assertNotIn("B", titles)
        # t=1.0: A promossa (span >=0,8), B assente e dimenticata.
        titles = [w["title"] for w in fake._merge_windows([], now=1.0)]
        self.assertEqual(titles, ["A"])
        # Scan transitorio senza A: resta carried, non azzerata.
        out = fake._merge_windows([], now=1.2)
        # (sequence esaurita -> lista vuota, enumerazione ok)
        self.assertEqual([w["title"] for w in out], ["A"])
        self.assertTrue(out[0]["carried_over"])
        self.assertEqual(fake._windows_registry_stats["windows_carried"], 1)

    def test_removal_hysteresis_and_enumeration_failure(self):
        a = win(11, "A")
        fake = FakeUiTree([[a], [a], [], [], []])
        fake._merge_windows([], now=0.0)
        self.assertEqual(
            [w["title"] for w in fake._merge_windows([], now=1.0)], ["A"])
        # 1a assenza-evidenza: carried. 2a dopo span >=0,8: rimossa.
        self.assertEqual(
            [w["title"] for w in fake._merge_windows([], now=1.2)], ["A"])
        self.assertEqual(fake._merge_windows([], now=2.2), [])
        # Enumerazione fallita non azzera le note.
        fake2 = FakeUiTree([[a], [a], []])
        fake2._merge_windows([], now=0.0)
        fake2._merge_windows([], now=1.0)
        fake2._windows_enumeration_ok = False
        out = fake2._merge_windows([], now=1.1)
        self.assertEqual([w["title"] for w in out], ["A"])
        self.assertTrue(out[0]["carried_over"])

    def test_v44_sequence_still_promotes_by_count(self):
        a, b = win(11, "A"), win(22, "B")
        fake = FakeUiTree([[a], [a, b], [a], [a]])
        results = [fake._merge_windows([]) for _ in range(4)]
        titles = [[w["title"] for w in r] for r in results]
        self.assertNotIn("B", titles[1])
        self.assertIn("A", titles[3])

    def test_present_counts_coherent(self):
        a = win(11, "A")
        fake = FakeUiTree([[a], [a]])
        cached = {"elements": [{"name": "x", "role": "Button"}],
                  "_uia_windows": []}
        fake._present_ui_tree(cached, stale=False)
        # Seconda presentazione immediata: A pending (span <0,8,
        # seen=2), conteggi total=shown+pending+cap coerenti.
        result = fake._present_ui_tree(cached, stale=False)
        self.assertEqual(result["windows_total"],
                         result["windows_shown"]
                         + result["windows_pending"]
                         + result["windows_cap_omitted"])
        self.assertEqual(result["desktop_total"], 2)
        self.assertEqual(result["desktop_shown"], 2)
        self.assertEqual(result["desktop_omitted"], 0)


class TestWindowRegistryUia(unittest.TestCase):
    def test_merge_registry_promotion_removal(self):
        a, b = win(11, "A"), win(22, "B")
        presented, registry, stats = muse_uia.merge_window_registry(
            [a], None, elapsed_s=0)
        self.assertEqual([w["title"] for w in presented], ["A"])
        # v47 B fresca handle/titolo: Porta qui subito.
        presented, registry, stats = muse_uia.merge_window_registry(
            [a, b], registry, elapsed_s=0.2)
        self.assertEqual([w["title"] for w in presented], ["A", "B"])
        self.assertEqual(stats["windows_pending"], 0)
        # B sparisce: promossa v47, carried con isteresi rimozione.
        presented, registry, _ = muse_uia.merge_window_registry(
            [a], registry, elapsed_s=0.2)
        self.assertEqual([w["title"] for w in presented], ["A", "B"])
        presented, registry, _ = muse_uia.merge_window_registry(
            [], registry, elapsed_s=0.2)
        self.assertEqual([w["title"] for w in presented], ["A", "B"])
        self.assertTrue(all(w["carried_over"] for w in presented))
        presented, registry, _ = muse_uia.merge_window_registry(
            [], registry, elapsed_s=1.0)
        self.assertEqual(presented, [])

    def test_partial_scan_never_zeroes_windows(self):
        previous = {
            "elements": [{"name": "Apri", "role": "MenuItem",
                          "source": "menu", "renderable": True}],
            "windows": [win(11, "A", registry_promoted=True,
                            registry_seen=3)],
            "diagnostics": {"renderable": 1},
        }
        partial = {"elements": [], "windows": [], "truncated": True,
                   "truncation_reasons": ["budget:menu"],
                   "diagnostics": {"renderable": 0}}
        merged = muse_uia.merge_partial_tree(
            partial, previous, previous_age_s=0.5)
        self.assertEqual([w["title"] for w in merged["windows"]], ["A"])
        self.assertTrue(merged["windows"][0]["carried_over"])

    def test_complete_scan_new_window_pending_known_kept(self):
        previous = {
            "elements": [{"name": "x", "role": "Button",
                          "renderable": True}],
            "windows": [win(11, "A", registry_promoted=True,
                            registry_seen=3)],
            "window_registry": [win(11, "A", registry_promoted=True,
                                    registry_seen=3)],
            "diagnostics": {"renderable": 1},
        }
        fresh = {"elements": [{"name": "y", "role": "Button",
                               "renderable": True}],
                 "windows": [win(11, "A"), win(22, "B")],
                 "truncated": False, "diagnostics": {"renderable": 1}}
        merged = muse_uia.merge_partial_tree(
            fresh, previous, previous_age_s=0.3)
        self.assertEqual([w["title"] for w in merged["windows"]],
                         ["A", "B"])
        self.assertEqual(
            merged["diagnostics"]["windows_pending"], 0)
        self.assertEqual(len(merged["window_registry"]), 2)


class TestDedupSelf(unittest.TestCase):
    def test_triplication_voce_suffix_prefixes(self):
        base = {"role": "MenuItem", "automation_id": "voce2",
                "native_handle": 99, "x": 10, "y": 20, "width": 180,
                "height": 24, "source": "menu", "patterns": ["Invoke"]}
        items = [dict(base, id="1", name="voce 1/2"),
                 dict(base, id="2", name="MenuItem: voce 2/2"),
                 dict(base, id="3", name="Button: MenuItem: voce")]
        deduped, removed = muse_uia.dedupe_elements(items)
        self.assertEqual(len(deduped), 1)
        self.assertEqual(removed, 2)
        self.assertEqual(deduped[0]["duplicate_count"], 2)
        agent_deduped, agent_removed = \
            UiTreeMixin._dedup_semantic_elements(items)
        self.assertEqual(len(agent_deduped), 1)
        self.assertEqual(agent_removed, 2)

    def test_zero_bounds_strong_identity_and_disjoint_distinct(self):
        base = {"role": "ListItem", "automation_id": "app1",
                "native_handle": 7, "x": 0, "y": 0, "width": 0,
                "height": 0, "source": "shell", "name": "App"}
        deduped, removed = muse_uia.dedupe_elements(
            [dict(base, id="1"), dict(base, id="2", name="App 2/2")])
        self.assertEqual((len(deduped), removed), (1, 1))
        # Stesso aid ma bounds validi disgiunti: controlli distinti.
        far = [dict(base, id="1", x=0, y=0, width=50, height=50),
               dict(base, id="2", x=500, y=500, width=50, height=50)]
        deduped, _ = muse_uia.dedupe_elements(far)
        self.assertEqual(len(deduped), 2)

    def test_edit_role_survives_custom_twin(self):
        items = [
            {"id": "1", "name": "Cerca", "role": "Custom",
             "automation_id": "search", "native_handle": 5,
             "x": 0, "y": 0, "width": 200, "height": 30,
             "source": "shell", "patterns": []},
            {"id": "2", "name": "Edit: Cerca", "role": "Edit",
             "automation_id": "search", "native_handle": 5,
             "x": 0, "y": 0, "width": 200, "height": 30,
             "source": "shell", "patterns": ["Value"]},
        ]
        deduped, removed = muse_uia.dedupe_elements(items)
        self.assertEqual((len(deduped), removed), (1, 1))
        self.assertEqual(deduped[0]["role"], "Edit")
        agent_deduped, _ = UiTreeMixin._dedup_semantic_elements(items)
        self.assertEqual(agent_deduped[0]["role"], "Edit")

    def test_self_excluded_always_unless_pinned(self):
        windows = [win(100, "MUSE//CONTROL - Brave",
                       is_control_window=True)]
        elements = [
            {"name": "Esegui", "role": "Button", "native_handle": 100,
             "source": "foreground"},
            {"name": "MUSE//CONTROL", "role": "Custom",
             "native_handle": 0, "source": "window"},
            {"name": "Apri", "role": "MenuItem", "native_handle": 200,
             "source": "menu"},
        ]
        kept, excluded = muse_uia.filter_self_elements(elements, windows)
        self.assertEqual([e["name"] for e in kept], ["Apri"])
        self.assertEqual(excluded, 2)
        kept, excluded = muse_uia.filter_self_elements(
            elements, windows, pinned_handle=100)
        self.assertIn("Esegui", [e["name"] for e in kept])
        kept2, excluded2 = UiTreeMixin._filter_self_elements(
            elements, windows, foreground_is_control=True)
        self.assertEqual([e["name"] for e in kept2], ["Apri"])
        self.assertEqual(excluded2, 2)

    def test_postprocess_counts_self_desktop_edit(self):
        result = muse_uia._postprocess_tree({
            "elements": [
                {"name": "MUSE//CONTROL", "role": "Custom",
                 "source": "window", "x": 0, "y": 0,
                 "width": 100, "height": 40},
                {"name": "Cerca", "role": "Edit", "source": "shell",
                 "automation_id": "search", "x": 0, "y": 0,
                 "width": 0, "height": 0, "offscreen": True,
                 "patterns": [], "patterns_known": True},
                {"name": "file.txt", "role": "ListItem",
                 "source": "desktop-list", "x": 0, "y": 50,
                 "width": 80, "height": 20, "patterns": ["Invoke"]},
            ],
            "windows": [win(100, "MUSE//CONTROL - Brave")],
            "desktop_omitted": 3,
            "desktop_omitted_unknown": True,
            "omitted_counts": {"desktop-list": 3},
        })
        self.assertEqual(result["self_excluded"], 1)
        self.assertEqual(result["desktop_list_shown"], 1)
        self.assertEqual(result["desktop_list_omitted"], 3)
        self.assertEqual(result["desktop_list_total"], 4)
        self.assertTrue(result["desktop_omitted_unknown"])
        self.assertEqual(
            result["raw_count"],
            result["element_count"] + result["duplicates_removed"]
            + result["self_excluded"]
            + result["desktop_list_omitted"])
        self.assertEqual(result["known_total"],
                         result["element_count"]
                         + result["omitted_total"])
        edit = [e for e in result["elements"] if e["role"] == "Edit"]
        self.assertEqual(len(edit), 1)
        self.assertTrue(edit[0]["renderable"])
        self.assertEqual(edit[0]["render_mode"], "list")
        self.assertTrue(edit[0]["editable_unknown"])


class TestBudgetShellScript(unittest.TestCase):
    def test_start_edit_priority_desktop_deferred_counted(self):
        script = muse_uia.build_worker_script()
        self.assertIn("Set-PhaseDeadline $budget 900 $foregroundReserve", script)
        self.assertIn("Set-PhaseDeadline $budget 600 100", script)
        self.assertIn("$priorityShells", script)
        self.assertIn("$deferredShells", script)
        # v47 Desktop prima di foreground/next, shell prioritaria prima.
        self.assertLess(script.index("foreach ($shell in $desktopShells)"),
                        script.index("Walk-Element $top.next_foreground"))
        self.assertIn("Add-Omitted", script)
        self.assertIn("desktop_omitted", script)
        self.assertIn("$isPriority", script)
        self.assertIn("keepEdit", script)
        self.assertIn("focusedIsSelf", script)
        self.assertIn("controlHandles", script)


class FakeSemantic(SemanticMixin, UiTreeMixin):
    def __init__(self):
        self.invalidated = 0
        self.calls = []
        self.tree_result = {"elements": [], "windows": []}
        class FakeUia:
            def resolve(self, **kw):
                return {"resolved": True, "verified": True,
                        "set_value_capable": True}
        self.uia_client = FakeUia()

    def _require_input(self):
        pass

    def _invalidate_ui_cache(self):
        self.invalidated += 1

    def raise_taskbar(self, monitor=None, allow_physical=False):
        return {"taskbar": "raised", "verified": True}

    def ui_tree(self, force=False):
        return self.tree_result


class TestStartFallback(unittest.TestCase):
    def test_semantic_fallback_no_key_down(self):
        fake = FakeSemantic()
        fake._start_open_now = lambda: False
        outcomes = [
            AgentError("no_pattern|Start", 409,
                       details={"kind": "no_pattern",
                                "ambiguous_action": False}),
            {"acted": True, "verified": True, "method": "invoke",
             "mouse_used": False, "keyboard_used": False},
        ]

        def invoke_once(name, role, aid, element_id, handle, **kw):
            fake.calls.append((name, role, aid, kw))
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        fake._semantic_invoke_once = invoke_once
        result = fake.semantic_invoke(
            "Start", "Custom", "", source="shell",
            allow_physical=False)
        self.assertTrue(result["verified"])
        self.assertEqual(result["fallback"], "semantic-start-identity")
        self.assertFalse(result["keyboard_used"])
        # Fallback semantico: StartButton, allow_physical False.
        self.assertEqual(fake.calls[1][:3],
                         ("Start", "Button", "StartButton"))
        self.assertFalse(fake.calls[1][3]["allow_physical"])
        self.assertGreaterEqual(fake.invalidated, 1)

    def test_no_fallback_if_start_already_toggled(self):
        fake = FakeSemantic()
        states = iter([False, True])
        fake._start_open_now = lambda: next(states)

        def invoke_once(*args, **kw):
            fake.calls.append(args)
            raise AgentError("no_pattern|Start", 409,
                             details={"kind": "no_pattern",
                                      "ambiguous_action": False})
        fake._semantic_invoke_once = invoke_once
        result = fake.semantic_invoke(
            "Start", "Button", "StartButton", source="shell")
        self.assertTrue(result["verified"])
        self.assertEqual(result["method"], "start-state-toggled")
        self.assertEqual(len(fake.calls), 1)  # niente doppio toggle


class TestSetValueSelect(unittest.TestCase):
    def _fake_with_client(self, client_result=None, client_exc=None):
        fake = FakeSemantic()

        class Client:
            def set_value(self, name, role, aid, text=None, **kw):
                if client_exc:
                    raise client_exc
                return client_result
        fake.uia_client = Client()
        return fake

    def test_foreground_changed_separate_from_verified(self):
        fake = self._fake_with_client({
            "acted": True, "method": "set-value", "verified": False,
            "value_verified": True, "foreground_changed": True,
            "foreground_before": 1, "foreground_after": 2})
        with mock.patch.object(semantic_module.platform, "system",
                               return_value="Windows"):
            result = fake.semantic_set_value(
                "Cerca", "Edit", "search", "ciao", element_id="e1")
        self.assertTrue(result["verified"])
        self.assertTrue(result["value_verified"])
        self.assertTrue(result["foreground_changed"])

    def test_verify_failed_rescue_only_if_value_verified(self):
        class Boom(Exception):
            kind = "verify_failed"
            details = {"value_verified": True,
                       "foreground_changed": True,
                       "foreground_before": 1, "foreground_after": 2}
        fake = self._fake_with_client(client_exc=Boom("foreground changed"))
        with mock.patch.object(semantic_module.platform, "system",
                               return_value="Windows"):
            result = fake.semantic_set_value(
                "Cerca", "Edit", "search", "ciao", element_id="e1")
        self.assertTrue(result["verified"])
        self.assertTrue(result["foreground_changed"])

    def test_select_auto_unique_editable_non_self(self):
        fake = FakeSemantic()
        fake.tree_result = {
            "windows": [win(100, "MUSE//CONTROL - Brave",
                            is_control_window=True)],
            "foreground_is_control": False,
            "elements": [
                {"name": "Cerca", "role": "Edit",
                 "automation_id": "self-search", "native_handle": 100,
                 "source": "foreground", "patterns": ["Value"],
                 "x": 0, "y": 0, "width": 100, "height": 30},
                {"name": "Cerca", "role": "Edit",
                 "automation_id": "search", "native_handle": 200,
                 "source": "shell", "patterns": ["Value"],
                 "x": 0, "y": 40, "width": 100, "height": 30,
                 "id": "e1"},
                # Duplicato stessa identita': non ambiguita'.
                {"name": "Edit: Cerca 2/2", "role": "Edit",
                 "automation_id": "search", "native_handle": 200,
                 "source": "shell", "patterns": ["Value"],
                 "x": 0, "y": 40, "width": 100, "height": 30,
                 "id": "e2"},
                {"name": "Cerca", "role": "Custom",
                 "automation_id": "custom", "native_handle": 300,
                 "source": "foreground", "patterns": [],
                 "x": 0, "y": 80, "width": 100, "height": 30},
            ],
        }
        selected = fake.semantic_select_field(
            {"name": "Cerca", "role": "Edit"})
        self.assertTrue(selected["selected"])
        self.assertEqual(selected["automation_id"], "search")
        self.assertTrue(selected["identity"]["proven_editable"])

    def test_select_ambiguous_distinct_fields_refused(self):
        fake = FakeSemantic()
        fake.tree_result = {"windows": [], "elements": [
            {"name": "Nome", "role": "Edit", "automation_id": "a",
             "native_handle": 1, "source": "foreground",
             "patterns": ["Value"], "x": 0, "y": 0,
             "width": 100, "height": 30, "id": "1"},
            {"name": "Nome", "role": "Edit", "automation_id": "b",
             "native_handle": 2, "source": "foreground",
             "patterns": ["Value"], "x": 0, "y": 50,
             "width": 100, "height": 30, "id": "2"},
        ]}
        with self.assertRaises(AgentError) as ctx:
            fake.semantic_select_field({"name": "Nome", "role": "Edit"})
        self.assertEqual(ctx.exception.details["kind"], "ambiguous")


class FakeShell(ShellMixin):
    def __init__(self):
        self.invalidated = 0
        self.press_calls = []

    def press_key(self, key, target_identity=None, _internal=False):
        self.press_calls.append(
            {"key": key, "target_identity": target_identity,
             "_internal": _internal})

    def _require_input(self):
        pass

    def _invalidate_ui_cache(self):
        self.invalidated += 1

    def _absolute_point(self, x, y, monitor=None):
        return (x, y)


class TestMenuStaleAltTab(unittest.TestCase):
    def test_dismiss_disarmed_invalidates_menu(self):
        fake = FakeShell()
        with mock.patch.object(shell_module.platform, "system",
                               return_value="Linux"):
            with self.assertRaises(AgentError) as ctx:
                fake.dismiss_shell(allow_physical=False)
        self.assertEqual(ctx.exception.details["kind"],
                         "physical_not_armed")
        self.assertEqual(fake.invalidated, 1)

    def test_context_menu_disarmed_invalidates(self):
        fake = FakeShell()
        with self.assertRaises(AgentError):
            fake.context_menu(10, 10, allow_physical=False)
        self.assertEqual(fake.invalidated, 1)

    def test_alt_tab_mru_toggle_return_previous(self):
        fake = FakeShell()
        a, b, c = win(11, "A"), win(22, "B"), win(33, "C")
        windows = [dict(a, foreground=True), b, c]
        # Storia: C poi A foreground; pick = precedente eleggibile.
        fake._alt_tab_record(33)
        fake._alt_tab_record(11)
        target = fake._alt_tab_pick(windows, 11)
        self.assertEqual(target["native_handle"], 33)
        # Switch verificato A->C: MRU [C,A]; ritorno = A, non B.
        fake._alt_tab_record(11)
        fake._alt_tab_record(33)
        windows2 = [a, b, dict(c, foreground=True)]
        target2 = fake._alt_tab_pick(windows2, 33)
        self.assertEqual(target2["native_handle"], 11)
        # Reverse: meno recente tra candidate.
        target3 = fake._alt_tab_pick(windows2, 33, reverse=True)
        self.assertIn(target3["native_handle"], (11, 22))



class TestLockedTargetGuardContract(unittest.TestCase):
    TARGET = {"native_handle": 200, "process_name": "notepad.exe",
              "title": "Note", "window_key": "hwnd:200"}

    def test_target_identity_exact_keys(self):
        ident = shell_module.target_identity(self.TARGET)
        self.assertEqual(
            set(ident),
            {"native_handle", "process_name", "title", "window_key"})
        self.assertEqual(ident["window_key"], "hwnd:200")

    def test_foreground_switch_mid_type_abort_zero_leak(self):
        # Foreground = target per il primo chunk, poi chat Brave:
        # il resto NON viene scritto (zero leak nelle altre chat).
        chat = {"native_handle": 999, "process_name": "brave.exe",
                "title": "WhatsApp - Brave", "window_key": "hwnd:999"}
        state = {"foreground": dict(self.TARGET)}
        writes = []

        def probe():
            return dict(state["foreground"])

        def writer(chunk):
            writes.append((state["foreground"]["native_handle"], chunk))
            state["foreground"] = dict(chat)  # switch dopo chunk 1
            return len(chunk)

        result = shell_module.type_chunks_with_locked_target(
            "abcdefghij", self.TARGET, probe, writer, chunk_size=4)
        self.assertEqual(writes, [(200, "abcd")])
        self.assertEqual(result["typed_chars"], 4)
        self.assertEqual(result["abort_reason"],
                         "foreground_is_browser_or_chat")
        self.assertEqual(result["target"]["window_key"], "hwnd:200")
        self.assertEqual(
            result["foreground_before"]["native_handle"], 200)
        self.assertEqual(
            result["foreground_after"]["native_handle"], 999)
        self.assertFalse(result["verified"])

    def test_type_refused_generic_or_forbidden_or_mismatch(self):
        writes = []
        for target, foreground, reason in (
                ({}, self.TARGET, "target_identity_missing_handle"),
                ({"native_handle": 200}, self.TARGET,
                 "target_identity_incomplete"),
                (self.TARGET,
                 {"native_handle": 999, "process_name": "brave",
                  "title": "MUSE//CONTROL", "window_key": "hwnd:999"},
                 "foreground_is_control"),
                (self.TARGET,
                 {"native_handle": 201, "process_name": "notepad",
                  "title": "Altro", "window_key": "hwnd:201"},
                 "foreground_changed"),
                (self.TARGET,
                 {"native_handle": 200, "process_name": "code",
                  "title": "Note", "window_key": "hwnd:200"},
                 "foreground_process_mismatch")):
            result = shell_module.type_chunks_with_locked_target(
                "ciao", target, lambda fg=foreground: fg,
                lambda chunk: writes.append(chunk))
            self.assertEqual(result["abort_reason"], reason)
            self.assertEqual(result["typed_chars"], 0)
        self.assertEqual(writes, [])

    def test_key_guard_and_internal_press_key_audit(self):
        result = shell_module.key_with_locked_target(
            "enter", self.TARGET, lambda: dict(self.TARGET),
            lambda key: None)
        self.assertTrue(result["verified"])
        self.assertEqual(result["typed_chars"], 0)
        # dismiss Esc + AltTab interni espliciti _internal=True.
        fake = FakeShell()
        with mock.patch.object(shell_module.platform, "system",
                               return_value="Linux"):
            fake.dismiss_shell(allow_physical=True)
            fake.alt_tab(allow_physical=True)
        self.assertEqual(
            [(c["key"], c["_internal"]) for c in fake.press_calls],
            [("escape", True), ("alt+tab", True)])
        # Audit sorgenti miei: nessun press_key senza _internal.
        for name in ("muse_agent_shell.py", "muse_agent_semantic.py",
                     "muse_agent_ui_tree.py", "muse_uia.py"):
            source = (ROOT / "src" / name).read_text()
            lines = source.splitlines()
            for index, line in enumerate(lines):
                if "self.press_key(" in line:
                    window = "\n".join(lines[index:index + 2])
                    self.assertIn("_internal=True", window,
                                  (name, line))

    def test_semantic_set_value_contract_no_type_fallback(self):
        fake = FakeSemantic()

        class Client:
            def set_value(self, name, role, aid, text=None, **kw):
                return {"acted": True, "method": "set-value",
                        "verified": False, "value_verified": True,
                        "foreground_changed": True,
                        "foreground_before": 1, "foreground_after": 2,
                        "keyboard_used": True}
        fake.uia_client = Client()
        with mock.patch.object(semantic_module.platform, "system",
                               return_value="Windows"):
            result = fake.semantic_set_value(
                "Cerca", "Edit", "search", "ciao", element_id="e1",
                native_handle=200)
            # Senza identita' esplicita: rifiuto, mai auto/type.
            with self.assertRaises(AgentError) as ctx:
                fake.semantic_set_value("", "Edit", "", "ciao")
        self.assertTrue(result["verified"])
        self.assertFalse(result["keyboard_used"])
        self.assertEqual(result["typed_chars"], 4)
        self.assertEqual(result["abort_reason"], "")
        self.assertEqual(result["target"]["native_handle"], 200)
        self.assertEqual(result["target"]["window_key"], "hwnd:200")
        self.assertEqual(
            result["foreground_before"]["native_handle"], 1)
        self.assertEqual(
            result["foreground_after"]["native_handle"], 2)
        self.assertEqual(ctx.exception.details["abort_reason"],
                         "target_identity_missing")
        self.assertEqual(ctx.exception.details["typed_chars"], 0)

    def test_select_auto_excludes_chat_foreground(self):
        fake = FakeSemantic()
        fake.tree_result = {
            "windows": [dict(win(999, "WhatsApp - Brave"),
                             foreground=True,
                             process_name="brave.exe")],
            "foreground_is_control": False,
            "elements": [
                {"name": "Messaggio", "role": "Edit",
                 "automation_id": "chat", "native_handle": 999,
                 "source": "foreground", "patterns": ["Value"],
                 "x": 0, "y": 0, "width": 100, "height": 30,
                 "id": "chat1"},
                {"name": "Messaggio", "role": "Edit",
                 "automation_id": "note", "native_handle": 200,
                 "source": "shell", "patterns": ["Value"],
                 "x": 0, "y": 40, "width": 100, "height": 30,
                 "id": "note1"},
            ],
        }
        selected = fake.semantic_select_field(
            {"name": "Messaggio", "role": "Edit"})
        self.assertEqual(selected["automation_id"], "note")
        self.assertEqual(selected["target"]["window_key"], "hwnd:200")
        self.assertEqual(selected["typed_chars"], 0)
        self.assertEqual(selected["abort_reason"], "")


if __name__ == "__main__":
    unittest.main()
