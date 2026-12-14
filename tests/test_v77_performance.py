#!/usr/bin/env python3
"""v77 parte B: prestazioni Python locale (zero copie/memoryview/cache).

Equivalenza prima di tutto: composite clippato/fast-path contro il
riferimento per-pixel, crop-prima-del-cursore con flag cursor_drawn
preservato, encoder Pillow BGRX (alpha desktop ignorata come GDI+),
cache JPEG LRU con base64 riusata, media senza doppio inspect.
"""
from __future__ import annotations

import base64
import ctypes
import random
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import muse_capture as cap
import muse_media as media

try:
    from PIL import Image  # noqa: F401
    HAVE_PILLOW = True
except ImportError:
    HAVE_PILLOW = False


def naive_composite(frame, width, height, sprite, pos_x, pos_y):
    """Riferimento storico per-pixel, senza clipping preventivo."""
    origin_x = pos_x - sprite.hotspot_x
    origin_y = pos_y - sprite.hotspot_y
    drawn = False
    for sy in range(sprite.height):
        dy = origin_y + sy
        if dy < 0 or dy >= height:
            continue
        for sx in range(sprite.width):
            dx = origin_x + sx
            if dx < 0 or dx >= width:
                continue
            src = (sy * sprite.width + sx) * 4
            dst = (dy * width + dx) * 4
            if sprite.kind == "mono":
                for ch in range(3):
                    frame[dst + ch] = (
                        frame[dst + ch] & sprite.and_mask[src + ch]
                    ) ^ sprite.xor_mask[src + ch]
                frame[dst + 3] = 255
                drawn = True
            else:
                alpha = sprite.pixels[src + 3]
                if alpha == 0:
                    continue
                if alpha == 255:
                    frame[dst:dst + 3] = sprite.pixels[src:src + 3]
                else:
                    inv = 255 - alpha
                    for ch in range(3):
                        frame[dst + ch] = (
                            sprite.pixels[src + ch] * alpha
                            + frame[dst + ch] * inv) // 255
                frame[dst + 3] = 255
                drawn = True
    return drawn


def solid(width, height, b=10, g=20, r=30, a=255):
    return bytes([b, g, r, a]) * (width * height)


class ZeroCopyHelpersTest(unittest.TestCase):
    def test_unpack_unpadded_zero_copy_and_views_materialized(self):
        frame = solid(8, 4)
        self.assertIs(cap.unpack_mapped_rows(frame, 8, 4, 32), frame)
        # Viste/bytearray: materializzati in bytes owned (Unmap dopo).
        out = cap.unpack_mapped_rows(memoryview(frame), 8, 4, 32)
        self.assertEqual(out, frame)
        self.assertIsInstance(out, bytes)
        out = cap.unpack_mapped_rows(bytearray(frame), 8, 4, 32)
        self.assertEqual(out, frame)
        self.assertIsInstance(out, bytes)
        # Buffer piu' lungo del necessario: copia solo il frame.
        out = cap.unpack_mapped_rows(frame + b"extra", 8, 4, 32)
        self.assertEqual(out, frame)

    def test_unpack_padded_from_ctypes_view(self):
        row = solid(4, 1)
        padded = row + b"\x00" * 8 + solid(4, 1, b=99) + b"\x00" * 8
        buffer = (ctypes.c_char * len(padded)).from_buffer_copy(padded)
        out = cap.unpack_mapped_rows(memoryview(buffer), 4, 2, 24)
        self.assertEqual(out, row + solid(4, 1, b=99))

    def test_crop_full_frame_zero_copy(self):
        frame = solid(8, 4)
        self.assertIs(cap.crop_bgra(frame, 8, 4, cap.Region(0, 0, 8, 4)),
                      frame)
        cropped = cap.crop_bgra(frame, 8, 4, cap.Region(2, 1, 3, 2))
        self.assertEqual(cropped, solid(3, 2))

    def test_stitch_uncovered_is_black_opaque(self):
        canvas = cap.stitch_bgra(
            [(solid(2, 2, b=1, g=2, r=3), 2, 2, 0, 0)],
            cap.Region(0, 0, 4, 2))
        self.assertEqual(canvas[:4], bytes([1, 2, 3, 255]))
        gap = (0 * 4 + 3) * 4
        self.assertEqual(canvas[gap:gap + 4], bytes([0, 0, 0, 255]))


class CompositeEquivalenceTest(unittest.TestCase):
    def test_random_sprites_match_naive(self):
        rng = random.Random(77)
        for trial in range(60):
            width, height = 17, 13
            frame = bytes(rng.randrange(256)
                          for _ in range(width * height * 4))
            sw, sh = rng.randint(1, 9), rng.randint(1, 9)
            if trial % 3 == 2:
                sprite = cap.CursorSprite(
                    "mono", sw, sh, rng.randint(0, 4), rng.randint(0, 4),
                    and_mask=bytes(rng.randrange(256)
                                   for _ in range(sw * sh * 4)),
                    xor_mask=bytes(rng.randrange(256)
                                   for _ in range(sw * sh * 4)))
            else:
                pixels = bytearray(rng.randrange(256)
                                   for _ in range(sw * sh * 4))
                # Alpha miste: opache, trasparenti e parziali per riga.
                for i in range(sw * sh):
                    pixels[i * 4 + 3] = rng.choice((0, 255, 128, 255, 0))
                sprite = cap.CursorSprite(
                    "color", sw, sh, rng.randint(0, 4), rng.randint(0, 4),
                    pixels=bytes(pixels))
            pos_x = rng.randint(-6, width + 4)
            pos_y = rng.randint(-6, height + 4)
            expected = bytearray(frame)
            expected_drawn = naive_composite(
                expected, width, height, sprite, pos_x, pos_y)
            actual = bytearray(frame)
            actual_drawn = cap.composite_cursor(
                actual, width, height, sprite, pos_x, pos_y)
            self.assertEqual(actual, expected, f"trial {trial}")
            self.assertEqual(actual_drawn, expected_drawn, f"trial {trial}")


@unittest.skipUnless(HAVE_PILLOW, "Pillow assente")
class ProcessPipelineTest(unittest.TestCase):
    def raw(self, **kwargs):
        base = dict(bgra=solid(64, 48), width=64, height=48, left=0, top=0,
                    engine=cap.ENGINE_DXGI)
        base.update(kwargs)
        return cap.RawFrame(**base)

    def sprite(self):
        return cap.CursorSprite(
            "color", 8, 8, 0, 0, pixels=bytes([0, 255, 0, 255]) * 64)

    def test_cursor_outside_crop_keeps_flag_and_pixels(self):
        request = cap.CaptureRequest(region=cap.Region(32, 24, 32, 24))
        plain = cap.process_raw_frame(self.raw(), request)
        with_cursor = cap.process_raw_frame(
            self.raw(cursor_sprite=self.sprite(), cursor_position=(2, 2)),
            request)
        # Flag storico riferito all'intero frame, pixel della vista uguali.
        self.assertTrue(with_cursor.info["cursor_drawn"])
        self.assertEqual(with_cursor.jpeg, plain.jpeg)

    def test_cursor_in_crop_drawn_and_raw_not_mutated(self):
        raw_bgra = bytearray(solid(64, 48))
        request = cap.CaptureRequest(region=cap.Region(32, 24, 32, 24))
        result = cap.process_raw_frame(
            self.raw(bgra=raw_bgra, cursor_sprite=self.sprite(),
                     cursor_position=(40, 30)), request)
        self.assertTrue(result.info["cursor_drawn"])
        self.assertEqual(bytes(raw_bgra), solid(64, 48))
        plain = cap.process_raw_frame(self.raw(), request)
        self.assertNotEqual(result.jpeg, plain.jpeg)

    def test_transparent_in_crop_opaque_outside_keeps_flag(self):
        # Sprite 16x4: meta' sinistra trasparente (nella vista),
        # meta' destra opaca (fuori vista a destra).
        pixels = b"".join(
            bytes([0, 255, 0, 0]) * 8 + bytes([0, 255, 0, 255]) * 8
            for _ in range(4))
        sprite = cap.CursorSprite("color", 16, 4, 0, 0, pixels=pixels)
        request = cap.CaptureRequest(region=cap.Region(0, 0, 32, 24))
        result = cap.process_raw_frame(
            self.raw(cursor_sprite=sprite, cursor_position=(24, 4)),
            request)
        self.assertTrue(result.info["cursor_drawn"])

    def test_encoder_ignores_desktop_alpha(self):
        # Alpha 0 (DIB GDI) e 255 devono dare lo stesso JPEG: GDI+
        # Format32bppRgb ignora l'alpha, Pillow ora fa lo stesso.
        frame_a0 = solid(64, 48, a=0)
        frame_a255 = solid(64, 48, a=255)
        jpeg0 = cap.encode_jpeg(frame_a0, 64, 48, 72, 32)[0]
        jpeg255 = cap.encode_jpeg(frame_a255, 64, 48, 72, 32)[0]
        self.assertEqual(jpeg0, jpeg255)


@unittest.skipUnless(HAVE_PILLOW, "Pillow assente")
class ProcessedCacheTest(unittest.TestCase):
    def state_for(self, versions):
        def provider(request):
            version = versions[0]
            return cap.RawFrame(
                bgra=solid(32, 24, b=version), width=32, height=24,
                left=0, top=0, engine=cap.ENGINE_DXGI,
                frame_cached=versions[1], frame_age_ms=100.0,
                content_version=version)
        return cap.WorkerState(raw_provider=provider)

    def test_alternating_keys_both_hit_and_b64_reused(self):
        versions = [1, False]
        state = self.state_for(versions)
        first = cap.handle_request({"monitor": "1"}, state)
        self.assertFalse(first["info"]["jpeg_cached"])
        versions[0] = 2
        cap.handle_request({"monitor": "1"}, state)
        # Torna alla prima chiave: con la vecchia cache a una voce
        # sarebbe stata buttata fuori dalla seconda.
        versions[:] = [1, True]
        hit = cap.handle_request({"monitor": "1"}, state)
        self.assertTrue(hit["info"]["jpeg_cached"])
        self.assertEqual(hit["image_base64"], first["image_base64"])
        self.assertEqual(
            base64.b64decode(hit["image_base64"])[:2], b"\xff\xd8")
        key = next(iter(state._processed_cache))
        _result, encoded = state._processed_cache_get(key)
        _result2, encoded2 = state._processed_cache_get(key)
        self.assertIs(encoded, encoded2)  # stessa stringa, non ri-codificata

    def test_lru_eviction_bounded(self):
        versions = [0, False]
        state = self.state_for(versions)
        for version in range(1, 7):
            versions[0] = version
            cap.handle_request({"monitor": "1"}, state)
        self.assertLessEqual(len(state._processed_cache),
                             state._PROCESSED_CACHE_MAX)
        self.assertEqual(len(state._processed_cache),
                         len(state._processed_b64_cache))
        # La chiave piu' vecchia e' stata sfrattata: ricache = miss.
        versions[:] = [1, True]
        miss = cap.handle_request({"monitor": "1"}, state)
        self.assertFalse(miss["info"]["jpeg_cached"])
        versions[:] = [6, True]
        hit = cap.handle_request({"monitor": "1"}, state)
        self.assertTrue(hit["info"]["jpeg_cached"])


@unittest.skipUnless(HAVE_PILLOW, "Pillow assente")
class MediaPerformanceTest(unittest.TestCase):
    def jpeg(self):
        return cap.encode_jpeg(solid(64, 48), 64, 48, 88, None)[0]

    def test_crop_inspects_source_once(self):
        calls = []
        original = media.inspect_image

        def counting(data, filename=""):
            calls.append(len(data))
            return original(data, filename)

        with mock.patch.object(media, "inspect_image", counting):
            result = media.crop_jpeg(
                self.jpeg(), [0.25, 0.25, 0.75, 0.75], backend="pillow")
        self.assertEqual((result.info["width"], result.info["height"]),
                         (32, 24))
        # Sorgente una volta + output una volta (prima: sorgente due).
        self.assertEqual(len(calls), 2)

    def test_social_contain_canvas_still_exact(self):
        result = media.social_export(
            self.jpeg(), "instagram_square", fit="contain",
            backend="pillow")
        self.assertEqual((result.info["width"], result.info["height"]),
                         (1080, 1080))


class BenchScriptTest(unittest.TestCase):
    def test_bench_script_present_and_compiles(self):
        path = ROOT / "tools" / "bench_capture.py"
        self.assertTrue(path.is_file())
        compile(path.read_text(encoding="utf-8"), str(path), "exec")


if __name__ == "__main__":
    unittest.main()
