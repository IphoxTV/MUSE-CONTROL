#!/usr/bin/env python3
"""Test mirati v49: WARN audit capture/media/selftest (report 18-09-31).

- Capture: frame cached eta' 19.908 ms DXGI fps 13,8 = desktop statico
  riverificato (static_verified, non stale) con evidenza; senza
  riverifica resta stale_unverified. Regressione cache JPEG processata
  che congelava content_static/cache_revalidated=False. force_fresh
  one-shot dichiarato, mai fallback.
- Media: WASAPI Altoparlanti Razer channels=3 volume=96 peak valido
  con metadata_ok=False muto -> metadata_ok ricalcolato dai richiesti,
  opzionali mancanti = warning nominati, errori sempre nominati.
- Selftest: one-click quick senza input/app/screenshot, report
  json/html/txt prodotto e leggibile da selftest_status anche in fail.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import muse_capture as cap
import muse_media as media
import muse_workspace as workspace


def fake_raw(engine=cap.ENGINE_DXGI, **kwargs):
    width, height = 64, 48
    return cap.RawFrame(
        bgra=bytes([30, 60, 90, 255]) * (width * height),
        width=width, height=height, left=1920, top=-156,
        engine=engine, device_name=r"\\.\DISPLAY1",
        primary=False,
        monitors=(cap.MonitorInfo(1, r"\\.\DISPLAY1", False,
                                  1920, -156, width, height),),
        **kwargs)


STATIC_EXTRA = {
    "content_static": True, "cache_revalidated": True,
    "cache_verified_age_ms": 0.0,
    "freshness_evidence": "dxgi_acquire_timeout_no_change",
}


class CaptureFreshnessTest(unittest.TestCase):
    def test_age_19908_static_verified_is_not_stale(self):
        verdict = cap.frame_freshness(
            True, 19908.24, True, True, 0.0,
            "dxgi_acquire_timeout_no_change")
        self.assertEqual(verdict["frame_freshness"], "static_verified")
        self.assertTrue(verdict["static_verified"])
        self.assertFalse(verdict["content_stale"])
        self.assertEqual(verdict["freshness_evidence"],
                         "dxgi_acquire_timeout_no_change")

    def test_age_19908_without_revalidation_is_stale(self):
        for args in [(True, 19908.24, True, False, None),
                     (True, 19908.24, False, False, None),
                     (True, 19908.24, True, True, 60_000.0)]:
            verdict = cap.frame_freshness(*args)
            self.assertEqual(verdict["frame_freshness"],
                             "stale_unverified", args)
            self.assertTrue(verdict["content_stale"], args)
            self.assertFalse(verdict["static_verified"], args)

    def test_fresh_and_cached_recent(self):
        self.assertEqual(
            cap.frame_freshness(False, 0.0)["frame_freshness"], "fresh")
        recent = cap.frame_freshness(True, 120.0, False, True, 0.0)
        self.assertEqual(recent["frame_freshness"], "cached_recent")
        self.assertFalse(recent["content_stale"])

    def test_dxgi_cached_meta_revalidates_every_serve(self):
        session = object.__new__(cap._DxgiSession)
        session._cache = b"x"
        session._cache_at = time.monotonic() - 19.908
        session._cache_verified_at = session._cache_at
        session._last_protected = False
        session._content_version = 7
        session.output_match = "device_name"
        session.monitor = cap.MonitorInfo(
            1, r"\\.\DISPLAY1", False, 1920, -156, 1920, 1080)
        for _ in range(2):  # anche il secondo serve ravvicinato
            meta = session._cached_meta(0)
            self.assertTrue(meta["content_static"])
            self.assertTrue(meta["cache_revalidated"])
            self.assertEqual(meta["cache_verified_age_ms"], 0.0)
            self.assertEqual(meta["frame_freshness"], "static_verified")
            self.assertFalse(meta["content_stale"])
            self.assertGreater(meta["frame_age_ms"], 19_000)

    def test_process_raw_frame_static_info(self):
        raw = fake_raw(frame_cached=True, frame_age_ms=19908.24,
                       content_version=3, extra=dict(STATIC_EXTRA))
        result = cap.process_raw_frame(raw, cap.CaptureRequest())
        info = result.info
        self.assertEqual(info["frame_freshness"], "static_verified")
        self.assertTrue(info["static_verified"])
        self.assertFalse(info["content_stale"])
        self.assertTrue(info["content_static"])
        self.assertTrue(info["cache_revalidated"])
        self.assertEqual(info["freshness_evidence"],
                         "dxgi_acquire_timeout_no_change")

    def test_processed_jpeg_cache_does_not_freeze_freshness(self):
        # Regressione audit v48: primo frame fresco processato e
        # memorizzato; il serve cached successivo riusava quel JPEG
        # con content_static/cache_revalidated=False congelati.
        raws = iter([
            fake_raw(frame_cached=False, frame_age_ms=0.0,
                     content_version=3,
                     extra={"content_static": False,
                            "cache_revalidated": False,
                            "cache_verified_age_ms": 0.0,
                            "freshness_evidence":
                                "dxgi_frame_acquisito_ora"}),
            fake_raw(frame_cached=True, frame_age_ms=19908.24,
                     content_version=3, extra=dict(STATIC_EXTRA)),
        ])
        state = cap.WorkerState(raw_provider=lambda req: next(raws))
        first = cap.handle_request({"monitor": "1"}, state)
        self.assertTrue(first["ok"], first)
        self.assertEqual(first["info"]["frame_freshness"], "fresh")
        second = cap.handle_request({"monitor": "1"}, state)
        self.assertTrue(second["ok"], second)
        info = second["info"]
        self.assertTrue(info["jpeg_cached"])
        self.assertTrue(info["frame_cached"])
        self.assertEqual(info["frame_age_ms"], 19908.24)
        self.assertTrue(info["content_static"])
        self.assertTrue(info["cache_revalidated"])
        self.assertEqual(info["frame_freshness"], "static_verified")
        self.assertFalse(info["content_stale"])

    def test_metrics_static_verified_stream_is_live(self):
        metrics = cap.FrameMetrics()
        snap = None
        for i in range(4):
            snap = metrics.record(
                110.0, 61474, cap.ENGINE_DXGI, False, None,
                now=100.0 + i / 13.8, frame_cached=True,
                content_age_ms=19908.24, static_verified=True)
        self.assertAlmostEqual(snap["fps"], 13.8, delta=0.2)
        self.assertTrue(snap["stream_fresh"])
        self.assertTrue(snap["static_verified"])
        self.assertFalse(snap["content_stale"])
        stale = cap.FrameMetrics()
        snap = stale.record(110.0, 61474, cap.ENGINE_DXGI, False, None,
                            now=100.0, frame_cached=True,
                            content_age_ms=19908.24,
                            static_verified=False)
        self.assertFalse(snap["stream_fresh"])
        self.assertTrue(snap["content_stale"])

    def test_force_fresh_request_roundtrip(self):
        request = cap.CaptureRequest(force_fresh=True)
        self.assertTrue(request.as_dict()["force_fresh"])
        clone = cap.CaptureRequest.from_dict(request.as_dict())
        self.assertTrue(clone.force_fresh)
        self.assertFalse(cap.CaptureRequest().force_fresh)

    def test_force_fresh_gdi_declared_not_fallback(self):
        state = cap.WorkerState()
        static_raw = fake_raw(frame_cached=True, frame_age_ms=19908.24,
                              extra=dict(STATIC_EXTRA))
        state._capture_dxgi = lambda req: static_raw
        fresh_raw = fake_raw(engine=cap.ENGINE_GDI)
        old_windows, old_gdi, old_monitors = (
            cap.IS_WINDOWS, cap._capture_gdi, cap.list_monitors)
        old_order = cap.engine_order
        cap.engine_order = lambda e, f, plat: [cap.ENGINE_DXGI]
        cap.IS_WINDOWS = True
        cap._capture_gdi = lambda req, monitors: fresh_raw
        cap.list_monitors = lambda: list(static_raw.monitors)
        try:
            raw = state.capture_raw(
                cap.CaptureRequest(force_fresh=True))
        finally:
            cap.IS_WINDOWS, cap._capture_gdi, cap.list_monitors = (
                old_windows, old_gdi, old_monitors)
            cap.engine_order = old_order
        self.assertEqual(raw.engine, cap.ENGINE_GDI)
        self.assertTrue(raw.extra["force_fresh_used"])
        self.assertFalse(raw.extra["fallback_used"])
        self.assertEqual(raw.extra["dxgi_frame_age_ms"], 19908.24)
        self.assertTrue(raw.extra["dxgi_cache_revalidated"])
        result = cap.process_raw_frame(
            raw, cap.CaptureRequest(force_fresh=True))
        self.assertFalse(result.info["fallback_used"])
        self.assertEqual(result.info["frame_freshness"], "fresh")
        self.assertTrue(result.info["force_fresh_used"])

    def test_force_fresh_gdi_failure_keeps_static_verified(self):
        state = cap.WorkerState()
        static_raw = fake_raw(frame_cached=True, frame_age_ms=19908.24,
                              extra=dict(STATIC_EXTRA))
        state._capture_dxgi = lambda req: static_raw

        def broken_gdi(req, monitors):
            raise cap.CaptureError("GDI rotto", "gdi_error")
        old_windows, old_gdi, old_monitors = (
            cap.IS_WINDOWS, cap._capture_gdi, cap.list_monitors)
        old_order = cap.engine_order
        cap.engine_order = lambda e, f, plat: [cap.ENGINE_DXGI]
        cap.IS_WINDOWS = True
        cap._capture_gdi = broken_gdi
        cap.list_monitors = lambda: list(static_raw.monitors)
        try:
            raw = state.capture_raw(
                cap.CaptureRequest(force_fresh=True))
        finally:
            cap.IS_WINDOWS, cap._capture_gdi, cap.list_monitors = (
                old_windows, old_gdi, old_monitors)
            cap.engine_order = old_order
        self.assertEqual(raw.engine, cap.ENGINE_DXGI)
        self.assertFalse(raw.extra["force_fresh_used"])
        self.assertIn("statico verificato",
                      raw.extra["force_fresh_error"])
        result = cap.process_raw_frame(
            raw, cap.CaptureRequest(force_fresh=True))
        self.assertEqual(result.info["frame_freshness"],
                         "static_verified")
        self.assertFalse(result.info["content_stale"])


RAZER = {
    "device_name": "Altoparlanti (Razer Barracuda X 2.4)",
    "channels": 3, "volume_scalar": 0.96, "muted": False,
    "device_state": 1, "device_id": None, "channel_peaks": None,
}


class MediaMetadataTest(unittest.TestCase):
    def test_razer_required_complete_optional_missing_is_ok(self):
        verdict = media._audio_metadata_assessment(
            dict(RAZER),
            helper_warnings=["channel_peaks: GetChannelsPeakValues "
                             "hr=0x80004005"])
        self.assertTrue(verdict["metadata_ok"], verdict)
        self.assertEqual(verdict["metadata_errors"], [])
        self.assertEqual(verdict["metadata_missing"], [])
        self.assertIn("device_id",
                      verdict["metadata_missing_optional"])
        self.assertTrue(any("channel_peaks" in w
                            for w in verdict["metadata_warnings"]))

    def test_missing_required_named_never_mute(self):
        for key in ("device_name", "channels", "volume_scalar",
                    "muted", "device_state"):
            fields = dict(RAZER, device_id="id",
                          channel_peaks=[0.1, 0.2, 0.3])
            fields[key] = None
            verdict = media._audio_metadata_assessment(fields)
            self.assertFalse(verdict["metadata_ok"], key)
            self.assertIn(key, verdict["metadata_missing"])
            self.assertTrue(any(key in e
                                for e in verdict["metadata_errors"]),
                            (key, verdict))

    def test_helper_errors_preserved(self):
        verdict = media._audio_metadata_assessment(
            dict(RAZER, device_id="id", channel_peaks=[0.1] * 3),
            helper_errors=["volume_scalar: GetMasterVolumeLevelScalar "
                           "hr=0x80004005"])
        self.assertFalse(verdict["metadata_ok"])
        self.assertIn("hr=0x80004005", verdict["metadata_errors"][0])

    def test_schema_and_helper_script_named_errors(self):
        base = media._audio_schema_base()
        for key in ("metadata_ok", "metadata_errors",
                    "metadata_warnings", "metadata_missing",
                    "metadata_missing_optional"):
            self.assertIn(key, base)
        script = media._AUDIO_CTYPES_SCRIPT
        for needle in ("device_state: GetState hr=",
                       "device_name: OpenPropertyStore hr=",
                       "channels: GetMeteringChannelCount ",
                       "channel_peaks: GetChannelsPeakValues",
                       "volume_scalar: GetMasterVolumeLevelScalar",
                       "muted: GetMute hr=",
                       "metadata_warnings"):
            self.assertIn(needle, script)


class SelftestQuickTest(unittest.TestCase):
    def test_quick_report_produced_readable_no_screenshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, MUSE_SELFTEST_REPORT_DIR=tmp)
            proc = subprocess.run(
                [sys.executable,
                 str(ROOT / "tools" / "selftest_windows.py"),
                 "--quick"],
                capture_output=True, text=True, env=env, timeout=120)
            self.assertIn(proc.returncode, (0, 1), proc.stdout)
            report = json.loads(
                (pathlib.Path(tmp) / "report.json").read_text(
                    encoding="utf-8"))
            self.assertEqual(report["mode"], "quick")
            self.assertTrue(report["terminal"], report)
            self.assertFalse(report["running"])
            self.assertFalse(report["safety"]["input"])
            self.assertFalse(report["safety"]["apps_opened"])
            names = [s["name"] for s in report["steps"]]
            for name in ("piattaforma", "capture-frame",
                         "wasapi-audio", "monitor"):
                self.assertIn(name, names)
            self.assertFalse(
                (pathlib.Path(tmp) / "screenshot.jpg").exists())
            txt = (pathlib.Path(tmp) / "report.txt").read_text(
                encoding="utf-8")
            self.assertIn("capture-frame", txt)
            self.assertIn("wasapi-audio", txt)
            self.assertTrue(
                (pathlib.Path(tmp) / "report.html").is_file())
            status = workspace.selftest_status(tmp)
            self.assertTrue(status["available"], status)
            self.assertTrue(status["terminal"])
            self.assertEqual(status["report_dir"], tmp)

    def test_default_is_quick_and_unknown_arg_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, MUSE_SELFTEST_REPORT_DIR=tmp)
            proc = subprocess.run(
                [sys.executable,
                 str(ROOT / "tools" / "selftest_windows.py"),
                 "--banana"],
                capture_output=True, text=True, env=env, timeout=60)
            self.assertEqual(proc.returncode, 2)
            report = json.loads(
                (pathlib.Path(tmp) / "report.json").read_text(
                    encoding="utf-8"))
            self.assertEqual(report["mode"], "quick")
            self.assertTrue(report["terminal"])
            self.assertEqual(report["steps"][0]["name"], "argv")


if __name__ == "__main__":
    unittest.main(verbosity=2)
