#!/usr/bin/env python3
"""Test mirati v50: fronte WASAPI (report audit v49 18-31-09).

Report: peak valido, channels=3, volume=96, muted=false, device
"Altoparlanti (Razer Barracuda X 2.4)" attivo, ma metadata_ok=false,
metadata_errors=["channels: exception: access violation writing
0x0000000000000003"], channel_peaks mancante.

Causa: vtable IAudioMeterInformation sbagliata. Ordine reale
endpointvolume.h dopo IUnknown: GetPeakValue=3,
GetMeteringChannelCount=4, GetChannelsPeakValues=5,
QueryHardwareSupport=6 (nessun GetChannelCount su questa
interfaccia). Il codice chiamava 6 come conteggio (leggeva la
maschera hardware 1|2=3 come "canali") e 4 come picchi per canale
(GetMeteringChannelCount(UINT*) scriveva il conteggio
all'indirizzo 0x3 = AccessViolation), e l'eccezione della
sotto-chiamata opzionale finiva in metadata_errors etichettata
"channels", rendendo metadata_ok=false a richiesti validi.
"""
from __future__ import annotations

import ast
import json
import pathlib
import subprocess
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import muse_media as media

# Fixture dal report audit v49 (reading wasapi_audio).
REPORT_FIELDS = {
    "device_name": "Altoparlanti (Razer Barracuda X 2.4)",
    "channels": 3, "volume_scalar": 0.96, "muted": False,
    "device_state": 1, "device_id": None, "channel_peaks": None,
}
REPORT_ERROR = ("channels: exception: access violation writing "
                "0x0000000000000003")


class AssessmentReportFixtureTest(unittest.TestCase):
    def test_report_fixture_optional_av_is_warning_not_error(self):
        verdict = media._audio_metadata_assessment(
            dict(REPORT_FIELDS), helper_errors=[REPORT_ERROR],
            helper_warnings=["metadata opzionale mancante: "
                             "channel_peaks"])
        self.assertTrue(verdict["metadata_ok"], verdict)
        self.assertEqual(verdict["metadata_errors"], [])
        self.assertEqual(verdict["metadata_missing"], [])
        self.assertTrue(any(
            w.startswith("channel_peaks:")
            and "access violation" in w
            for w in verdict["metadata_warnings"]), verdict)

    def test_optional_prefixed_errors_degrade_to_warnings(self):
        for error in (
                "channel_peaks: GetChannelsPeakValues "
                "exception: access violation writing 0x3",
                "device_id: GetId hr=0x80004005",
                "hardware_support: QueryHardwareSupport "
                "exception: boom"):
            verdict = media._audio_metadata_assessment(
                dict(REPORT_FIELDS), helper_errors=[error])
            self.assertTrue(verdict["metadata_ok"], (error, verdict))
            self.assertEqual(verdict["metadata_errors"], [])
            self.assertIn(error, verdict["metadata_warnings"])

    def test_required_missing_still_not_ok_and_named(self):
        fields = dict(REPORT_FIELDS, channels=None)
        verdict = media._audio_metadata_assessment(
            fields, helper_errors=[REPORT_ERROR])
        self.assertFalse(verdict["metadata_ok"], verdict)
        self.assertIn("channels", verdict["metadata_missing"])
        self.assertTrue(any("channels" in e
                            for e in verdict["metadata_errors"]),
                        verdict)

    def test_required_field_error_not_masked(self):
        # Anti-degrado eccessivo: un errore su un richiesto resta
        # errore anche con tutti i campi presenti (v49).
        verdict = media._audio_metadata_assessment(
            dict(REPORT_FIELDS, device_id="id",
                 channel_peaks=[0.1, 0.2, 0.3]),
            helper_errors=["volume_scalar: "
                           "GetMasterVolumeLevelScalar "
                           "hr=0x80004005"])
        self.assertFalse(verdict["metadata_ok"], verdict)
        self.assertEqual(len(verdict["metadata_errors"]), 1)


class HelperScriptSignatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.script = media._AUDIO_CTYPES_SCRIPT
        ast.parse(cls.script)  # sintassi valida dello helper

    def test_meter_vtable_indices(self):
        script = self.script
        # GetPeakValue=3 (float*), GetMeteringChannelCount=4 (UINT*),
        # GetChannelsPeakValues=5 (UINT32, float*),
        # QueryHardwareSupport=6 (DWORD*).
        self.assertRegex(
            script,
            r"call\(meter, 3, \[ctypes\.POINTER\(ctypes\.c_float\)\]")
        self.assertRegex(
            script,
            r"call\(meter, 4, \[ctypes\.POINTER\(ctypes\.c_uint32\)\],"
            r"\s+ctypes\.byref\(channels\)\)")
        self.assertRegex(
            script,
            r"call\(meter, 5,\s+\[ctypes\.c_uint32,\s+"
            r"ctypes\.POINTER\(ctypes\.c_float\)\],\s+channels_val,\s+"
            r"ctypes\.cast\(buf,\s+"
            r"ctypes\.POINTER\(ctypes\.c_float\)\)\)")
        self.assertRegex(
            script,
            r"call\(meter, 6, \[ctypes\.POINTER\(ctypes\.c_uint32\)\],"
            r"\s+ctypes\.byref\(mask\)\)")
        # Le firme vecchie (causa AV) non devono tornare.
        self.assertNotIn("channels: GetChannelCount", script)
        self.assertNotRegex(
            script, r"call\(meter, 4, \[ctypes\.c_uint32")
        self.assertNotIn('errors.append("channels: %s"', script)

    def test_channel_peaks_buffer_guard_and_isolation(self):
        script = self.script
        self.assertIn("(ctypes.c_float * (channels_val + guard))()",
                      script)
        self.assertIn("sentinel", script)
        self.assertIn("guard_intact", script)
        # Eccezione/hr dei picchi: warning nominato, mai error.
        self.assertIn('"channel_peaks: GetChannelsPeakValues "',
                      script)
        self.assertNotRegex(
            script, r"errors\.append\(\s*\"channel_peaks:")
        self.assertIn('"hardware_support: QueryHardwareSupport "',
                      script)
        self.assertIn('"hardware_support_mask": hardware_mask',
                      script)

    def test_csharp_interface_order(self):
        csharp = media._AUDIO_CSHARP
        meter = csharp.split("interface IAudioMeterInformation")[1]
        meter = meter.split("}")[0]
        order = [meter.index(name) for name in (
            "GetPeakValue", "GetMeteringChannelCount",
            "GetChannelsPeakValues", "QueryHardwareSupport")]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("int GetChannelCount", meter)
        self.assertIn("meter.GetMeteringChannelCount", csharp)


def _fake_run_factory(meta_payload, meta_returncode=0):
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if command[-1] == "peak":
            payload = {"peak": 0.059978, "sample_count": 5,
                       "sample_interval_ms": 10,
                       "sample_window_ms": 40,
                       "backend": "ctypes-com-peak"}
            return subprocess.CompletedProcess(
                command, 0, stdout=json.dumps(payload) + "\n",
                stderr="stage=release\n")
        stdout = (json.dumps(meta_payload) + "\n"
                  if meta_payload is not None else "")
        return subprocess.CompletedProcess(
            command, meta_returncode, stdout=stdout,
            stderr="stage=release\n")

    return fake_run, calls


class AudioLevelFallbackTest(unittest.TestCase):
    def _read(self, meta_payload, meta_returncode=0):
        fake_run, _calls = _fake_run_factory(
            meta_payload, meta_returncode)
        with mock.patch.object(media.platform, "system",
                               return_value="Windows"), \
                mock.patch.object(
                    media, "_temp_script_file",
                    return_value=pathlib.Path("audio-helper.py")), \
                mock.patch.object(media.subprocess, "run",
                                  side_effect=fake_run):
            media._audio_breaker_until = 0.0
            return media.audio_level(timeout=5.0)

    def test_report_payload_metadata_ok_despite_optional_av(self):
        result = self._read({
            "channels": 3, "channel_peaks": None,
            "hardware_support_mask": 3,
            "volume_scalar": 0.96, "muted": False,
            "device_name": REPORT_FIELDS["device_name"],
            "device_id": None, "device_state": 1,
            "backend": "ctypes-com-metadata",
            "metadata_ok": False,
            "metadata_errors": [REPORT_ERROR],
            "metadata_warnings": [
                "metadata opzionale mancante: channel_peaks"],
        })
        self.assertTrue(result["available"], result)
        self.assertTrue(result["metadata_ok"], result)
        self.assertEqual(result["metadata_errors"], [])
        self.assertIsNone(result["metadata_error"])
        self.assertEqual(result["channels"], 3)
        self.assertEqual(result["hardware_support_mask"], 3)
        self.assertTrue(any("channel_peaks" in w
                            for w in result["metadata_warnings"]),
                        result)

    def test_metadata_crash_keeps_peak_named_not_ok(self):
        result = self._read(None, meta_returncode=-1073741819)
        self.assertTrue(result["available"], result)
        self.assertAlmostEqual(result["peak"], 0.059978)
        self.assertFalse(result["metadata_ok"], result)
        self.assertTrue(result["metadata_errors"], result)
        self.assertIsNotNone(result["metadata_error_text"])

    def test_metadata_av_after_payload_is_warning(self):
        result = self._read({
            "channels": 2, "channel_peaks": [0.05, 0.06],
            "hardware_support_mask": 7,
            "volume_scalar": 0.96, "muted": False,
            "device_name": REPORT_FIELDS["device_name"],
            "device_id": "id", "device_state": 1,
            "backend": "ctypes-com-metadata",
            "metadata_ok": True, "metadata_errors": [],
            "metadata_warnings": [],
        }, meta_returncode=-1073741819)  # 0xC0000005 con segno
        self.assertTrue(result["metadata_ok"], result)
        self.assertEqual(result["channel_peaks"], [0.05, 0.06])
        self.assertTrue(any("metadata_helper" in w
                            for w in result["metadata_warnings"]),
                        result)


if __name__ == "__main__":
    unittest.main()
