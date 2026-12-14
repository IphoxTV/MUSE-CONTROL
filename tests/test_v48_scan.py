#!/usr/bin/env python3
"""Regressioni v48 fronte scan server (batteria v47 punti 5,7).

Cache stale v47: self-scan ricorsivo duplicati voce 1/2-2/2,
Desktop 0/14, Start fallback not_visible, Edit self resolve fail.
Causa: cache vecchia che bypassava esclusioni/dedup in
presentazione. Fix: schema/identita' cache versionati e invalidati,
mai controlli self da stale-cache (solo windows Porta qui/metadata
dichiarati, elementi vuoti o filtrati+dedup), filtro self anche in
postprocess/merge/presentazione, dedup marker, conti Desktop fonte
unica, Start shell/fallback azionabile, resolve Edit non-self.
"""
import copy
import json
import pathlib
import sys
import threading
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))
import muse_uia as uia  # noqa: E402
from muse_agent_ui_tree import UiTreeMixin  # noqa: E402

WORKER = (SRC / "muse_uia_worker.ps1").read_text(encoding="utf-8")
FIXTURE = json.loads(
    (ROOT / "tests/fixtures/scan_replay_stale_v47.json").read_text())
STALE = FIXTURE["stale_cache"]


def invariant(test, result):
    test.assertEqual(
        result["raw_count"],
        result["element_count"] + result["duplicates_removed"]
        + result["self_excluded"] + result["desktop_list_omitted"])
    test.assertEqual(
        result["desktop_list_total"],
        result["desktop_list_shown"] + result["desktop_list_omitted"])
    shown = sum(1 for e in result["elements"]
                if e.get("source") == "desktop-list")
    test.assertEqual(result["desktop_list_shown"], shown)


class FakePresent(UiTreeMixin):
    def __init__(self, windows=None, desktop=None):
        self._ui_tree_cached_at = time.monotonic() - 5
        self._ui_scanned_at = time.time() - 5
        self.state_lock = threading.Lock()
        self._last_external_window = None
        self._ui_tree_cache = None
        self._windows_enumeration_ok = True
        self._windows = windows if windows is not None else [
            {"title": "MUSE//CONTROL v55", "native_handle": 999,
             "is_control_window": True, "foreground": True,
             "x": 0, "y": 0, "width": 1200, "height": 800},
            {"title": "Blocco note", "native_handle": 555,
             "foreground": False, "x": 100, "y": 100,
             "width": 800, "height": 600}]
        self._desktop = desktop or []

    def desktop_files(self):
        return list(self._desktop)

    def list_windows(self):
        return copy.deepcopy(self._windows)


class V48StaleCacheUia(unittest.TestCase):
    def test_old_cache_presented_empty_windows_metadata_only(self):
        presented = uia.UIAClient._present(
            copy.deepcopy(STALE), stale=True, age=5.0,
            source="stale-cache")
        self.assertEqual(presented["elements"], [])
        self.assertTrue(presented["cache_invalidated"])
        self.assertEqual(presented["cache_invalidated_dropped"], 7)
        self.assertIn("schema", presented["cache_invalidated_reason"])
        # Porta qui/metadata dichiarati sopravvivono.
        self.assertEqual(
            {w["title"] for w in presented["windows"]},
            {"MUSE//CONTROL v47", "Blocco note"})
        self.assertFalse(presented["scan_complete"])
        invariant(self, presented)

    def test_old_cache_never_served_fresh_scan_instead(self):
        fresh = {
            "supported": True, "elements": [{
                "id": "n1", "name": "Apri", "role": "MenuItem",
                "automation_id": "", "source": "menu",
                "x": 10, "y": 10, "width": 160, "height": 24,
                "enabled": True, "offscreen": False,
                "patterns": ["Invoke"]}],
            "windows": copy.deepcopy(STALE["windows"]),
            "foreground_is_control": True, "control_handles": [999],
            "desktop_list_total": 14, "desktop_list_shown": 0,
            "desktop_list_omitted": 14,
        }
        client = uia.UIAClient(
            is_windows=True, fresh_ttl=60, stale_ttl=120,
            hard_stale_ttl=180, request_timeout=5, tree_timeout=5,
            one_shot_runner=lambda req, timeout: copy.deepcopy(fresh))
        client._cache = copy.deepcopy(STALE)
        client._cached_at = client._clock()
        client._disabled_until = client._clock() + 60  # one-shot path
        result = client.tree()
        self.assertEqual(result["source"], "one-shot")
        self.assertEqual(
            [e["display_name"] for e in result["elements"]], ["Apri"])
        self.assertEqual(result["scan_schema"],
                         uia.SCAN_SCHEMA_VERSION)
        self.assertTrue(uia._cache_identity_valid(result))
        invariant(self, result)
        status = client.status()
        self.assertTrue(status["cache_valid"])
        self.assertEqual(status["cache_schema"],
                         uia.SCAN_SCHEMA_VERSION)

    def test_current_schema_stale_cache_filtered_dedup(self):
        # Cache corrente ma avvelenata dopo lo store: presentazione
        # ri-filtra self, deduplica marker e riconta.
        poisoned = uia._postprocess_tree({
            "elements": [{
                "id": "ok", "name": "Apri", "role": "MenuItem",
                "source": "menu", "x": 10, "y": 10, "width": 160,
                "height": 24, "patterns": ["Invoke"]}],
            "windows": copy.deepcopy(STALE["windows"]),
            "foreground_is_control": True, "control_handles": [999],
            "monitors": copy.deepcopy(STALE["monitors"]),
            "desktop_list_total": 14, "desktop_list_shown": 0,
            "desktop_list_omitted": 14})
        poisoned["elements"] = copy.deepcopy(STALE["elements"])
        presented = uia.UIAClient._present(
            poisoned, stale=True, age=5.0, source="stale-cache")
        names = sorted(e["display_name"]
                       for e in presented["elements"])
        self.assertEqual(
            names, FIXTURE["expect_after_sanitize"]["names"])
        self.assertGreaterEqual(
            presented["self_excluded"],
            FIXTURE["expect_after_sanitize"]["self_excluded_at_least"])
        self.assertEqual(presented["desktop_list_total"], 14)
        self.assertEqual(presented["desktop_list_shown"], 0)
        self.assertEqual(presented["desktop_list_omitted"], 14)
        invariant(self, presented)
        start = next(e for e in presented["elements"]
                     if e["display_name"] == "Start")
        self.assertTrue(start["renderable"])
        self.assertEqual(start["render_mode"], "list")
        self.assertTrue(start["actionable"])
        edit = next(e for e in presented["elements"]
                    if e["display_name"] == "Cerca")
        self.assertEqual(edit["automation_id"], "searchBox")
        self.assertTrue(edit["renderable"])
        self.assertTrue(edit["actionable"])


class V48PostprocessDesktopDedup(unittest.TestCase):
    def test_postprocess_desktop_declared_total_kept(self):
        result = uia._postprocess_tree({
            "elements": [{
                "id": "d1", "name": "file.txt", "role": "ListItem",
                "source": "desktop-list", "x": 20, "y": 20,
                "width": 90, "height": 80,
                "patterns": ["SelectionItem"]}],
            "windows": [],
            "desktop_list_total": 14, "desktop_list_shown": 1,
            "desktop_list_omitted": 13})
        self.assertEqual(
            (result["desktop_list_shown"],
             result["desktop_list_omitted"],
             result["desktop_list_total"]), (1, 13, 14))
        invariant(self, result)
        # Solo totale dichiarato: omitted derivato una volta.
        result = uia._postprocess_tree({
            "elements": [], "windows": [],
            "desktop_list_total": 14, "desktop_list_shown": 0})
        self.assertEqual(
            (result["desktop_list_shown"],
             result["desktop_list_omitted"],
             result["desktop_list_total"]), (0, 14, 14))

    def test_dedup_marker_zero_bounds_both_layers(self):
        items = [
            {"id": "1", "name": "voce 1/2", "role": "MenuItem",
             "automation_id": "", "source": "menu", "x": 0, "y": 0,
             "width": 0, "height": 0, "patterns": ["Invoke"]},
            {"id": "2", "name": "Button: MenuItem: voce 2/2",
             "role": "MenuItem", "automation_id": "",
             "source": "menu", "x": 0, "y": 0, "width": 0,
             "height": 0, "patterns": ["Invoke"]},
            # Omonimi piani zero-bounds: distinti, mai fusi.
            {"id": "3", "name": "Nuovo", "role": "MenuItem",
             "automation_id": "", "source": "menu", "x": 0, "y": 0,
             "width": 0, "height": 0, "patterns": ["Invoke"]},
            {"id": "4", "name": "Nuovo", "role": "MenuItem",
             "automation_id": "", "source": "menu", "x": 0, "y": 0,
             "width": 0, "height": 0, "patterns": ["Invoke"]},
            # Marker ma bounds validi disgiunti: distinti.
            {"id": "5", "name": "Capitolo 1/2", "role": "ListItem",
             "automation_id": "", "source": "foreground",
             "x": 0, "y": 0, "width": 100, "height": 24,
             "patterns": ["Invoke"]},
            {"id": "6", "name": "Capitolo 2/2", "role": "ListItem",
             "automation_id": "", "source": "foreground",
             "x": 0, "y": 200, "width": 100, "height": 24,
             "patterns": ["Invoke"]},
        ]
        deduped, removed = uia.dedupe_elements(copy.deepcopy(items))
        self.assertEqual((len(deduped), removed), (5, 1))
        voce = [e for e in deduped if e["display_name"] == "voce"]
        self.assertEqual(len(voce), 1)
        agent_deduped, agent_removed = \
            UiTreeMixin._dedup_semantic_elements(copy.deepcopy(items))
        self.assertEqual((len(agent_deduped), agent_removed), (5, 1))
        self.assertEqual(
            [e["display_name"] for e in agent_deduped].count("voce"), 1)

    def test_merge_carry_self_and_duplicate_filtered(self):
        previous = uia._postprocess_tree({
            "elements": [
                {"id": "p1", "name": "voce", "role": "MenuItem",
                 "source": "menu", "x": 0, "y": 0, "width": 0,
                 "height": 0, "patterns": ["Invoke"]},
                {"id": "p2", "name": "Esegui", "role": "Button",
                 "automation_id": "wsRun", "native_handle": 999,
                 "source": "foreground", "x": 10, "y": 10,
                 "width": 100, "height": 24, "patterns": ["Invoke"]}],
            "windows": copy.deepcopy(STALE["windows"]),
            "truncated": True})
        # Il previous pulito non ha self; avvelenalo come una
        # cache vecchia che lo conteneva gia'.
        previous["elements"].append({
            "id": "p2", "name": "Esegui", "role": "Button",
            "automation_id": "wsRun", "native_handle": 999,
            "source": "foreground", "x": 10, "y": 10, "width": 100,
            "height": 24, "patterns": ["Invoke"],
            "display_name": "Esegui", "renderable": True})
        new = uia._postprocess_tree({
            "elements": [{
                "id": "n1", "name": "Button: voce 2/2",
                "role": "Button", "source": "foreground",
                "x": 10, "y": 10, "width": 100, "height": 20,
                "patterns": ["Invoke"]}],
            "windows": copy.deepcopy(STALE["windows"]),
            "foreground_is_control": True, "control_handles": [999],
            "truncated": True,
            "truncation_reasons": ["budget:menu"]})
        merged = uia.merge_partial_tree(new, previous,
                                        previous_age_s=1.0)
        names = [e["display_name"] for e in merged["elements"]]
        self.assertEqual(names, ["voce"])
        self.assertGreaterEqual(merged["self_excluded"], 1)
        invariant(self, merged)

    def test_merge_identity_change_no_carry(self):
        previous = uia._postprocess_tree({
            "elements": [{
                "id": "p1", "name": "Voce", "role": "MenuItem",
                "source": "menu", "x": 10, "y": 10, "width": 160,
                "height": 24, "patterns": ["Invoke"]}],
            "windows": [], "monitors": [
                {"left": 0, "top": 0, "width": 1920, "height": 1080}],
            "truncated": True})
        new = uia._postprocess_tree({
            "elements": [], "windows": [], "monitors": [
                {"left": 0, "top": 0, "width": 2560, "height": 1440}],
            "truncated": True,
            "truncation_reasons": ["budget:menu"]})
        merged = uia.merge_partial_tree(new, previous,
                                        previous_age_s=1.0)
        self.assertEqual(merged["elements"], [])
        self.assertIn("monitor",
                      merged["diagnostics"]["identity_changed"])


class V48AgentPresent(unittest.TestCase):
    def test_agent_old_cache_from_cache_emptied(self):
        fake = FakePresent(desktop=[{"name": "a.txt"}])
        # Registro Porta qui gia' promosso (poll precedenti).
        fake._window_registry = {
            w["native_handle"]: {
                "seen": 4, "absent": 0, "promoted": True,
                "first_seen_at": time.monotonic() - 5,
                "absent_since": None,
                "last_seen_at": time.monotonic() - 1,
                "win": dict(w)}
            for w in fake._windows}
        cache = copy.deepcopy(STALE)
        fake._ui_tree_cache = cache
        result = fake._present_ui_tree(
            cache, stale=True, from_cache=True)
        self.assertEqual(result["elements"], [])
        self.assertTrue(result["cache_invalidated"])
        self.assertIsNone(fake._ui_tree_cache)
        # Porta qui e Desktop file freschi restano.
        self.assertIn("Blocco note",
                      [w["title"] for w in result["windows"]])
        self.assertEqual(result["desktop_files_total"], 1)
        self.assertEqual(result["desktop_total"], 1)
        self.assertEqual(result["desktop_omitted"], 0)
        self.assertEqual(result["desktop_list_total"], 14)
        invariant(self, result)

    def test_agent_current_stale_sanitized_desktop_single_source(self):
        fake = FakePresent(desktop=[{"name": "a.txt"},
                                    {"name": "b.txt"}])
        cache = copy.deepcopy(STALE)
        cache["scan_schema"] = 51
        cache["scan_identity"] = {
            "schema": 51, "control_handles": [999],
            "monitors": [[0, 0, 1920, 1080]]}
        result = fake._present_ui_tree(
            cache, stale=True, from_cache=True)
        names = sorted(
            UiTreeMixin._clean_display_label(e)
            for e in result["elements"])
        self.assertEqual(names, ["Apri", "Cerca", "Start"])
        # File Desktop (2) e Desktop UIA (0/14) mai mescolati.
        self.assertEqual(
            (result["desktop_shown"], result["desktop_total"],
             result["desktop_omitted"]), (2, 2, 0))
        self.assertEqual(
            (result["desktop_list_shown"],
             result["desktop_list_omitted"],
             result["desktop_list_total"]), (0, 14, 14))
        invariant(self, result)
        start = next(e for e in result["elements"]
                     if e.get("automation_id") == "StartButton")
        self.assertTrue(start["renderable"])
        self.assertEqual(start["render_mode"], "list")
        self.assertTrue(start["actionable"])
        edit = next(e for e in result["elements"]
                    if e.get("automation_id") == "searchBox")
        self.assertTrue(edit["renderable"])
        self.assertTrue(edit["actionable"])

    def test_agent_control_identity_change_invalidates(self):
        fake = FakePresent(windows=[
            {"title": "MUSE//CONTROL v55", "native_handle": 1000,
             "is_control_window": True, "foreground": True,
             "x": 0, "y": 0, "width": 1200, "height": 800}])
        cache = copy.deepcopy(STALE)
        cache["scan_schema"] = 51
        cache["scan_identity"] = {
            "schema": 51, "control_handles": [999]}
        result = fake._present_ui_tree(
            cache, stale=True, from_cache=True)
        self.assertEqual(result["elements"], [])
        self.assertIn("controllo",
                      result["cache_invalidated_reason"])


class V48StartEditResolve(unittest.TestCase):
    def test_start_edit_renderable_any_scope(self):
        deduped, _ = uia.dedupe_elements([
            {"id": "s", "name": "Start", "role": "Custom",
             "automation_id": "", "source": "foreground",
             "x": 0, "y": 0, "width": 0, "height": 0,
             "enabled": True, "offscreen": True, "patterns": []},
            {"id": "e", "name": "Cerca", "role": "Edit",
             "automation_id": "searchBox", "source": "foreground",
             "x": 0, "y": 0, "width": 0, "height": 0,
             "enabled": True, "offscreen": True, "patterns": []},
        ])
        self.assertEqual(len(deduped), 2)
        for item in deduped:
            self.assertTrue(item["renderable"], item)
            self.assertEqual(item["render_mode"], "list")
            self.assertTrue(item["actionable"], item)

    def test_expected_bounds_never_from_self(self):
        client = uia.UIAClient(is_windows=True)
        tree = uia._postprocess_tree({
            "elements": [{
                "id": "ok", "name": "Cerca", "role": "Edit",
                "automation_id": "searchBox", "native_handle": 555,
                "source": "next-foreground", "x": 300, "y": 40,
                "width": 240, "height": 30, "patterns": ["Value"]}],
            "windows": copy.deepcopy(STALE["windows"]),
            "foreground_is_control": True, "control_handles": [999]})
        tree["elements"].append({
            "id": "self", "name": "Cerca", "role": "Edit",
            "automation_id": "wsSearch", "native_handle": 999,
            "source": "foreground", "x": 10, "y": 50,
            "width": 240, "height": 30, "patterns": ["Value"]})
        client._cache = tree
        client._cached_at = client._clock()
        bounds = client._expected_bounds(
            name="Cerca", role="Edit", automation_id="",
            element_id="")
        self.assertEqual(bounds.get("expected_x"), 300)

    def test_worker_start_edit_contracts(self):
        # Schema/Desktop dichiarati dal worker, fonte unica.
        self.assertIn("scan_schema = 51", WORKER)
        self.assertIn("desktop_list_total =", WORKER)
        self.assertIn("desktop_list_shown =", WORKER)
        self.assertIn("desktop_list_omitted =", WORKER)
        # Resolve Edit non-self: guardia antenati controllo,
        # element_id stale non blocca il campo non-self omonimo.
        self.assertIn("controlHandles = @($top.control_handles)",
                      WORKER)
        self.assertIn("resolve Edit non-self", WORKER)
        self.assertIn("Get-AncestorHandles $item", WORKER)
        # Start/Edit fallback: rescan manuale limitato per twin
        # riclassificati e match Start da source shell.
        self.assertIn("manual-rescan-error", WORKER)
        self.assertIn("$search.source -in @('shell','taskbar')",
                      WORKER)
        self.assertIn("[string]$params.source -in @('shell','taskbar')",
                      WORKER)


if __name__ == "__main__":
    unittest.main(verbosity=2)
