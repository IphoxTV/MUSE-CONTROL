#!/usr/bin/env python3
"""Test Linux del modulo muse_capture (nessun Windows richiesto).

Copre: helper puri (region/crop/cursore/stitch/scale), pipeline
cursore->crop->JPEG con frame sintetico, protocollo worker, timeout con
restart, crash con restart, errore logico senza retry, capabilities oneste
e vincoli di costruzione (niente socket, niente screenshot su disco).
Il percorso DXGI/COM e GDI ctypes e' Windows-only e qui viene verificato
solo staticamente (costanti, layout strutture, prototipi): va provato sul
PC reale, il fallback GDI copre i suoi fallimenti.
"""
from __future__ import annotations

import base64
import ctypes
import json
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import muse_capture as cap

try:
    from PIL import Image
    import io
    HAVE_PILLOW = True
except ImportError:
    HAVE_PILLOW = False


def solid_bgra(width: int, height: int, b: int, g: int, r: int) -> bytes:
    return bytes([b, g, r, 255]) * (width * height)


def fake_raw(width=64, height=48, left=1920, top=0, **kwargs) -> cap.RawFrame:
    # Meta' sinistra rossa, meta' destra blu (BGRA): il crop deve vederlo.
    rows = []
    for _ in range(height):
        rows.append(bytes([0, 0, 255, 255]) * (width // 2)
                    + bytes([255, 0, 0, 255]) * (width - width // 2))
    return cap.RawFrame(
        bgra=b"".join(rows), width=width, height=height, left=left, top=top,
        engine=cap.ENGINE_DXGI, device_name=r"\\.\DISPLAY2", primary=False,
        monitors=(cap.MonitorInfo(2, r"\\.\DISPLAY2", False,
                                  left, top, width, height),),
        **kwargs)


class PureHelpersTest(unittest.TestCase):
    def test_normalize_monitor(self):
        self.assertEqual(cap.normalize_monitor("1"), "1")
        self.assertEqual(cap.normalize_monitor(2), "2")
        self.assertEqual(cap.normalize_monitor("primary"), "primary")
        self.assertEqual(cap.normalize_monitor("all"), "all")
        for bad in ("0", "17", "banana", ""):
            with self.assertRaises(cap.CaptureError):
                cap.normalize_monitor(bad)

    def test_region_intersect_and_validation(self):
        region = cap.Region(-100, 50, 300, 200)
        clipped = region.intersect(cap.Region(0, 0, 1920, 1080))
        self.assertEqual(clipped, cap.Region(0, 50, 200, 200))
        self.assertIsNone(region.intersect(cap.Region(5000, 0, 10, 10)))
        with self.assertRaises(cap.CaptureError):
            cap.Region(0, 0, 0, 10)
        self.assertEqual(cap.parse_region({"x": 1, "y": 2, "width": 3,
                                           "height": 4}),
                         cap.Region(1, 2, 3, 4))
        self.assertIsNone(cap.parse_region(None))
        with self.assertRaises(cap.CaptureError):
            cap.parse_region({"x": 1})

    def test_request_validation(self):
        req = cap.CaptureRequest(monitor="2", engine="dxgi")
        self.assertEqual(req.engine, cap.ENGINE_DXGI)
        self.assertEqual(cap.CaptureRequest.from_dict(req.as_dict()), req)
        for kwargs in ({"quality": 10}, {"quality": 99}, {"max_width": 10},
                       {"engine": "magic"}, {"monitor": "x"}):
            with self.assertRaises(cap.CaptureError, msg=str(kwargs)):
                cap.CaptureRequest(**kwargs)

    def test_engine_order(self):
        self.assertEqual(cap.engine_order("auto", True, "win32"),
                         [cap.ENGINE_DXGI, cap.ENGINE_GDI])
        self.assertEqual(cap.engine_order(cap.ENGINE_DXGI, False, "win32"),
                         [cap.ENGINE_DXGI])
        self.assertEqual(cap.engine_order(cap.ENGINE_GDI, True, "win32"),
                         [cap.ENGINE_GDI])
        self.assertEqual(cap.engine_order("auto", True, "linux"),
                         [cap.ENGINE_LINUX])

    def test_scaled_dimensions(self):
        self.assertEqual(cap.scaled_dimensions(1920, 1080, 1600), (1600, 900))
        self.assertEqual(cap.scaled_dimensions(1280, 800, 1600), (1280, 800))
        self.assertEqual(cap.scaled_dimensions(3840, 2160, None), (3840, 2160))

    def test_crop_bgra_pixels(self):
        data = fake_raw(4, 2, left=0).bgra
        cropped = cap.crop_bgra(data, 4, 2, cap.Region(2, 0, 2, 2))
        self.assertEqual(cropped, bytes([255, 0, 0, 255]) * 4)  # solo blu
        with self.assertRaises(cap.CaptureError):
            cap.crop_bgra(data, 4, 2, cap.Region(3, 0, 2, 2))

    def test_composite_cursor_alpha_and_clipping(self):
        frame = bytearray(solid_bgra(4, 4, 0, 0, 0))
        sprite = cap.CursorSprite(
            "color", 2, 2, 0, 0,
            pixels=bytes([0, 255, 0, 255, 0, 255, 0, 0,
                          0, 255, 0, 128, 0, 255, 0, 255]))
        self.assertTrue(cap.composite_cursor(frame, 4, 4, sprite, 0, 0))
        self.assertEqual(frame[0:4], bytes([0, 255, 0, 255]))      # opaco
        self.assertEqual(frame[4:8], bytes([0, 0, 0, 255]))        # trasparente
        self.assertEqual(frame[16 + 1], 128)                        # blend 50%
        # Hotspot fuori bordo: clipping senza eccezioni ne' scritture fuori.
        frame2 = bytearray(solid_bgra(2, 2, 10, 10, 10))
        self.assertTrue(cap.composite_cursor(frame2, 2, 2, sprite, 1, 1))
        self.assertFalse(cap.composite_cursor(
            bytearray(solid_bgra(2, 2, 0, 0, 0)), 2, 2, sprite, 100, 100))

    def test_composite_cursor_mono(self):
        frame = bytearray(solid_bgra(1, 1, 0xFF, 0xFF, 0xFF))
        sprite = cap.CursorSprite(
            "mono", 1, 1, 0, 0,
            and_mask=bytes([0, 0, 0, 255]), xor_mask=bytes([0, 0, 0, 255]))
        cap.composite_cursor(frame, 1, 1, sprite, 0, 0)
        self.assertEqual(frame[0:3], bytes([0, 0, 0]))  # (bianco AND 0) XOR 0

    def test_stitch_bgra_virtual_screen(self):
        virtual = cap.Region(-10, 0, 30, 10)
        parts = [(solid_bgra(10, 10, 0, 0, 255), 10, 10, -10, 0),
                 (solid_bgra(10, 5, 255, 0, 0), 10, 5, 10, 0)]
        canvas = cap.stitch_bgra(parts, virtual)
        self.assertEqual(len(canvas), 30 * 10 * 4)
        self.assertEqual(canvas[0:3], bytes([0, 0, 255]))        # monitor sx
        gap = (0 * 30 + 15) * 4
        self.assertEqual(canvas[gap:gap + 4], bytes([0, 0, 0, 255]))  # buco nero
        below = (7 * 30 + 25) * 4
        self.assertEqual(canvas[below:below + 4], bytes([0, 0, 0, 255]))

    def test_guid_layout_and_hresult(self):
        guid = cap._GUID.parse(cap.IID_IDXGI_FACTORY1)
        raw = ctypes.string_at(ctypes.byref(guid), 16)
        # Data1 little-endian, resto in ordine di rete: layout COM Windows.
        self.assertEqual(raw[:4], bytes.fromhex("78ae0a77"))
        self.assertEqual(raw[4:6], bytes.fromhex("6ff2"))
        self.assertEqual(cap.format_hresult(0x887A0027 - 2**32), "0x887A0027")

    def test_windows_struct_sizes(self):
        # Layout x64 documentato: se cambia, il codice COM/GDI e' rotto.
        self.assertEqual(ctypes.sizeof(cap._DXGI_OUTPUT_DESC), 96)
        self.assertEqual(ctypes.sizeof(cap._DXGI_OUTDUPL_DESC), 36)
        self.assertEqual(ctypes.sizeof(cap._DXGI_OUTDUPL_FRAME_INFO), 48)
        self.assertEqual(ctypes.sizeof(cap._D3D11_TEXTURE2D_DESC), 44)
        self.assertEqual(ctypes.sizeof(cap._D3D11_MAPPED_SUBRESOURCE), 16)
        self.assertEqual(ctypes.sizeof(cap._MONITORINFOEXW), 104)
        self.assertEqual(ctypes.sizeof(cap._CURSORINFO), 24)
        self.assertEqual(ctypes.sizeof(cap._ICONINFO), 32)
        # Indici vtable documentati: un cambio accidentale deve far fallire.
        self.assertEqual(cap.VTABLE, {
            "factory1_enum_adapters1": 12,
            "adapter_enum_outputs": 7,
            "output_get_desc": 7,
            "output1_duplicate_output": 22,
            "duplication_get_desc": 7,
            "duplication_acquire_next_frame": 8,
            "duplication_get_frame_dirty_rects": 9,
            "duplication_release_frame": 14,
            "device_create_texture2d": 5,
            "context_map": 14,
            "context_unmap": 15,
            "context_copy_resource": 47,  # 45=RSSetScissorRects: access violation
            "texture2d_get_desc": 10,
        })


@unittest.skipUnless(HAVE_PILLOW, "Pillow assente: encode JPEG non provabile")
class PipelineTest(unittest.TestCase):
    def test_process_crop_cursor_and_info(self):
        sprite = cap.CursorSprite("color", 1, 1, 0, 0,
                                  pixels=bytes([0, 255, 0, 255]))
        raw = fake_raw(cursor_sprite=sprite, cursor_position=(1920 + 40, 10))
        request = cap.CaptureRequest(
            monitor="2",
            region=cap.Region(1920 + 32, 0, 32, 48))  # solo meta' blu
        result = cap.process_raw_frame(raw, request)
        jpeg, info = result  # unpack compatibile con agent.py
        self.assertTrue(jpeg.startswith(b"\xff\xd8"))
        self.assertEqual((info["left"], info["top"]), (1952, 0))
        self.assertEqual((info["width"], info["height"]), (32, 48))
        self.assertEqual(info["region_applied"]["x"], 1952)
        self.assertTrue(info["crop_enabled"])
        self.assertTrue(info["crop_applied"])
        self.assertEqual(info["crop_region"], info["region_applied"])
        self.assertTrue(info["cursor_drawn"])
        self.assertEqual(info["capture_engine"], cap.ENGINE_DXGI)
        image = Image.open(io.BytesIO(jpeg)).convert("RGB")
        self.assertEqual(image.size, (32, 48))
        red, green, blue = image.getpixel((16, 24))
        self.assertGreater(blue, 150)
        self.assertLess(red, 100)

    def test_process_downscale_and_region_outside(self):
        raw = fake_raw(320, 200, left=0)
        result = cap.process_raw_frame(
            raw, cap.CaptureRequest(max_width=160))
        self.assertEqual(result.info["output_width"], 160)
        self.assertEqual(result.info["output_height"], 100)
        self.assertAlmostEqual(result.info["scale"], 0.5)
        with self.assertRaises(cap.CaptureError):
            cap.process_raw_frame(raw, cap.CaptureRequest(
                region=cap.Region(5000, 0, 10, 10)))

    def test_handle_request_with_fake_provider(self):
        state = cap.WorkerState(raw_provider=lambda req: fake_raw(left=0))
        response = cap.handle_request({"monitor": "1"}, state)
        self.assertTrue(response["ok"], response)
        jpeg = base64.b64decode(response["image_base64"])
        self.assertTrue(jpeg.startswith(b"\xff\xd8"))
        self.assertEqual(response["info"]["capture_mode"], "worker")
        bad = cap.handle_request({"monitor": "banana"}, state)
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error"]["code"], "bad_monitor")
        # Il worker resta vivo dopo un errore strutturato.
        again = cap.handle_request({"monitor": "1"}, state)
        self.assertTrue(again["ok"])


class CapabilitiesTest(unittest.TestCase):
    def test_honest_capabilities_on_linux(self):
        caps = cap.capture_capabilities()
        self.assertFalse(caps["wgc_active"])       # mai dichiarata attiva
        self.assertFalse(caps["dxgi_active"])      # nessun frame riuscito
        self.assertIsNone(caps["dxgi_available"])  # non provata != disponibile
        self.assertTrue(caps["crop_region"])
        self.assertTrue(caps["jpeg_in_memory"])
        self.assertFalse(caps["screenshot_to_disk"])
        self.assertFalse(caps["network"])
        if not cap.IS_WINDOWS:
            self.assertEqual(caps["engines"], [cap.ENGINE_LINUX])
            self.assertEqual(cap.list_monitors(), [])

    def test_source_constraints(self):
        source = (ROOT / "src" / "muse_capture.py").read_text(encoding="utf-8")
        self.assertNotIn("import socket", source)
        self.assertNotIn("socket.", source)
        self.assertNotIn("Tailscale", source)
        # Nessuna scrittura file: niente open(...,'w'), niente save su path.
        self.assertNotIn(".save(", source.replace(
            'image.convert("RGB").save(buffer', ""))
        self.assertIn("CAPTUREBLT", source)
        self.assertIn("0x00CC0020 | 0x40000000", source)  # SRCCOPY|CAPTUREBLT
        self.assertIn("DuplicateOutput", source)
        self.assertIn("wgc_active", source)


FAKE_WORKER = textwrap.dedent("""
    import base64, json, sys, time
    from pathlib import Path
    counter = Path(sys.argv[1])
    mode = sys.argv[2]
    count = int(counter.read_text(encoding="utf-8")) if counter.exists() else 0
    counter.write_text(str(count + 1))
    if mode == "hang-first" and count == 0:
        time.sleep(30)
    if mode == "crash-first" and count == 0:
        sys.exit(3)
    jpeg = base64.b64encode(b"\\xff\\xd8fake-jpeg\\xff\\xd9").decode()
    for line in sys.stdin:
        payload = json.loads(line)
        if payload.get("command") == "quit":
            break
        if payload.get("monitor") == "9":
            print(json.dumps({"ok": False, "error": {
                "code": "bad_monitor", "message": "Monitor 9 non trovato"}}),
                flush=True)
            continue
        print(json.dumps({"ok": True, "image_base64": jpeg, "info": {
            "capture_engine": "gdi-captureblt", "engine_seen": payload.get("engine"),
            "width": 4, "height": 4, "left": 0, "top": 0}}), flush=True)
""")


class ServiceTest(unittest.TestCase):
    def make_service(self, mode: str) -> tuple[cap.CaptureService, Path]:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        script = folder / "fake_worker.py"
        script.write_text(FAKE_WORKER, encoding="utf-8")
        counter = folder / "starts.txt"
        service = cap.CaptureService(
            timeout_s=3.0,
            worker_command=[sys.executable, str(script), str(counter), mode],
            allow_oneshot_fallback=False)
        self.addCleanup(service.close)
        return service, counter

    def test_worker_roundtrip(self):
        service, _ = self.make_service("ok")
        result = service.capture(monitor="1")
        self.assertTrue(result.jpeg.startswith(b"\xff\xd8"))
        self.assertEqual(result.info["capture_mode"], "worker")
        self.assertEqual(service.status()["requests"], 1)
        self.assertFalse(service.capabilities()["wgc_active"])

    def test_timeout_restarts_worker(self):
        service, counter = self.make_service("hang-first")
        result = service.capture(monitor="1", timeout_s=1.5)
        self.assertTrue(result.jpeg.startswith(b"\xff\xd8"))
        self.assertEqual(result.info["capture_mode"], "worker-restarted")
        self.assertGreaterEqual(service.restarts, 1)
        self.assertGreaterEqual(int(counter.read_text(encoding="utf-8")), 2)

    def test_crash_restarts_worker(self):
        service, counter = self.make_service("crash-first")
        result = service.capture(monitor="1")
        self.assertEqual(result.info["capture_mode"], "worker-restarted")
        self.assertGreaterEqual(int(counter.read_text(encoding="utf-8")), 2)

    def test_dxgi_diagnostics_and_pitch_validation(self):
        err = cap.DxgiError("AcquireNextFrame", 0x887A0026 - 2**32)
        self.assertIn("AcquireNextFrame", str(err))
        self.assertIn("0x887A0026", str(err))
        self.assertIn("DXGI_ERROR_ACCESS_LOST", str(err))
        diag = err.diagnostic()
        self.assertEqual(diag["phase"], "AcquireNextFrame")
        self.assertEqual(diag["hresult"], "0x887A0026")
        # Pitch con padding: righe utili estratte, padding scartato.
        row = bytes([1, 2, 3, 255]) * 2
        padded = row + b"PADPAD" + row
        self.assertEqual(cap.unpack_mapped_rows(padded, 2, 2, len(row) + 6),
                         row + row)
        with self.assertRaises(cap.CaptureError):
            cap.unpack_mapped_rows(row, 2, 2, 4)  # pitch < riga utile
        with self.assertRaises(cap.CaptureError):
            cap.unpack_mapped_rows(row, 2, 2, 10**9)  # pitch assurdo

    def test_dxgi_void_methods_and_vtable_static(self):
        source = (ROOT / "src" / "muse_capture.py").read_text(encoding="utf-8")
        # GetDesc/CopyResource/Unmap sono void: mai leggere un HRESULT.
        self.assertIn("_com_call_void(self._duplication", source)
        self.assertIn("_com_call_void(self._context, VTABLE[\"context_copy_resource\"]",
                      source)
        self.assertIn("RSSetScissorRects", source)
        self.assertEqual(cap.VTABLE["context_copy_resource"], 47)
        self.assertEqual(cap.VTABLE["context_map"], 14)
        self.assertEqual(cap.VTABLE["duplication_release_frame"], 14)

    def test_circuit_breaker_forces_stable_gdi(self):
        service, _counter = self.make_service("crash-first")
        service.dxgi_crash_limit = 1
        original = cap.IS_WINDOWS
        cap.IS_WINDOWS = True  # simula il percorso Windows sul fake worker
        try:
            first = service.capture(monitor="1")  # crash, retry GDI ok
            self.assertEqual(first.info["capture_mode"], "worker-restarted")
            self.assertTrue(service.dxgi_circuit_open)
            self.assertIn("GDI stabile", service.dxgi_disabled_reason)
            second = service.capture(monitor="1")
            self.assertEqual(second.info["engine_seen"], cap.ENGINE_GDI)
            self.assertTrue(second.info["dxgi_circuit_open"])
            self.assertEqual(second.info["engine_forced"], cap.ENGINE_GDI)
            caps = service.capabilities()
            self.assertTrue(caps["dxgi_circuit_open"])
            self.assertFalse(caps["dxgi_active"])
            self.assertEqual(caps["engine"], cap.ENGINE_GDI)
            with self.assertRaises(cap.CaptureError):
                service.capture(monitor="1", engine="dxgi",
                                allow_fallback=False)
            service.reset_dxgi_circuit()
            self.assertFalse(service.dxgi_circuit_open)
        finally:
            cap.IS_WINDOWS = original

    def test_logical_error_not_retried(self):
        service, counter = self.make_service("ok")
        with self.assertRaises(cap.CaptureError) as ctx:
            service.capture(monitor="9")
        self.assertEqual(ctx.exception.code, "bad_monitor")
        self.assertEqual(int(counter.read_text(encoding="utf-8")), 1)  # nessun restart sprecato


if __name__ == "__main__":
    unittest.main(verbosity=2)
