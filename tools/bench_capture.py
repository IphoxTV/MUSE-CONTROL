#!/usr/bin/env python3
"""Benchmark locale (simulazione Linux) del percorso frame/JPEG/stream.

Nessun Windows, nessuna rete, nessun file scritto: frame sintetico
deterministico 1920x1080 BGRA (gradienti + blocchi + rumore a tile,
JPEG di dimensione realistica) e mediane su ripetizioni con warmup.

Uso:  python3 tools/bench_capture.py [--json] [--quick]
Confrontare prima/dopo sullo stesso PC: i valori assoluti dipendono
dalla macchina, contano i rapporti tra le voci e tra le due corse.
Il percorso Windows (DXGI/GDI/GDI+) non e' misurato qui: su Linux
l'encoder e' Pillow, su Windows GDI+; copie e pipeline sono le stesse.
"""
from __future__ import annotations

import argparse
import base64
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import muse_capture as cap  # noqa: E402

W, H = 1920, 1080


def synthetic_bgra(width: int = W, height: int = H) -> bytes:
    """Desktop sintetico: gradienti, blocchi di testo finto, rumore tile."""
    tile_w, tile_h = 240, 135
    tile = bytearray(tile_w * tile_h * 4)
    state = 0x12345678
    for y in range(tile_h):
        for x in range(tile_w):
            state = (state * 1103515245 + 12345) & 0x7FFFFFFF
            noise = (state >> 16) & 0x3F
            i = (y * tile_w + x) * 4
            block = 90 if (x // 24 + y // 12) % 3 == 0 else 0
            tile[i] = (x * 255 // tile_w + noise) & 0xFF          # B
            tile[i + 1] = (y * 255 // tile_h + block) & 0xFF      # G
            tile[i + 2] = ((x + y) * 255 // (tile_w + tile_h)
                           + noise // 2) & 0xFF                   # R
            tile[i + 3] = 255
    rows = []
    reps_x = (width + tile_w - 1) // tile_w
    for y in range(height):
        src = tile[(y % tile_h) * tile_w * 4:(y % tile_h + 1) * tile_w * 4]
        rows.append((bytes(src) * reps_x)[:width * 4])
    return b"".join(rows)


def bench(name: str, fn, repeats: int, results: list) -> None:
    fn()  # warmup (import pigri, cache encoder)
    samples = []
    out_len = None
    for _ in range(repeats):
        started = time.perf_counter()
        out = fn()
        samples.append((time.perf_counter() - started) * 1000)
        if isinstance(out, (bytes, bytearray, str)):
            out_len = len(out)
        elif isinstance(out, tuple) and out and isinstance(out[0], (bytes, bytearray)):
            out_len = len(out[0])
        elif hasattr(out, "jpeg"):
            out_len = len(out.jpeg)
    results.append({
        "case": name,
        "median_ms": round(statistics.median(samples), 3),
        "min_ms": round(min(samples), 3),
        "repeats": repeats,
        "output_bytes": out_len,
    })


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--quick", action="store_true",
                        help="meno ripetizioni (numeri piu' rumorosi)")
    args = parser.parse_args()
    scale = 3 if args.quick else 1

    def rep(n: int) -> int:
        return max(3, n // scale)

    frame = synthetic_bgra()
    sprite = cap.CursorSprite(
        "color", 32, 32, 4, 4,
        pixels=bytes([0, 200, 255, 255]) * (32 * 32))
    monitors = (cap.MonitorInfo(1, r"\\.\DISPLAY1", True, 0, 0, W, H),)

    def raw(**kwargs) -> cap.RawFrame:
        base = dict(bgra=frame, width=W, height=H, left=0, top=0,
                    engine=cap.ENGINE_DXGI, monitors=monitors)
        base.update(kwargs)
        return cap.RawFrame(**base)

    results: list[dict] = []

    pitch = W * 4 + 256
    padded = b"".join(frame[y * W * 4:(y + 1) * W * 4] + b"\x00" * 256
                      for y in range(H))
    bench("unpack_mapped_unpadded",
          lambda: cap.unpack_mapped_rows(frame, W, H, W * 4), rep(30), results)
    bench("unpack_mapped_padded256",
          lambda: cap.unpack_mapped_rows(padded, W, H, pitch), rep(30), results)
    bench("crop_bgra_800x600",
          lambda: cap.crop_bgra(frame, W, H, cap.Region(400, 200, 800, 600)),
          rep(30), results)
    bench("crop_bgra_full",
          lambda: cap.crop_bgra(frame, W, H, cap.Region(0, 0, W, H)),
          rep(30), results)
    bench("stitch_2x1920x1080",
          lambda: cap.stitch_bgra(
              [(frame, W, H, 0, 0), (frame, W, H, W, 0)],
              cap.Region(0, 0, 2 * W, H)), rep(15), results)
    bench("swap_rb", lambda: cap._swap_rb(frame), rep(30), results)

    mutable = bytearray(frame)
    bench("composite_cursor_32x32_only",
          lambda: cap.composite_cursor(mutable, W, H, sprite, 960, 540),
          rep(200), results)

    try:
        jpeg, out_w, out_h, encoder = cap.encode_jpeg(frame, W, H, 72, 1600)
    except Exception as exc:  # Pillow assente: dichiara, non inventa
        jpeg, encoder = b"", f"unavailable: {exc}"
        out_w = out_h = 0
    if jpeg:
        bench("encode_jpeg_1920_to_1600_q72",
              lambda: cap.encode_jpeg(frame, W, H, 72, 1600), rep(15), results)
        bench("process_no_cursor",
              lambda: cap.process_raw_frame(raw(), cap.CaptureRequest()),
              rep(15), results)
        bench("process_cursor",
              lambda: cap.process_raw_frame(
                  raw(cursor_sprite=sprite, cursor_position=(960, 540)),
                  cap.CaptureRequest()), rep(15), results)
        bench("process_cursor_outside_crop",
              lambda: cap.process_raw_frame(
                  raw(cursor_sprite=sprite, cursor_position=(100, 100)),
                  cap.CaptureRequest(region=cap.Region(800, 400, 800, 600))),
              rep(15), results)
        bench("process_cursor_in_crop",
              lambda: cap.process_raw_frame(
                  raw(cursor_sprite=sprite, cursor_position=(1000, 600)),
                  cap.CaptureRequest(region=cap.Region(800, 400, 800, 600))),
              rep(15), results)
        bench("process_no_cursor_crop",
              lambda: cap.process_raw_frame(
                  raw(), cap.CaptureRequest(
                      region=cap.Region(800, 400, 800, 600))),
              rep(15), results)

        # Cache JPEG processato su desktop statico: include hash sprite,
        # chiave cache, copia info e base64 per la pipe worker.
        cached_raw = raw(cursor_sprite=sprite, cursor_position=(960, 540),
                         frame_cached=True, frame_age_ms=5000.0,
                         content_version=7,
                         extra={"content_static": True,
                                "cache_revalidated": True,
                                "cache_verified_age_ms": 0.0,
                                "freshness_evidence": "bench"})
        state = cap.WorkerState(raw_provider=lambda req: cached_raw)
        cap.handle_request({"monitor": "1"}, state)  # prime
        bench("handle_request_static_cache_hit",
              lambda: cap.handle_request({"monitor": "1"}, state),
              rep(100), results)

        # Trasporto pipe attuale: base64 in JSON, andata e ritorno.
        def transport_roundtrip():
            payload = json.dumps({
                "ok": True,
                "image_base64": base64.b64encode(jpeg).decode("ascii"),
                "info": {"width": W, "height": H}})
            decoded = json.loads(payload)
            return base64.b64decode(decoded["image_base64"], validate=True)
        bench("transport_b64_json_roundtrip", transport_roundtrip,
              rep(100), results)

        # Media (one-shot, non stream): backend Pillow crop+resize.
        try:
            import muse_media as media
            transform = media._Transform(
                crop=(200, 100, 1400, 900), resize=(800, 533), quality=88)
            bench("media_pillow_crop_resize_q88",
                  lambda: media._backend_pillow(jpeg, transform),
                  rep(15), results)
        except Exception as exc:
            results.append({"case": "media_pillow_crop_resize_q88",
                            "median_ms": None, "min_ms": None, "repeats": 0,
                            "output_bytes": None, "error": str(exc)})

    metrics = cap.FrameMetrics()
    bench("frame_metrics_record_snapshot",
          lambda: metrics.record(12.0, len(jpeg) or 150_000,
                                 cap.ENGINE_DXGI, False),
          rep(500), results)

    report = {
        "frame": f"{W}x{H} BGRA ({len(frame)} byte)",
        "encoder": encoder,
        "jpeg_bytes": len(jpeg),
        "jpeg_output": f"{out_w}x{out_h}",
        "python": sys.version.split()[0],
        "results": results,
    }
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"frame {report['frame']}  encoder={encoder}  "
              f"jpeg={len(jpeg)} byte {out_w}x{out_h}  "
              f"python={report['python']}")
        print(f"{'case':38} {'median_ms':>10} {'min_ms':>10} "
              f"{'reps':>5} {'out_bytes':>10}")
        for row in results:
            if row["median_ms"] is None:
                print(f"{row['case']:38} {'n/a':>10}  {row.get('error', '')}")
            else:
                print(f"{row['case']:38} {row['median_ms']:10.3f} "
                      f"{row['min_ms']:10.3f} {row['repeats']:5} "
                      f"{row['output_bytes'] or 0:10}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
