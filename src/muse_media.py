#!/usr/bin/env python3
"""Azioni grafiche/social strutturate per MUSE//CONTROL (modulo autonomo).

Lavora su byte in memoria (il frame JPEG dello stream non tocca il disco,
salvo scratch temporaneo cancellato del backend Windows GDI+).

API principale::

    info   = inspect_image(jpeg_bytes)                 # parser puro, no PIL
    result = crop_jpeg(jpeg_bytes, (0.1, 0.1, 0.9, 0.9))   # box normalizzato
    result = zoom_jpeg(jpeg_bytes, center=(0.5, 0.4), factor=2.5)
    result = social_export(jpeg_bytes, preset="instagram_portrait")
    preview = social_export_preview(jpeg_bytes, "~/Pictures/MuseControl",
                                    preset="instagram_portrait")
    # preview.info["destination_path"]: percorso finale univoco
    # pre-dichiarato, anti-overwrite, senza scrivere nulla (dry-run).
    saved = social_export_to_file(jpeg_bytes, "~/Pictures/MuseControl",
                                  preset="instagram_portrait",
                                  planned_destination=preview.info[
                                      "destination_path"])
    # saved.info["destination_path"] / ["written"]: mai sovrascrive.
    result = media_action({"action": "zoom", "factor": 2}, jpeg_bytes)
    result.data  # bytes JPEG/PNG pronti da servire
    result.info  # dict JSON: backend usato, dimensioni, hash, avvisi
    level  = audio_level()   # WASAPI su Windows, onesto altrove

Backend di trasformazione, in ordine ``auto``: ffmpeg, ImageMagick,
jpegtran (solo crop lossless approssimato, se richiesto), Windows
System.Drawing (GDI+, presente su ogni Windows), Pillow se installata.
Il backend realmente usato è sempre dichiarato in ``info["backend"]``;
se nessuno è disponibile l'errore lo dice, senza fingere un risultato.
L'ispezione (dimensioni, orientamento EXIF, hash) non richiede nulla.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from muse_ps_registry import record_powershell_payload

__all__ = [
    "MediaError", "MediaResult", "inspect_image", "export_info",
    "crop_jpeg", "zoom_jpeg", "resize_image", "social_export",
    "thumbnail", "media_action", "media_capabilities",
    "social_export_preview", "social_export_to_file",
    "plan_export_destination",
    "audio_level", "AudioMeter", "SOCIAL_PRESETS", "normalize_box",
]

MAX_INPUT_BYTES = 25_000_000
MAX_PIXELS = 50_000_000
MAX_DIMENSION = 8_192

SOCIAL_PRESETS: dict[str, dict[str, Any]] = {
    "instagram_square": {"width": 1080, "height": 1080, "label": "Instagram 1:1"},
    "instagram_portrait": {"width": 1080, "height": 1350, "label": "Instagram 4:5"},
    "instagram_story": {"width": 1080, "height": 1920, "label": "Story/Reel 9:16"},
    "youtube_thumbnail": {"width": 1280, "height": 720, "label": "YouTube 16:9"},
    "x_card": {"width": 1200, "height": 675, "label": "X 16:9"},
    "facebook_link": {"width": 1200, "height": 630, "label": "Facebook link"},
    "tiktok_cover": {"width": 1080, "height": 1920, "label": "TikTok 9:16"},
}


def _child_env(extra=None):
    """Env figli interni: mai il token agente."""
    env = {k: v for k, v in os.environ.items()
           if k != "MUSE_CONTROL_AGENT_TOKEN"}
    env.update(extra or {})
    env.pop("MUSE_CONTROL_AGENT_TOKEN", None)
    # Helper subprocess (WASAPI ctypes) importano i tipi Win32
    # condivisi da src/: una sola classe GUID anche li' (v55).
    src_dir = str(Path(__file__).resolve().parent)
    existing = env.get("PYTHONPATH", "")
    parts = [part for part in existing.split(os.pathsep) if part]
    if src_dir not in parts:
        env["PYTHONPATH"] = os.pathsep.join([src_dir, *parts])
    return env


def _temp_script_file(name: str, content: str, suffix: str) -> Path:
    """Cache a helper script/source in temp (hash-named), return its path.

    Passing scripts via -EncodedCommand or big env vars risks the Windows
    command-line/environment limits (WinError 206) as they grow. La
    scrittura usa un temporaneo univoco per processo/chiamata (niente
    race tra istanze sullo stesso ``.tmp``) e ogni errore di I/O diventa
    ``MediaError`` dichiarato, mai un crash del chiamante.
    """
    if suffix == ".ps1":
        record_powershell_payload(content, name, "muse_media")
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]
    folder = Path(tempfile.gettempdir()) / "muse-control"
    target = folder / f"{name}-{digest}{suffix}"
    temporary: Path | None = None
    try:
        folder.mkdir(parents=True, exist_ok=True)
        try:
            if target.is_file() and target.read_text(
                    encoding="utf-8", errors="replace") == content:
                return target
        except OSError:
            pass
        temporary = folder / f".{name}-{os.getpid()}-{uuid.uuid4().hex}.tmp"
        temporary.write_text(content, encoding="utf-8-sig")
        try:
            temporary.replace(target)
        except OSError:
            if target.is_file() and target.read_text(
                    encoding="utf-8", errors="replace") == content:
                return target
            raise
        return target
    except OSError as exc:
        raise MediaError(f"Script temporaneo non scrivibile in {folder}: "
                         f"{exc}", "temp_script_failed", 500) from exc
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


class MediaError(Exception):
    """Errore con codice stabile e status HTTP suggerito per il coordinatore."""

    def __init__(self, message: str, code: str = "media_error",
                 status: int = 400,
                 details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        result = {"error": str(self), "code": self.code,
                  "status": self.status}
        if self.details:
            result["details"] = self.details
            result.update({key: value for key, value
                           in self.details.items()
                           if key not in result})
        return result


@dataclass
class MediaResult:
    data: bytes = b""
    info: dict[str, Any] = field(default_factory=dict)

    def to_dict(self, include_data_base64: bool = False) -> dict[str, Any]:
        result = dict(self.info)
        result["bytes"] = len(self.data)
        if include_data_base64 and self.data:
            result["data_base64"] = base64.b64encode(self.data).decode("ascii")
        return result


# --- Ispezione pura (nessuna dipendenza) -------------------------------------

def _parse_exif_orientation(app1: bytes) -> int | None:
    """Orientamento EXIF (tag 0x0112) da un segmento APP1 JPEG."""
    if not app1.startswith(b"Exif\x00\x00") or len(app1) < 14:
        return None
    tiff = app1[6:]
    try:
        endian = "<" if tiff[:2] == b"II" else ">" if tiff[:2] == b"MM" else None
        if endian is None:
            return None
        ifd_offset = struct.unpack(endian + "I", tiff[4:8])[0]
        if ifd_offset + 2 > len(tiff):
            return None
        count = struct.unpack(
            endian + "H", tiff[ifd_offset:ifd_offset + 2])[0]
        for index in range(count):
            entry = tiff[ifd_offset + 2 + index * 12:
                         ifd_offset + 14 + index * 12]
            if len(entry) < 12:
                break
            tag, _type, _num = struct.unpack(endian + "HHI", entry[:8])
            if tag == 0x0112:
                value = struct.unpack(endian + "H", entry[8:10])[0]
                return value if 1 <= value <= 8 else None
    except (struct.error, IndexError):
        return None
    return None


def _inspect_jpeg(data: bytes) -> dict[str, Any] | None:
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return None
    info: dict[str, Any] = {"format": "jpeg", "progressive": False,
                            "has_exif": False, "orientation": None}
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            break
        marker = data[pos + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            pos += 2
            continue
        if marker == 0xDA:  # SOS: inizia lo scan, header finiti
            break
        length = struct.unpack(">H", data[pos + 2:pos + 4])[0]
        if length < 2 or pos + 2 + length > len(data):
            return None  # segmento malformato/troncato: niente loop
        segment = data[pos + 4:pos + 2 + length]
        if marker == 0xE1 and segment.startswith(b"Exif\x00\x00"):
            info["has_exif"] = True
            info["orientation"] = _parse_exif_orientation(segment)
        elif marker in (0xC0, 0xC1, 0xC2) and len(segment) >= 6:
            info["bit_depth"] = segment[0]
            info["height"] = struct.unpack(">H", segment[1:3])[0]
            info["width"] = struct.unpack(">H", segment[3:5])[0]
            info["components"] = segment[5]
            info["progressive"] = marker == 0xC2
            return info
        pos += 2 + length
    return info if "width" in info else None


def _inspect_png(data: bytes) -> dict[str, Any] | None:
    if len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    if data[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", data[16:24])
    return {"format": "png", "width": width, "height": height,
            "bit_depth": data[24], "color_type": data[25],
            "has_exif": b"eXIf" in data[:65_536], "orientation": None,
            "progressive": data[28] == 1}


def _inspect_gif_webp(data: bytes) -> dict[str, Any] | None:
    if len(data) >= 10 and data[:6] in (b"GIF87a", b"GIF89a"):
        width, height = struct.unpack("<HH", data[6:10])
        return {"format": "gif", "width": width, "height": height,
                "has_exif": False, "orientation": None}
    if len(data) >= 30 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        if data[12:16] == b"VP8X":
            width = int.from_bytes(data[24:27], "little") + 1
            height = int.from_bytes(data[27:30], "little") + 1
            return {"format": "webp", "width": width, "height": height,
                    "has_exif": bool(data[20] & 0x08), "orientation": None}
        if data[12:16] == b"VP8 " and len(data) >= 30 \
                and data[23:26] == b"\x9d\x01\x2a":
            width = struct.unpack("<H", data[26:28])[0] & 0x3FFF
            height = struct.unpack("<H", data[28:30])[0] & 0x3FFF
            return {"format": "webp", "width": width, "height": height,
                    "has_exif": False, "orientation": None}
        if data[12:16] == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
            bits = int.from_bytes(data[21:25], "little")
            return {"format": "webp", "width": (bits & 0x3FFF) + 1,
                    "height": ((bits >> 14) & 0x3FFF) + 1,
                    "has_exif": False, "orientation": None}
        return {"format": "webp", "has_exif": False, "orientation": None}
    return None


def inspect_image(data: bytes, filename: str = "") -> dict[str, Any]:
    """Dimensioni/formato/hash dai soli header: veloce, senza decodifica."""
    if not data:
        raise MediaError("Immagine vuota", "image_empty")
    if len(data) > MAX_INPUT_BYTES:
        raise MediaError(f"Immagine oltre {MAX_INPUT_BYTES} byte",
                         "image_too_large", 413)
    info = _inspect_jpeg(data) or _inspect_png(data) \
        or _inspect_gif_webp(data)
    if info is None:
        raise MediaError("Formato immagine non riconosciuto "
                         "(atteso JPEG/PNG/GIF/WebP)", "image_unknown", 415)
    width, height = info.get("width"), info.get("height")
    if not isinstance(width, int) or not isinstance(height, int) \
            or width < 1 or height < 1:
        raise MediaError(
            "Dimensioni immagine assenti o nulle negli header "
            f"({info.get('format')}: {width}x{height})",
            "image_dimensions_missing", 415)
    orientation = info.get("orientation")
    swapped = orientation in (5, 6, 7, 8)
    info.update({
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "filename": Path(filename).name if filename else "",
        "display_width": height if swapped else width,
        "display_height": width if swapped else height,
    })
    if True:
        info["aspect_ratio"] = round(width / height, 4)
        info["megapixels"] = round(width * height / 1_000_000, 2)
        info["pixels"] = width * height
    return info


def export_info(data: bytes, filename: str = "") -> dict[str, Any]:
    """Ispezione + prontezza social: preset raggiungibili senza upscale."""
    info = inspect_image(data, filename)
    width = info.get("display_width") or 0
    height = info.get("display_height") or 0
    warnings: list[str] = []
    if info.get("orientation") not in (None, 1):
        warnings.append("orientamento EXIF da applicare prima del crop")
    if info.get("has_exif"):
        warnings.append("EXIF presente: valutare rimozione metadati "
                        "prima della pubblicazione")
    if len(data) > 10_000_000:
        warnings.append("file oltre 10 MB: molte piattaforme lo ricomprimono")
    if width and width < 720:
        warnings.append("larghezza sotto 720 px: qualità social limitata")
    presets: dict[str, Any] = {}
    recommended = None
    best_delta = None
    for name, preset in SOCIAL_PRESETS.items():
        if not width or not height:
            break
        scale = max(preset["width"] / width, preset["height"] / height)
        delta = abs((width / height)
                    - (preset["width"] / preset["height"]))
        presets[name] = {
            "width": preset["width"], "height": preset["height"],
            "upscale_factor": round(scale, 3),
            "needs_upscale": scale > 1.0,
        }
        if scale <= 1.25 and (best_delta is None or delta < best_delta):
            best_delta, recommended = delta, name
    info.update({"social_presets": presets,
                 "recommended_preset": recommended,
                 "warnings": warnings})
    return info


# --- Geometria -----------------------------------------------------------------

def _finite_float(value: Any, code: str, label: str) -> float:
    if isinstance(value, bool) or value is None:
        raise MediaError(f"{label} non valido: {value!r}", code)
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise MediaError(f"{label} non numerico: {value!r}", code) from exc
    if not math.isfinite(number):
        raise MediaError(f"{label} non finito: {value!r}", code)
    return number


def _positive_int(value: Any, code: str, label: str,
                  maximum: int = MAX_DIMENSION) -> int:
    number = _finite_float(value, code, label)
    if number != int(number) or not 1 <= int(number) <= maximum:
        raise MediaError(
            f"{label} deve essere un intero 1..{maximum}: {value!r}", code)
    return int(number)


def _validate_center(center: Sequence[float]) -> tuple[float, float]:
    """Punto focale normalizzato: 2 coordinate finite (clamp a 0..1)."""
    try:
        items = list(center)  # type: ignore[arg-type]
    except TypeError as exc:
        raise MediaError("Centro deve essere [x, y]", "center_invalid") from exc
    if len(items) != 2:
        raise MediaError("Centro deve avere 2 coordinate", "center_invalid")
    cx = _finite_float(items[0], "center_invalid", "Centro x")
    cy = _finite_float(items[1], "center_invalid", "Centro y")
    return max(0.0, min(1.0, cx)), max(0.0, min(1.0, cy))


def normalize_box(box: Sequence[float], width: int, height: int,
                  mode: str = "normalized") -> tuple[int, int, int, int]:
    """Box (x0,y0,x1,y1) normalizzato 0..1 o in pixel -> pixel interi validi.

    Ordine e finitezza sono obbligatori: un box invertito, vuoto,
    non finito o interamente fuori dall'immagine è un errore dichiarato,
    mai un crop a sorpresa da 1 px sul bordo. Le coordinate parzialmente
    fuori range vengono agganciate (clamp) ai bordi.
    """
    width = _positive_int(width, "box_invalid", "Larghezza sorgente",
                          maximum=1_000_000)
    height = _positive_int(height, "box_invalid", "Altezza sorgente",
                           maximum=1_000_000)
    try:
        items = list(box)  # type: ignore[arg-type]
    except TypeError as exc:
        raise MediaError("Box deve avere 4 coordinate", "box_invalid") from exc
    if len(items) != 4:
        raise MediaError("Box deve avere 4 coordinate", "box_invalid")
    x0, y0, x1, y1 = (_finite_float(v, "box_invalid", "Coordinata box")
                      for v in items)
    if x1 <= x0 or y1 <= y0:
        raise MediaError(
            f"Box invertito o vuoto: [{x0}, {y0}, {x1}, {y1}] "
            "(serve x1>x0 e y1>y0)", "box_invalid")
    if mode == "normalized":
        x0, x1 = x0 * width, x1 * width
        y0, y1 = y0 * height, y1 * height
    elif mode != "pixels":
        raise MediaError(f"Modalità box non valida: {mode}", "box_invalid")
    if x1 <= 0 or y1 <= 0 or x0 >= width or y0 >= height:
        raise MediaError("Box interamente fuori dall'immagine",
                         "box_invalid")
    left = max(0, min(width - 1, int(round(x0))))
    top = max(0, min(height - 1, int(round(y0))))
    right = max(left + 1, min(width, int(round(x1))))
    bottom = max(top + 1, min(height, int(round(y1))))
    if right - left < 1 or bottom - top < 1:  # pragma: no cover
        raise MediaError("Box di crop vuoto", "box_invalid")
    return left, top, right, bottom


def _focal_crop_box(width: int, height: int, aspect: float,
                    center: Sequence[float]) -> tuple[int, int, int, int]:
    aspect = _finite_float(aspect, "fit_invalid", "Rapporto d'aspetto")
    if aspect <= 0:
        raise MediaError("Rapporto d'aspetto deve essere positivo",
                         "fit_invalid")
    cx_norm, cy_norm = _validate_center(center)
    cx, cy = cx_norm * width, cy_norm * height
    if width / height > aspect:
        crop_w, crop_h = max(1, round(height * aspect)), height
    else:
        crop_w, crop_h = width, max(1, round(width / aspect))
    crop_w, crop_h = min(crop_w, width), min(crop_h, height)
    left = round(max(0, min(width - crop_w, cx - crop_w / 2)))
    top = round(max(0, min(height - crop_h, cy - crop_h / 2)))
    return left, top, left + crop_w, top + crop_h


def _validate_quality(quality: int) -> int:
    return _positive_int(quality, "quality_invalid", "Qualità JPEG",
                         maximum=100)


def _validate_background(background: str) -> str:
    if not isinstance(background, str) or not re.fullmatch(
            r"#[0-9a-fA-F]{6}", background or ""):
        raise MediaError("Sfondo deve essere #RRGGBB", "background_invalid")
    return background.lower()


@dataclass
class _Transform:
    crop: tuple[int, int, int, int] | None = None
    resize: tuple[int, int] | None = None
    canvas: tuple[int, int] | None = None  # pad centrato su sfondo
    background: str = "#000000"
    quality: int = 88
    output_format: str = "jpeg"


def _check_output_size(transform: _Transform,
                       source: tuple[int, int]) -> tuple[int, int]:
    if transform.canvas:
        width, height = transform.canvas
    elif transform.resize:
        width, height = transform.resize
    elif transform.crop:
        width = transform.crop[2] - transform.crop[0]
        height = transform.crop[3] - transform.crop[1]
    else:
        width, height = source
    if width < 1 or height < 1 or width > MAX_DIMENSION \
            or height > MAX_DIMENSION or width * height > MAX_PIXELS:
        raise MediaError(f"Dimensioni output non consentite: "
                         f"{width}x{height}", "output_too_large", 413)
    return width, height


# --- Backend -------------------------------------------------------------------

def _powershell_executable() -> tuple[str | None, str | None]:
    """(percorso, tipo dichiarato): Windows PowerShell o pwsh (7+).

    Il tipo va dichiarato in info/capabilities: System.Drawing via
    pwsh/.NET moderno non è lo stesso ambiente di powershell.exe 5.1.
    """
    exe = shutil.which("powershell.exe")
    if exe:
        return exe, "windows_powershell"
    exe = shutil.which("pwsh") or shutil.which("pwsh.exe")
    if exe:
        return exe, "pwsh"
    return None, None


def _magick_executable() -> str | None:
    """ImageMagick: su Windows SOLO ``magick``.

    ``convert.exe`` su Windows è l'utilità di conversione filesystem
    (FAT->NTFS), non ImageMagick: usarla come backend è un errore.
    Fuori da Windows ``convert`` è il nome storico di ImageMagick.
    """
    exe = shutil.which("magick")
    if exe:
        return exe
    if platform.system() != "Windows":
        return shutil.which("convert")
    return None


def _backend_ffmpeg(data: bytes, t: _Transform, timeout: float = 60.0) -> bytes:
    filters = []
    if t.crop:
        left, top, right, bottom = t.crop
        filters.append(f"crop={right-left}:{bottom-top}:{left}:{top}")
    if t.resize:
        filters.append(f"scale={t.resize[0]}:{t.resize[1]}:flags=lanczos")
    if t.canvas:
        color = "0x" + t.background[1:]
        filters.append(f"pad={t.canvas[0]}:{t.canvas[1]}:"
                       f"(ow-iw)/2:(oh-ih)/2:color={color}")
    codec = "mjpeg" if t.output_format == "jpeg" else "png"
    command = ["ffmpeg", "-v", "error", "-i", "pipe:0"]
    if filters:
        command += ["-vf", ",".join(filters)]
    command += ["-frames:v", "1"]
    if t.output_format == "jpeg":
        command += ["-q:v", str(max(2, min(31, round(31 - t.quality * 0.29))))]
    command += ["-f", "image2pipe", "-vcodec", codec, "pipe:1"]
    completed = subprocess.run(command, input=data, capture_output=True,
                               timeout=max(0.1, timeout), check=False, env=_child_env())
    if completed.returncode != 0 or not completed.stdout:
        raise MediaError("ffmpeg: " + completed.stderr.decode(
            "utf-8", errors="replace")[:300], "backend_failed", 500)
    return completed.stdout


def _backend_magick(data: bytes, t: _Transform,
                    executable: str, timeout: float = 60.0) -> bytes:
    command = [executable, "-", "-auto-orient"]
    if t.crop:
        left, top, right, bottom = t.crop
        command += ["-crop", f"{right-left}x{bottom-top}+{left}+{top}",
                    "+repage"]
    if t.resize:
        command += ["-resize", f"{t.resize[0]}x{t.resize[1]}!"]
    if t.canvas:
        command += ["-background", t.background, "-gravity", "center",
                    "-extent", f"{t.canvas[0]}x{t.canvas[1]}"]
    if t.output_format == "jpeg":
        command += ["-quality", str(t.quality)]
    command.append("jpg:-" if t.output_format == "jpeg" else "png:-")
    completed = subprocess.run(command, input=data, capture_output=True,
                               timeout=max(0.1, timeout), check=False, env=_child_env())
    if completed.returncode != 0 or not completed.stdout:
        raise MediaError("ImageMagick: " + completed.stderr.decode(
            "utf-8", errors="replace")[:300], "backend_failed", 500)
    return completed.stdout


def _backend_jpegtran(data: bytes, t: _Transform, timeout: float = 60.0) -> bytes:
    """Crop lossless: il box viene allineato ai blocchi MCU da jpegtran."""
    if not t.crop or t.resize or t.canvas or t.output_format != "jpeg":
        raise MediaError("jpegtran supporta solo crop JPEG lossless",
                         "backend_unsupported")
    left, top, right, bottom = t.crop
    completed = subprocess.run(
        ["jpegtran", "-crop", f"{right-left}x{bottom-top}+{left}+{top}",
         "-copy", "none"],
        input=data, capture_output=True, timeout=max(0.1, timeout), check=False, env=_child_env())
    if completed.returncode != 0 or not completed.stdout:
        raise MediaError("jpegtran: " + completed.stderr.decode(
            "utf-8", errors="replace")[:300], "backend_failed", 500)
    return completed.stdout


_WINDOWS_DRAWING_SCRIPT = r"""
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
Add-Type -AssemblyName System.Drawing
$src=[System.Drawing.Image]::FromFile($env:MUSE_CONTROL_MEDIA_IN)
$owned=New-Object System.Collections.Generic.List[System.IDisposable]
try {
  $img=$src
  if ($env:MUSE_CONTROL_MEDIA_CROP) {
    $p=$env:MUSE_CONTROL_MEDIA_CROP.Split(',') | ForEach-Object { [int]$_ }
    $rect=New-Object System.Drawing.Rectangle($p[0],$p[1],$p[2],$p[3])
    $bmp=New-Object System.Drawing.Bitmap($p[2],$p[3]); $owned.Add($bmp)
    $g=[System.Drawing.Graphics]::FromImage($bmp)
    try {
      $g.DrawImage($img,(New-Object System.Drawing.Rectangle(0,0,$p[2],$p[3])),$rect,[System.Drawing.GraphicsUnit]::Pixel)
    } finally { $g.Dispose() }
    $img=$bmp
  }
  if ($env:MUSE_CONTROL_MEDIA_RESIZE) {
    $p=$env:MUSE_CONTROL_MEDIA_RESIZE.Split(',') | ForEach-Object { [int]$_ }
    $bmp=New-Object System.Drawing.Bitmap($p[0],$p[1]); $owned.Add($bmp)
    $g=[System.Drawing.Graphics]::FromImage($bmp)
    try {
      $g.InterpolationMode=[System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
      $g.DrawImage($img,0,0,$p[0],$p[1])
    } finally { $g.Dispose() }
    $img=$bmp
  }
  if ($env:MUSE_CONTROL_MEDIA_CANVAS) {
    $p=$env:MUSE_CONTROL_MEDIA_CANVAS.Split(',') | ForEach-Object { [int]$_ }
    $bmp=New-Object System.Drawing.Bitmap($p[0],$p[1]); $owned.Add($bmp)
    $g=[System.Drawing.Graphics]::FromImage($bmp)
    try {
      $color=[System.Drawing.ColorTranslator]::FromHtml($env:MUSE_CONTROL_MEDIA_BG)
      $g.Clear($color)
      $x=[int](($p[0]-$img.Width)/2); $y=[int](($p[1]-$img.Height)/2)
      $g.DrawImage($img,$x,$y,$img.Width,$img.Height)
    } finally { $g.Dispose() }
    $img=$bmp
  }
  if ($env:MUSE_CONTROL_MEDIA_FORMAT -eq 'png') {
    $img.Save($env:MUSE_CONTROL_MEDIA_OUT,[System.Drawing.Imaging.ImageFormat]::Png)
  } else {
    $codec=[System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() |
      Where-Object { $_.MimeType -eq 'image/jpeg' } | Select-Object -First 1
    $params=New-Object System.Drawing.Imaging.EncoderParameters(1)
    try {
      $param=New-Object System.Drawing.Imaging.EncoderParameter(
        [System.Drawing.Imaging.Encoder]::Quality,[long][int]$env:MUSE_CONTROL_MEDIA_QUALITY)
      try {
        $params.Param[0]=$param
        $img.Save($env:MUSE_CONTROL_MEDIA_OUT,$codec,$params)
      } finally { $param.Dispose() }
    } finally { $params.Dispose() }
  }
} finally {
  foreach ($item in $owned) { try { $item.Dispose() } catch { } }
  $src.Dispose()
}
"""

def _backend_windows_gdiplus(data: bytes, t: _Transform, timeout: float = 60.0) -> bytes:
    """System.Drawing via PowerShell: nessun PIL richiesto su Windows.

    Usa file scratch in una cartella temporanea cancellata a fine azione;
    input/output restano byte in memoria per il chiamante.
    """
    powershell, _kind = _powershell_executable()
    if not powershell:
        raise MediaError("PowerShell non trovato (né powershell.exe "
                         "né pwsh)", "backend_missing", 500)
    script_file = _temp_script_file(
        "media-drawing", _WINDOWS_DRAWING_SCRIPT, ".ps1")
    with tempfile.TemporaryDirectory(prefix="muse-control-media-", ignore_cleanup_errors=True) as tmp:
        in_path = Path(tmp) / "in.img"
        out_path = Path(tmp) / "out.img"
        in_path.write_bytes(data)
        env = _child_env()
        env.update({
            "MUSE_CONTROL_MEDIA_IN": str(in_path), "MUSE_CONTROL_MEDIA_OUT": str(out_path),
            "MUSE_CONTROL_MEDIA_FORMAT": t.output_format,
            "MUSE_CONTROL_MEDIA_QUALITY": str(t.quality),
            "MUSE_CONTROL_MEDIA_BG": t.background,
            "MUSE_CONTROL_MEDIA_CROP": ",".join(map(str, (
                t.crop[0], t.crop[1], t.crop[2] - t.crop[0],
                t.crop[3] - t.crop[1]))) if t.crop else "",
            "MUSE_CONTROL_MEDIA_RESIZE": ",".join(map(str, t.resize))
            if t.resize else "",
            "MUSE_CONTROL_MEDIA_CANVAS": ",".join(map(str, t.canvas))
            if t.canvas else "",
        })
        completed = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive",
             "-ExecutionPolicy", "Bypass", "-File", str(script_file)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
             timeout=max(0.1, timeout), env=env,
             check=False)
        if completed.returncode != 0 or not out_path.is_file():
            raise MediaError("System.Drawing: "
                             + (completed.stderr or completed.stdout)[:300],
                             "backend_failed", 500)
        return out_path.read_bytes()


def _backend_pillow(data: bytes, t: _Transform,
                    timeout: float = 60.0) -> bytes:
    # timeout non applicabile in-process: lo impone la deadline totale
    # del chiamante tra un backend e l'altro (dichiarato, non finto).
    _ = timeout
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:
        raise MediaError("Pillow non installata", "backend_missing",
                         500) from exc
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    owned: list[Any] = []
    try:
        with Image.open(io.BytesIO(data)) as opened:
            image = ImageOps.exif_transpose(opened)
            if image is not opened:
                owned.append(image)
            if t.crop:
                cropped = image.crop(t.crop)
                owned.append(cropped)
                image = cropped
            if t.resize:
                resized = image.resize(t.resize, Image.LANCZOS)
                owned.append(resized)
                image = resized
            if t.canvas:
                rgb = tuple(int(t.background[i:i + 2], 16)
                            for i in (1, 3, 5))
                canvas = Image.new("RGB", t.canvas, rgb)
                owned.append(canvas)
                converted = (image if image.mode == "RGB"
                             else image.convert("RGB"))
                if converted is not image:
                    owned.append(converted)
                canvas.paste(converted,
                             ((t.canvas[0] - image.width) // 2,
                              (t.canvas[1] - image.height) // 2))
                image = canvas
            buffer = io.BytesIO()
            if t.output_format == "jpeg":
                # convert("RGB") su un'immagine gia' RGB la copia:
                # canvas e sorgenti JPEG sono gia' RGB.
                rgb_image = (image if image.mode == "RGB"
                             else image.convert("RGB"))
                if rgb_image is not image:
                    owned.append(rgb_image)
                rgb_image.save(buffer, "JPEG", quality=t.quality,
                               optimize=True)
            else:
                image.save(buffer, "PNG", optimize=True)
            return buffer.getvalue()
    finally:
        for item in owned:
            try:
                item.close()
            except Exception:
                pass


def _available_backends() -> list[str]:
    backends = []
    if shutil.which("ffmpeg"):
        backends.append("ffmpeg")
    if _magick_executable():
        backends.append("imagemagick")
    if shutil.which("jpegtran"):
        backends.append("jpegtran")
    if platform.system() == "Windows" and _powershell_executable()[0]:
        backends.append("windows_gdiplus")
    try:
        import PIL  # noqa: F401
        backends.append("pillow")
    except ImportError:
        pass
    return backends


def media_capabilities() -> dict[str, Any]:
    """Cosa può fare davvero questa macchina, senza promesse."""
    backends = _available_backends()
    # Probe una sola volta per chiamata: shutil.which() ripete stat su
    # PATH a ogni invocazione e qui veniva chiamato 3 volte.
    powershell_exe, powershell_kind = _powershell_executable()
    magick_exe = _magick_executable()
    return {
        "platform": platform.system(),
        "backends": backends,
        "inspect_without_dependencies": True,
        "crop_resize_available": bool(
            set(backends) & {"ffmpeg", "imagemagick", "windows_gdiplus",
                             "pillow"}),
        "lossless_crop_available": "jpegtran" in backends,
        "audio_meter_supported": platform.system() == "Windows",
        "audio_meter_supported_platform": platform.system() == "Windows",
        "audio_meter_available": None,
        "audio_meter_last_error": None,
        "audio_meter_status": ("da verificare alla prima lettura"
                               if platform.system() == "Windows"
                               else "non disponibile su questa piattaforma"),
        "audio_meter_source": "wasapi" if platform.system() == "Windows"
        else None,
        "powershell": powershell_exe,
        "powershell_kind": powershell_kind,
        "imagemagick_executable": magick_exe,
        "audio_scale": AUDIO_SCALE,
        "audio_device": None,  # noto solo alla lettura (audio_level)
        "max_input_bytes": MAX_INPUT_BYTES,
        "max_pixels": MAX_PIXELS,
        "social_presets": {name: {"width": p["width"], "height": p["height"]}
                           for name, p in SOCIAL_PRESETS.items()},
        "social_export_preview": True,
        "social_export_anti_overwrite": True,
        "social_export_preview_token": True,
        "social_export_destination_freeze": True,
    }


#: Deadline totale per una trasformazione, tutti i backend inclusi:
#: senza, 5 backend da 60 s l'uno terrebbero occupata la richiesta 5 min.
TRANSFORM_DEADLINE_SECONDS = 90.0


def _run_transform(data: bytes, transform: _Transform, action: str,
                   backend: str = "auto",
                   prefer_lossless: bool = False,
                   deadline_seconds: float = TRANSFORM_DEADLINE_SECONDS,
                   _source: dict[str, Any] | None = None
                   ) -> MediaResult:
    # _source: inspect gia' fatto dal chiamante sullo stesso data
    # (crop/zoom/resize/social): riusarlo evita un secondo sha256
    # dell'intero input. Solo lettura, mai mutato qui.
    source = _source if _source is not None else inspect_image(data)
    width = source.get("display_width") or 0
    height = source.get("display_height") or 0
    if not width or not height:
        raise MediaError("Dimensioni sorgente non leggibili dagli header",
                         "image_unknown", 415)
    if width * height > MAX_PIXELS:
        raise MediaError("Immagine sorgente oltre il tetto pixel",
                         "image_too_large", 413)
    expected = _check_output_size(transform, (width, height))
    orientation = source.get("orientation")
    available = _available_backends()
    if backend != "auto":
        order = [backend]
    elif prefer_lossless and transform.crop and not transform.resize \
            and not transform.canvas and transform.output_format == "jpeg":
        order = ["jpegtran"] + [b for b in available if b != "jpegtran"]
    else:
        order = [b for b in available if b != "jpegtran"]
    errors: list[str] = []
    deadline = time.monotonic() + max(0.1, float(deadline_seconds))
    for name in order:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            errors.append(
                f"deadline totale {deadline_seconds:g}s superata "
                "prima di provare altri backend")
            break
        if name not in available:
            errors.append(f"{name}: non disponibile")
            continue
        if orientation not in (None, 1) and name in (
                "jpegtran", "windows_gdiplus") and backend == "auto":
            errors.append(f"{name}: non applica orientamento EXIF")
            continue
        try:
            # Anche inspect/format/dimensioni dell'output stanno nel try:
            # un backend che produce spazzatura non deve far fallire
            # l'intera azione in auto, si prova il prossimo.
            if name == "ffmpeg":
                output = _backend_ffmpeg(data, transform, timeout=remaining)
            elif name == "imagemagick":
                output = _backend_magick(
                    data, transform, _magick_executable() or "",
                    timeout=remaining)
            elif name == "jpegtran":
                output = _backend_jpegtran(data, transform,
                                           timeout=remaining)
            elif name == "windows_gdiplus":
                output = _backend_windows_gdiplus(data, transform,
                                                  timeout=remaining)
            elif name == "pillow":
                output = _backend_pillow(data, transform, timeout=remaining)
            else:
                errors.append(f"{name}: backend sconosciuto")
                continue
            result_info = inspect_image(output)
            if result_info["format"] != transform.output_format:
                raise MediaError(
                    f"formato output {result_info['format']} != richiesto "
                    f"{transform.output_format}", "backend_failed", 500)
            actual = (result_info.get("display_width"),
                      result_info.get("display_height"))
            exact = actual == expected
            if not exact and name != "jpegtran":
                raise MediaError(
                    f"dimensioni {actual} != attese {expected}",
                    "backend_failed", 500)
        except (MediaError, OSError, subprocess.TimeoutExpired) as exc:
            errors.append(f"{name}: {exc}")
            if backend != "auto":
                raise
            continue
        info = {
            "action": action, "backend": name,
            "format": result_info["format"],
            "width": actual[0], "height": actual[1],
            "exact_dimensions": exact,
            "lossless": name == "jpegtran",
            "orientation_applied": orientation not in (None, 1)
            and name in ("ffmpeg", "imagemagick", "pillow"),
            "source": {"width": width, "height": height,
                       "format": source["format"],
                       "sha256": source["sha256"]},
            "sha256": result_info["sha256"],
            "quality": transform.quality
            if transform.output_format == "jpeg" else None,
            "backend_errors_before_success": list(errors),
            "powershell_kind": (_powershell_executable()[1]
                                if name == "windows_gdiplus" else None),
            "imagemagick_executable": (_magick_executable()
                                       if name == "imagemagick" else None),
        }
        # Stato crop unico e coerente in ogni risultato, anche senza crop.
        # Coordinate: pixel della sorgente (origine alto-sinistra);
        # crop_box_normalized è lo stesso box in 0..1, così pagina e
        # semantica non devono indovinare la scala.
        info["crop_applied"] = transform.crop is not None
        info["crop_enabled"] = transform.crop is not None
        info["crop_box"] = list(transform.crop) if transform.crop else None
        info["crop_box_normalized"] = (
            [round(transform.crop[0] / width, 6),
             round(transform.crop[1] / height, 6),
             round(transform.crop[2] / width, 6),
             round(transform.crop[3] / height, 6)]
            if transform.crop else None)
        info["coordinate_space"] = {
            "units": "source_pixels", "origin": "top-left",
            "source_width": width, "source_height": height,
            "crop_box": info["crop_box"],
            "crop_box_normalized": info["crop_box_normalized"],
        }
        info["written"] = False
        info["destination_path"] = None
        return MediaResult(data=output, info=info)
    raise MediaError(
        "Nessun backend grafico disponibile o funzionante: "
        + "; ".join(errors or ["ffmpeg/ImageMagick/Pillow assenti"]),
        "backend_missing", 500)


# --- Azioni strutturate ----------------------------------------------------------

def crop_jpeg(data: bytes, box: Sequence[float], *,
              box_mode: str = "normalized", quality: int = 88,
              output_format: str = "jpeg", max_width: int | None = None,
              backend: str = "auto",
              prefer_lossless: bool = False) -> MediaResult:
    """Crop server-side su JPEG in memoria; box normalizzato o in pixel."""
    source = inspect_image(data)
    width, height = source["display_width"], source["display_height"]
    pixel_box = normalize_box(box, width, height, box_mode)
    resize = None
    crop_w, crop_h = pixel_box[2] - pixel_box[0], pixel_box[3] - pixel_box[1]
    if max_width is not None:
        max_width = _positive_int(max_width, "crop_invalid", "max_width")
        if crop_w > max_width:
            scale = max_width / crop_w
            resize = (max_width, max(1, round(crop_h * scale)))
    return _run_transform(data, _Transform(
        crop=pixel_box, resize=resize,
        quality=_validate_quality(quality),
        output_format=_validate_format(output_format)),
        "crop", backend, prefer_lossless, _source=source)


def zoom_jpeg(data: bytes, *, center: Sequence[float] = (0.5, 0.5),
              factor: float = 2.0,
              output_size: Sequence[int] | None = None,
              quality: int = 88, output_format: str = "jpeg",
              backend: str = "auto") -> MediaResult:
    """Zoom su un punto focale: crop centrato riportato a dimensione utile."""
    factor = _finite_float(factor, "zoom_invalid", "Fattore zoom")
    if not 1.0 < factor <= 10.0:
        raise MediaError("Fattore zoom fuori da 1..10", "zoom_invalid")
    center_x, center_y = _validate_center(center)
    source = inspect_image(data)
    width, height = source["display_width"], source["display_height"]
    crop_w = min(width, max(16, int(width / factor)))
    crop_h = min(height, max(16, int(height / factor)))
    cx = center_x * width
    cy = center_y * height
    left = round(max(0, min(width - crop_w, cx - crop_w / 2)))
    top = round(max(0, min(height - crop_h, cy - crop_h / 2)))
    if output_size is not None:
        try:
            size_items = list(output_size)  # type: ignore[arg-type]
        except TypeError as exc:
            raise MediaError("output_size deve essere [w, h]",
                             "zoom_invalid") from exc
        if len(size_items) != 2:
            raise MediaError("output_size deve avere 2 dimensioni",
                             "zoom_invalid")
        resize = (_positive_int(size_items[0], "zoom_invalid",
                                "output_size larghezza"),
                  _positive_int(size_items[1], "zoom_invalid",
                                "output_size altezza"))
    else:
        resize = (width, height)
    result = _run_transform(data, _Transform(
        crop=(left, top, left + crop_w, top + crop_h), resize=resize,
        quality=_validate_quality(quality),
        output_format=_validate_format(output_format)), "zoom", backend,
        _source=source)
    result.info["zoom_factor"] = factor
    # Fattore reale dopo clamp ai bordi/dimensioni minime: può differire.
    result.info["zoom_factor_effective"] = round(
        min(width / crop_w, height / crop_h), 4)
    result.info["center"] = [center_x, center_y]
    result.info["center_requested"] = [center_x, center_y]
    # Centro effettivo del crop applicato (clampato dentro il frame):
    # è questo che allinea semantica e coordinate, non quello chiesto
    # fuori bordo.
    result.info["center_applied"] = [
        round((left + crop_w / 2) / width, 6),
        round((top + crop_h / 2) / height, 6)]
    result.info["center_applied_pixels"] = [
        round(left + crop_w / 2, 2), round(top + crop_h / 2, 2)]
    return result


def resize_image(data: bytes, *, width: int | None = None,
                 height: int | None = None,
                 max_dimension: int | None = None,
                 allow_upscale: bool = False, quality: int = 88,
                 output_format: str = "jpeg",
                 backend: str = "auto") -> MediaResult:
    source = inspect_image(data)
    src_w, src_h = source["display_width"], source["display_height"]
    width = (_positive_int(width, "resize_invalid", "width")
             if width is not None else None)
    height = (_positive_int(height, "resize_invalid", "height")
              if height is not None else None)
    max_dimension = (_positive_int(max_dimension, "resize_invalid",
                                   "max_dimension")
                     if max_dimension is not None else None)
    if width and height:
        target = (width, height)
    elif width:
        target = (width, max(1, round(src_h * width / src_w)))
    elif height:
        target = (max(1, round(src_w * height / src_h)), height)
    elif max_dimension:
        scale = min(1.0, max_dimension / max(src_w, src_h)) \
            if not allow_upscale else max_dimension / max(src_w, src_h)
        target = (max(1, round(src_w * scale)),
                  max(1, round(src_h * scale)))
    else:
        raise MediaError("Specifica width, height o max_dimension",
                         "resize_invalid")
    if not allow_upscale and (target[0] > src_w or target[1] > src_h):
        scale = min(src_w / target[0], src_h / target[1], 1.0)
        target = (max(1, int(target[0] * scale)),
                  max(1, int(target[1] * scale)))
    result = _run_transform(data, _Transform(
        resize=target, quality=_validate_quality(quality),
        output_format=_validate_format(output_format)), "resize", backend,
        _source=source)
    result.info["resize_requested"] = {
        "width": width, "height": height,
        "max_dimension": max_dimension, "allow_upscale": bool(allow_upscale)}
    result.info["resize_applied"] = list(target)
    return result


def thumbnail(data: bytes, max_dimension: int = 480, quality: int = 80,
              backend: str = "auto") -> MediaResult:
    result = resize_image(data, max_dimension=max_dimension,
                          quality=quality, backend=backend)
    result.info["action"] = "thumbnail"
    return result


def social_export(data: bytes, preset: str = "instagram_portrait", *,
                  fit: str = "cover",
                  center: Sequence[float] = (0.5, 0.5),
                  background: str = "#000000", quality: int = 90,
                  output_format: str = "jpeg",
                  backend: str = "auto",
                  crop_enabled: bool | None = None) -> MediaResult:
    """Export alle dimensioni esatte del preset (byte in memoria).

    ``cover`` ritaglia intorno al punto focale; ``contain`` non taglia
    nulla e riempie con ``background``. L'upscale, se serve, è dichiarato.
    ``crop_enabled`` è il toggle unico: False forza ``contain`` (niente
    crop), True forza ``cover``; il risultato dichiara ``fit`` effettivo,
    ``fit_requested``, ``crop_enabled`` e ``crop_applied`` coerenti.
    Non scrive su disco: per il file usare ``social_export_to_file``
    dopo ``social_export_preview`` (destinazione pre-dichiarata).
    """
    if preset not in SOCIAL_PRESETS:
        raise MediaError(f"Preset sconosciuto: {preset}. Disponibili: "
                         + ", ".join(SOCIAL_PRESETS), "preset_invalid")
    if fit not in ("cover", "contain"):
        raise MediaError("fit deve essere cover o contain", "fit_invalid")
    fit_requested = fit
    if crop_enabled is False:
        fit = "contain"
    elif crop_enabled is True:
        fit = "cover"
    center_x, center_y = _validate_center(center)
    target = SOCIAL_PRESETS[preset]
    target_w, target_h = target["width"], target["height"]
    source = inspect_image(data)
    src_w, src_h = source["display_width"], source["display_height"]
    if fit == "cover":
        crop = _focal_crop_box(src_w, src_h, target_w / target_h,
                               (center_x, center_y))
        transform = _Transform(crop=crop, resize=(target_w, target_h))
        upscale = max(target_w / (crop[2] - crop[0]),
                      target_h / (crop[3] - crop[1]))
    else:
        scale = min(target_w / src_w, target_h / src_h)
        fitted = (max(1, round(src_w * scale)),
                  max(1, round(src_h * scale)))
        transform = _Transform(resize=fitted, canvas=(target_w, target_h),
                               background=_validate_background(background))
        upscale = scale
    transform.quality = _validate_quality(quality)
    transform.output_format = _validate_format(output_format)
    result = _run_transform(data, transform, "social_export", backend,
                            _source=source)
    crop_box = result.info.get("crop_box")
    result.info.update({
        "center_requested": [center_x, center_y],
        "center_applied": (
            [round((crop_box[0] + crop_box[2]) / 2 / src_w, 6),
             round((crop_box[1] + crop_box[3]) / 2 / src_h, 6)]
            if crop_box else [0.5, 0.5]),
        "center_applied_source_pixels": (
            [round((crop_box[0] + crop_box[2]) / 2, 2),
             round((crop_box[1] + crop_box[3]) / 2, 2)]
            if crop_box else [round(src_w / 2, 2), round(src_h / 2, 2)]),
        "center_applied_output_pixels": [round(target_w / 2, 2),
                                         round(target_h / 2, 2)],
        "coordinate_space": {
            "source_pixels": [src_w, src_h],
            "output_pixels": [target_w, target_h]},
        "preset": preset, "preset_label": target["label"], "fit": fit,
        "fit_requested": fit_requested,
        "crop_enabled": fit == "cover",
        "crop_applied": fit == "cover",
        "upscale_factor": round(upscale, 3),
        "upscaled": upscale > 1.0,
    })
    return result


# --- Destinazione export: preview pre-dichiarata, anti-overwrite --------------

#: Nomi riservati Windows (anche con estensione): CON.jpg è la console.
_WINDOWS_RESERVED_NAMES = frozenset(
    {"con", "prn", "aux", "nul", "clock$"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
    | {"com\u00b9", "com\u00b2", "com\u00b3",
       "lpt\u00b9", "lpt\u00b2", "lpt\u00b3"})


def _sanitize_export_filename(filename: str, preset: str,
                              output_format: str) -> str:
    extension = ".png" if output_format == "png" else ".jpg"
    raw = Path(str(filename or "")).name.strip()
    stem = Path(raw).stem if raw else f"muse-control-{preset}"
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip(".-_ ") or \
        f"muse-control-{preset}"
    # Windows tronca punti/spazi finali per componente: via, o il nome
    # dichiarato non sarebbe quello scritto. Nomi riservati prefissati.
    stem = stem.rstrip(". ") or f"muse-control-{preset}"
    if stem.split(".")[0].lower() in _WINDOWS_RESERVED_NAMES:
        stem = f"export-{stem}"
    return stem[:80].rstrip(". ") + extension


def plan_export_destination(destination_dir: str | Path, filename: str, *,
                            content_sha256: str = "",
                            now: datetime | None = None) -> dict[str, Any]:
    """Calcola il percorso finale univoco SENZA scrivere nulla.

    Se il nome richiesto esiste già, il percorso dichiarato diventa
    ``nome-YYYYMMDD-HHMMSS-<hash8>.ext`` (poi ``-2``, ``-3``...): la
    destinazione è nota prima di scrivere e non sovrascrive mai.
    """
    if not str(destination_dir).strip():
        raise MediaError("Cartella di destinazione mancante",
                         "destination_invalid")
    # Sempre assoluto nella preview: un percorso relativo rigenerato
    # a ogni anteprima non è una destinazione dichiarata. Relativo =
    # rispetto alla cwd del server, dichiarata in destination_base.
    raw_folder = Path(destination_dir).expanduser()
    folder = raw_folder if raw_folder.is_absolute() else \
        (Path.cwd() / raw_folder)
    folder = folder.resolve()
    name = _sanitize_export_filename(filename, "export",
                                     "png" if filename.lower().endswith(
                                         ".png") else "jpeg")
    candidate = folder / name
    renamed = False
    # lexists, non exists: un symlink rotto occupa comunque il nome e
    # open("xb")/link fallirebbero su un percorso dichiarato libero.
    if os.path.lexists(candidate):
        stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
        suffix = f"-{stamp}"
        if content_sha256:
            suffix += f"-{content_sha256[:8]}"
        candidate = folder / f"{Path(name).stem}{suffix}{Path(name).suffix}"
        counter = 2
        while os.path.lexists(candidate):
            candidate = folder / (f"{Path(name).stem}{suffix}-{counter}"
                                  f"{Path(name).suffix}")
            counter += 1
        renamed = True
    return {
        "destination_dir": str(folder),
        "destination_dir_absolute": str(folder),
        "destination_is_absolute": True,
        "destination_base": (None if raw_folder.is_absolute()
                             else str(Path.cwd())),
        "destination_dir_exists": folder.is_dir(),
        "would_create_directory": not folder.is_dir(),
        "requested_filename": name,
        "destination_filename": candidate.name,
        "destination_path": str(candidate),
        "destination_exists": os.path.lexists(candidate),
        "would_overwrite": False,
        "renamed_due_to_existing": renamed,
    }


def _export_preview_token(info: dict[str, Any],
                          plan: dict[str, Any]) -> str:
    """Hash che congela preview: destinazione + contenuto output.

    Qualsiasi cambio di destinazione, preset, dimensioni o byte
    prodotti tra preview e salvataggio cambia il token: il salvataggio
    con token vecchio viene rifiutato senza scrivere e senza
    rinominare in silenzio su un altro percorso.
    """
    source = info.get("source") if isinstance(
        info.get("source"), dict) else {}
    frozen = {
        "destination_path": plan.get("destination_path"),
        "destination_dir": plan.get("destination_dir"),
        "destination_filename": plan.get("destination_filename"),
        "requested_filename": plan.get("requested_filename"),
        "preset": info.get("preset"),
        "format": info.get("format"),
        "fit": info.get("fit"),
        "width": info.get("width"), "height": info.get("height"),
        "output_sha256": info.get("sha256"),
        "source_sha256": source.get("sha256"),
        "output_bytes": info.get("output_bytes"),
    }
    payload = json.dumps(frozen, sort_keys=True,
                         separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def social_export_preview(data: bytes, destination_dir: str | Path, *,
                          preset: str = "instagram_portrait",
                          filename: str = "", fit: str = "cover",
                          center: Sequence[float] = (0.5, 0.5),
                          background: str = "#000000", quality: int = 90,
                          output_format: str = "jpeg",
                          backend: str = "auto",
                          crop_enabled: bool | None = None) -> MediaResult:
    """Dry-run dell'export social: trasforma in memoria, NON scrive.

    Dichiara prima della scrittura: percorso finale univoco
    (``destination_path``), ``would_overwrite=False``, eventuale rinomina
    anti-overwrite, dimensioni/preset/crop/hash dell'output. Il risultato
    non contiene byte (``data == b""``): è un'anteprima, non il file.
    """
    result = social_export(
        data, preset=preset, fit=fit, center=center,
        background=background, quality=quality,
        output_format=output_format, backend=backend,
        crop_enabled=crop_enabled)
    fmt = _validate_format(output_format)
    name = _sanitize_export_filename(filename, preset, fmt)
    plan = plan_export_destination(
        destination_dir, name, content_sha256=result.info["sha256"])
    info = dict(result.info)
    info.update(plan)
    info.update({
        "action": "social_export_preview",
        "dry_run": True, "preview": True, "written": False,
        "output_bytes": len(result.data),
        "destination_frozen": True,
        "frozen_destination_path": plan["destination_path"],
        "expected_output_sha256": result.info["sha256"],
    })
    token = _export_preview_token(info, plan)
    info["preview_token"] = token
    info["preview_token_sha256"] = token
    return MediaResult(data=b"", info=info)


def social_export_to_file(data: bytes, destination_dir: str | Path, *,
                          preset: str = "instagram_portrait",
                          filename: str = "", fit: str = "cover",
                          center: Sequence[float] = (0.5, 0.5),
                          background: str = "#000000", quality: int = 90,
                          output_format: str = "jpeg",
                          backend: str = "auto",
                          crop_enabled: bool | None = None,
                          dry_run: bool = False,
                          planned_destination: str = "",
                          preview_token: str = "",
                          expected_output_sha256: str = "",
                          freeze_destination: bool | None = None
                          ) -> MediaResult:
    """Export social su file, mai in sovrascrittura.

    Il percorso finale è calcolato (e dichiarato in ``info``) prima di
    scrivere. v48: con ``planned_destination`` (o ``preview_token``,
    o ``freeze_destination=True``) la destinazione e' CONGELATA: se
    nel frattempo e' occupata o il contenuto prodotto non corrisponde
    al token/sha della preview, errore ``destination_changed`` /
    ``preview_token_mismatch`` senza scrivere e senza rinominare in
    silenzio su un altro percorso; serve una nuova preview. Senza
    congelamento resta la rinomina anti-overwrite dichiarata.
    ``dry_run=True`` equivale a ``social_export_preview``.
    """
    if dry_run:
        return social_export_preview(
            data, destination_dir, preset=preset, filename=filename,
            fit=fit, center=center, background=background,
            quality=quality, output_format=output_format, backend=backend,
            crop_enabled=crop_enabled)
    result = social_export(
        data, preset=preset, fit=fit, center=center,
        background=background, quality=quality,
        output_format=output_format, backend=backend,
        crop_enabled=crop_enabled)
    fmt = _validate_format(output_format)
    name = _sanitize_export_filename(filename, preset, fmt)
    raw_folder = Path(destination_dir).expanduser()
    folder = (raw_folder if raw_folder.is_absolute()
              else Path.cwd() / raw_folder).resolve()
    frozen = bool(planned_destination or preview_token
                  or freeze_destination)
    if preview_token and not planned_destination:
        raise MediaError(
            "preview_token senza planned_destination: destinazione "
            "congelata non verificabile, rifai la preview",
            "preview_token_mismatch", 409,
            details={"written": False, "requires_new_preview": True})
    if planned_destination:
        planned = Path(planned_destination).expanduser()
        if not planned.is_absolute():
            planned = (Path.cwd() / planned)
        planned = planned.resolve()
        if planned.parent != folder or planned.suffix.lower() not in (
                ".jpg", ".jpeg", ".png"):
            raise MediaError(
                "planned_destination fuori dalla cartella di destinazione",
                "destination_invalid")
        # Piano congelato sulla destinazione dichiarata in preview:
        # mai ricalcolato/rinominato se nel frattempo e' occupata.
        plan = plan_export_destination(
            folder, name, content_sha256=result.info["sha256"])
        plan.update({
            "destination_filename": planned.name,
            "destination_path": str(planned),
            "destination_exists": os.path.lexists(planned),
            "renamed_due_to_existing": planned.name != name,
        })
    else:
        plan = plan_export_destination(
            folder, name, content_sha256=result.info["sha256"])
    if expected_output_sha256 and \
            str(expected_output_sha256).strip().lower() != \
            result.info["sha256"]:
        raise MediaError(
            "Contenuto export cambiato rispetto alla preview "
            f"(sha atteso {expected_output_sha256}, prodotto "
            f"{result.info['sha256']}): niente scritto, rifai la preview",
            "preview_token_mismatch", 409,
            details={"written": False, "requires_new_preview": True,
                     "destination_path": plan["destination_path"],
                     "expected_output_sha256":
                         str(expected_output_sha256).strip().lower(),
                     "actual_output_sha256": result.info["sha256"]})
    if preview_token:
        check_info = dict(result.info)
        check_info["output_bytes"] = len(result.data)
        actual_token = _export_preview_token(check_info, plan)
        if str(preview_token).strip().lower() != actual_token:
            raise MediaError(
                "Preview export non piu' valida: destinazione o "
                "contenuto cambiati rispetto al preview_token, "
                "niente scritto e nessuna rinomina; rifai la preview",
                "preview_token_mismatch", 409,
                details={"written": False,
                         "requires_new_preview": True,
                         "destination_path": plan["destination_path"],
                         "actual_preview_token": actual_token})
    if frozen and os.path.lexists(plan["destination_path"]):
        raise MediaError(
            "Destinazione export congelata gia' occupata: "
            f"{plan['destination_path']} (niente scritto, nessuna "
            "rinomina silenziosa; rifai la preview)",
            "destination_changed", 409,
            details={"written": False, "requires_new_preview": True,
                     "destination_path": plan["destination_path"],
                     "destination_frozen": True})
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise MediaError(f"Cartella di destinazione non creabile "
                         f"{folder}: {exc}", "export_write_failed",
                         500) from exc
    # Scrittura su temporaneo nella stessa cartella + link atomico al
    # nome finale: os.link fallisce se il nome è occupato (anche da un
    # symlink rotto) su ogni piattaforma, a differenza di rename che su
    # POSIX sovrascriverebbe. Race con destinazione congelata: errore
    # destination_changed, mai rinomina; senza congelamento: rinomina
    # anti-overwrite dichiarata in info.
    def _race_occupied(target: Path) -> dict[str, Any]:
        if frozen:
            raise MediaError(
                "Destinazione export congelata occupata in race: "
                f"{target} (niente scritto su altro percorso; "
                "rifai la preview)",
                "destination_changed", 409,
                details={"written": False,
                         "requires_new_preview": True,
                         "destination_path": str(target),
                         "destination_frozen": True})
        renamed_plan = plan_export_destination(
            folder, target.name,
            content_sha256=result.info["sha256"])
        renamed_plan["renamed_due_to_existing"] = True
        return renamed_plan

    while True:
        target = Path(plan["destination_path"])
        temporary = folder / f".muse-control-export-{os.getpid()}-" \
            f"{uuid.uuid4().hex}.tmp"
        try:
            with open(temporary, "xb") as handle:
                handle.write(result.data)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(temporary, target)
            except FileExistsError:
                plan = _race_occupied(target)
                continue
            except OSError:
                # Filesystem senza hard link: ripiego su creazione
                # esclusiva diretta (stessa garanzia anti-overwrite).
                try:
                    with open(target, "xb") as handle:
                        handle.write(result.data)
                except FileExistsError:
                    plan = _race_occupied(target)
                    continue
            break
        except OSError as exc:
            raise MediaError(f"Scrittura export non riuscita in "
                             f"{target}: {exc}", "export_write_failed",
                             500) from exc
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
    info = dict(result.info)
    info.update(plan)
    info.update({
        "action": "social_export",
        "dry_run": False, "preview": False, "written": True,
        "destination_path": str(target),
        "destination_filename": target.name,
        "destination_exists": True,
        "would_overwrite": False,
        "output_bytes": len(result.data),
        "destination_frozen": frozen,
        "frozen_destination_path": str(target) if frozen else None,
        "expected_output_sha256": result.info["sha256"],
        "preview_token_verified": bool(preview_token),
    })
    token = _export_preview_token(info, {
        **plan, "destination_path": str(target),
        "destination_filename": target.name})
    info["preview_token"] = token
    info["preview_token_sha256"] = token
    return MediaResult(data=result.data, info=info)


def _validate_format(output_format: str) -> str:
    if not isinstance(output_format, str):
        raise MediaError("Formato output: jpeg o png", "format_invalid")
    fmt = output_format.strip().lower().replace("jpg", "jpeg")
    if fmt not in ("jpeg", "png"):
        raise MediaError("Formato output: jpeg o png", "format_invalid")
    return fmt


def media_action(payload: dict[str, Any], data: bytes = b"") -> MediaResult:
    """Dispatcher strutturato per il coordinatore: un dict, un'azione.

    Azioni immagine: ``inspect``, ``export_info``, ``crop`` (box,
    ``crop_enabled``), ``zoom`` (center, factor), ``resize``,
    ``thumbnail``, ``social_export`` (preset, fit, ``crop_enabled``;
    con ``destination_dir`` scrive anti-overwrite, con ``dry_run``/
    ``preview`` dichiara la destinazione senza scrivere) e
    ``social_export_preview``. Senza immagine: ``capabilities``,
    ``audio_level``. I parametri sconosciuti vengono ignorati; quelli
    obbligatori mancanti danno errore con codice stabile.
    """
    if not isinstance(payload, dict):
        raise MediaError("Payload azione non valido", "action_invalid")
    action = str(payload.get("action", "")).strip().lower()
    try:
        common = {"quality": _validate_quality(payload.get("quality", 88)),
                  "backend": str(payload.get("backend", "auto"))}
    except MediaError:
        raise
    except (TypeError, ValueError) as exc:
        raise MediaError(f"Parametri azione non validi: {exc}",
                         "action_invalid") from exc
    if action == "capabilities":
        return MediaResult(info={"action": action, **media_capabilities()})
    if action == "audio_level":
        return MediaResult(info={"action": action, **audio_level(
            timeout=_finite_float(payload.get("timeout", 15.0),
                                  "action_invalid", "timeout"))})
    if action == "inspect":
        return MediaResult(info={"action": action,
                                 **inspect_image(data,
                                                 str(payload.get(
                                                     "filename", "")))})
    if action == "export_info":
        return MediaResult(info={"action": action,
                                 **export_info(data,
                                               str(payload.get(
                                                   "filename", "")))})
    if action == "crop":
        if payload.get("crop_enabled") is False:
            # Toggle crop spento: nessun ritaglio, stato dichiarato.
            source = inspect_image(data)
            return MediaResult(data=data, info={
                "action": "crop", "backend": "none",
                "format": source["format"],
                "width": source["display_width"],
                "height": source["display_height"],
                "crop_enabled": False, "crop_applied": False,
                "crop_box": None, "written": False,
                "destination_path": None,
                "sha256": source["sha256"],
            })
        if "box" not in payload:
            raise MediaError("crop richiede box [x0,y0,x1,y1]",
                             "box_invalid")
        return crop_jpeg(
            data, payload["box"],
            box_mode=str(payload.get("box_mode", "normalized")),
            output_format=str(payload.get("output_format", "jpeg")),
            max_width=payload.get("max_width"),
            prefer_lossless=bool(payload.get("prefer_lossless", False)),
            **common)
    if action == "zoom":
        return zoom_jpeg(
            data, center=payload.get("center", (0.5, 0.5)),
            factor=payload.get("factor", 2.0),
            output_size=payload.get("output_size"),
            output_format=str(payload.get("output_format", "jpeg")),
            **common)
    if action == "resize":
        return resize_image(
            data, width=payload.get("width"), height=payload.get("height"),
            max_dimension=payload.get("max_dimension"),
            allow_upscale=bool(payload.get("allow_upscale", False)),
            output_format=str(payload.get("output_format", "jpeg")),
            **common)
    if action == "thumbnail":
        return thumbnail(data,
                         max_dimension=payload.get("max_dimension", 480),
                         quality=common["quality"],
                         backend=common["backend"])
    if action in ("social_export", "social", "social_export_preview"):
        social_kwargs = {
            "preset": str(payload.get("preset", "instagram_portrait")),
            "fit": str(payload.get("fit", "cover")),
            "center": payload.get("center", (0.5, 0.5)),
            "background": str(payload.get("background", "#000000")),
            "output_format": str(payload.get("output_format", "jpeg")),
            "crop_enabled": payload.get("crop_enabled"),
            **{**common,
               "quality": _validate_quality(payload.get("quality", 90))},
        }
        destination_dir = payload.get("destination_dir") or \
            payload.get("destination") or ""
        dry_run = bool(payload.get("dry_run") or payload.get("preview")
                       or action == "social_export_preview")
        if dry_run:
            if not destination_dir:
                raise MediaError(
                    "preview export richiede destination_dir per "
                    "pre-dichiarare il percorso finale",
                    "destination_invalid")
            return social_export_preview(
                data, str(destination_dir),
                filename=str(payload.get("filename", "")), **social_kwargs)
        if destination_dir:
            return social_export_to_file(
                data, str(destination_dir),
                filename=str(payload.get("filename", "")),
                planned_destination=str(
                    payload.get("planned_destination", "")),
                preview_token=str(payload.get("preview_token", "")),
                expected_output_sha256=str(
                    payload.get("expected_output_sha256", "")),
                freeze_destination=payload.get("freeze_destination")
                    if isinstance(payload.get("freeze_destination"),
                                  bool) else None,
                **social_kwargs)
        return social_export(data, **social_kwargs)
    raise MediaError(f"Azione media sconosciuta: {action or '(vuota)'}",
                     "action_invalid")


# --- Indicatore audio Windows (WASAPI reale, mai valori inventati) -------------

#: Scala dichiarata del meter: peak lineare 0..1 (0 = silenzio,
#: 1 = fondo scala), con percentuali e dBFS derivati. La pagina non
#: deve indovinare se 0.42 è percento, dB o frazione.
AUDIO_SCALE: dict[str, Any] = {
    "peak_min": 0.0, "peak_max": 1.0,
    "peak_unit": "linear_fraction_full_scale",
    "level_percent_min": 0.0, "level_percent_max": 100.0,
    "dbfs_formula": "20*log10(peak); peak=0 -> dbfs null (silenzio)",
    "volume_scalar_min": 0.0, "volume_scalar_max": 1.0,
}

# DEVICE_STATE_* è una bitmask: i valori si combinano (es. 9 = attivo +
# scollegato), una mappa per valore esatto li perdeva.
_DEVICE_STATE_BITS = ((1, "attivo"), (2, "disabilitato"),
                      (4, "non presente"), (8, "scollegato"))


def _device_state_flags(state: int | None) -> list[str]:
    if state is None:
        return []
    flags = [label for bit, label in _DEVICE_STATE_BITS if state & bit]
    known = 0
    for bit, _label in _DEVICE_STATE_BITS:
        known |= bit
    if state & ~known:
        flags.append(f"bit sconosciuti 0x{state & ~known:X}")
    if state == 0:
        flags.append("nessun flag")
    return flags


def _audio_schema_base() -> dict[str, Any]:
    """Stesso schema audio in successo e fallimento: scala e
    dispositivo sempre presenti (None se sconosciuti, mai assenti)."""
    return {
        "supported": platform.system() == "Windows",
        "available": False, "peak": None, "level_percent": None,
        "peak_dbfs": None, "muted": None, "volume_scalar": None,
        "volume_percent": None, "channels": None, "channel_peaks": None,
        "hardware_support_mask": None,
        "source": None, "device_name": None, "device_id": None,
        "device_state": None, "device_state_label": None,
        "device": {"name": None, "id": None, "state": None,
                   "state_label": None},
        "scale": dict(AUDIO_SCALE),
        "peak_scale": "0..1 lineare (1 = fondo scala)",
        "measured_at": None, "measured_duration_ms": None,
        "sample_count": None, "sample_interval_ms": None,
        "sample_window_ms": None,
        "powershell": None, "powershell_kind": None,
        "device_state_flags": [],
        "metadata_error": None, "metadata_error_text": None,
        "metadata_ok": None, "metadata_errors": [],
        "metadata_warnings": [], "metadata_missing": [],
        "metadata_missing_optional": [],
        "stale": False,
        "error_code": None, "reason": None,
    }


#: Metadati WASAPI richiesti per metadata_ok=True. device_id e
#: channel_peaks sono opzionali: se mancano sono warning nominati,
#: non un metadata_ok=False muto (audit v48: Altoparlanti Razer,
#: channels=3, volume=96, peak valido, metadata_ok=False, reason="").
_AUDIO_METADATA_REQUIRED = ("device_name", "channels",
                            "volume_scalar", "muted", "device_state")
_AUDIO_METADATA_OPTIONAL = ("device_id", "channel_peaks")


def _audio_metadata_assessment(fields: dict[str, Any],
                               helper_errors: Any = (),
                               helper_warnings: Any = ()
                               ) -> dict[str, Any]:
    """metadata_ok ricalcolato dai campi validati, mai fidato dal bool
    dell'helper: ok solo se tutti i richiesti sono presenti e nessun
    errore nominato; ogni mancanza ha un nome in errors/warnings."""
    def _missing(key: str) -> bool:
        value = fields.get(key)
        if value is None:
            return True
        if key == "device_name":
            return not (isinstance(value, str) and value.strip())
        if key == "channel_peaks":
            return not (isinstance(value, list) and value)
        return False

    missing = [key for key in _AUDIO_METADATA_REQUIRED if _missing(key)]
    missing_optional = [key for key in _AUDIO_METADATA_OPTIONAL
                        if _missing(key)]
    warnings = [str(w).strip() for w in (helper_warnings or ())
                if isinstance(w, str) and w.strip()]
    errors: list[str] = []
    for raw_error in (helper_errors or ()):
        if not isinstance(raw_error, str) or not raw_error.strip():
            continue
        error = raw_error.strip()
        lowered = error.lower()
        # Un errore su un campo opzionale non rende metadata_ok=False
        # se i richiesti sono validi: degrada a warning nominato.
        # Include la forma legacy v49 ("channels: exception: access
        # violation writing 0x...3" con channels gia' valido): era la
        # sotto-chiamata opzionale GetChannelsPeakValues a esplodere,
        # etichettata col campo richiesto. Se channels manca davvero
        # resta errore (e "channels" sta in missing).
        optional_prefix = next(
            (key for key in (*_AUDIO_METADATA_OPTIONAL,
                             "hardware_support")
             if lowered.startswith(key + ":")), None)
        legacy_channel_peaks_av = (
            lowered.startswith("channels:")
            and "channels" not in missing
            and ("access violation" in lowered
                 or "getchannelspeakvalues" in lowered))
        if optional_prefix or legacy_channel_peaks_av:
            if legacy_channel_peaks_av:
                error = ("channel_peaks: " + error.split(":", 1)[1].strip()
                         + " (opzionale, channels valido)")
            if error not in warnings:
                warnings.append(error)
        else:
            errors.append(error)
    for key in missing:
        if not any(key in error for error in errors):
            errors.append(f"metadata mancante: {key}")
    for key in missing_optional:
        if not any(key in warning for warning in warnings):
            warnings.append(f"metadata opzionale mancante: {key}")
    return {
        "metadata_ok": not errors and not missing,
        "metadata_errors": errors,
        "metadata_warnings": warnings,
        "metadata_missing": missing,
        "metadata_missing_optional": missing_optional,
    }


_AUDIO_CSHARP = r"""
using System;
using System.Runtime.InteropServices;
using System.Globalization;
using System.Threading;

[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
public class MMDeviceEnumeratorComObject { }

[ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IMMDeviceEnumerator {
    [PreserveSig] int EnumAudioEndpoints(int dataFlow, int stateMask, out IntPtr devices);
    [PreserveSig] int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice device);
    [PreserveSig] int GetDevice([MarshalAs(UnmanagedType.LPWStr)] string id, out IMMDevice device);
    [PreserveSig] int RegisterEndpointNotificationCallback(IntPtr client);
    [PreserveSig] int UnregisterEndpointNotificationCallback(IntPtr client);
}

[ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IMMDevice {
    [PreserveSig] int Activate(ref Guid iid, int clsCtx, IntPtr activationParams,
        [MarshalAs(UnmanagedType.IUnknown)] out object iface);
    [PreserveSig] int OpenPropertyStore(int access, out IntPtr properties);
    [PreserveSig] int GetId([MarshalAs(UnmanagedType.LPWStr)] out string id);
    [PreserveSig] int GetState(out int state);
}

[ComImport, Guid("C02216F6-8C67-4B5B-9D00-D008E73E0064"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IAudioMeterInformation {
    // Ordine vtable endpointvolume.h dopo IUnknown (3,4,5,6):
    // GetPeakValue, GetMeteringChannelCount, GetChannelsPeakValues,
    // QueryHardwareSupport. Non esiste GetChannelCount qui (e' di
    // IAudioEndpointVolume): dichiararlo a indice 6 chiamava
    // QueryHardwareSupport e la maschera hardware (es. 3) veniva
    // letta come numero di canali; GetChannelsPeakValues a indice 4
    // chiamava GetMeteringChannelCount(UINT*), che scriveva il
    // conteggio all'indirizzo 0x3 (AccessViolation audit v49).
    [PreserveSig] int GetPeakValue(out float peak);
    [PreserveSig] int GetMeteringChannelCount(out int channelCount);
    [PreserveSig] int GetChannelsPeakValues(int channelCount, IntPtr peakValues);
    [PreserveSig] int QueryHardwareSupport(out int mask);
}

[ComImport, Guid("5CDF2C82-841E-4546-9722-0CF74078229A"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IAudioEndpointVolume {
    [PreserveSig] int RegisterControlChangeNotify(IntPtr notify);
    [PreserveSig] int UnregisterControlChangeNotify(IntPtr notify);
    [PreserveSig] int GetChannelCount(out int channelCount);
    [PreserveSig] int SetMasterVolumeLevel(float levelDb, IntPtr eventContext);
    [PreserveSig] int SetMasterVolumeLevelScalar(float level, IntPtr eventContext);
    [PreserveSig] int GetMasterVolumeLevel(out float levelDb);
    [PreserveSig] int GetMasterVolumeLevelScalar(out float level);
    [PreserveSig] int SetChannelVolumeLevel(int channel, float levelDb, IntPtr eventContext);
    [PreserveSig] int SetChannelVolumeLevelScalar(int channel, float level, IntPtr eventContext);
    [PreserveSig] int GetChannelVolumeLevel(int channel, out float levelDb);
    [PreserveSig] int GetChannelVolumeLevelScalar(int channel, out float level);
    [PreserveSig] int SetMute([MarshalAs(UnmanagedType.Bool)] bool mute, IntPtr eventContext);
    [PreserveSig] int GetMute([MarshalAs(UnmanagedType.Bool)] out bool mute);
    [PreserveSig] int GetVolumeStepInfo(out int step, out int stepCount);
    [PreserveSig] int VolumeStepUp(IntPtr eventContext);
    [PreserveSig] int VolumeStepDown(IntPtr eventContext);
    [PreserveSig] int QueryHardwareSupport(out int mask);
    [PreserveSig] int GetVolumeRange(out float minDb, out float maxDb, out float incrementDb);
}

[ComImport, Guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IPropertyStore {
    [PreserveSig] int GetCount(out int count);
    [PreserveSig] int GetAt(int index, out PropertyKey key);
    [PreserveSig] int GetValue(ref PropertyKey key, out PropVariant value);
    [PreserveSig] int SetValue(ref PropertyKey key, ref PropVariant value);
    [PreserveSig] int Commit();
}
[StructLayout(LayoutKind.Sequential)]
public struct PropertyKey {
    public Guid fmtid; public uint pid;
    public PropertyKey(string fmt, uint p) { fmtid = new Guid(fmt); pid = p; }
}
[StructLayout(LayoutKind.Explicit, Size=24)]
public struct PropVariant {
    [FieldOffset(0)] public ushort vt;
    [FieldOffset(8)] public IntPtr pointerValue;
    [FieldOffset(16)] public IntPtr reserved;
}
public static class Ole32 {
    [DllImport("ole32.dll")]
    public static extern int PropVariantClear(ref PropVariant value);
}
public static class MuseControlAudioMeter {
    // Ogni carattere di controllo va escapato: un nome device con tab o
    // 0x01 rendeva il JSON invalido e la lettura "falliva" senza motivo.
    static string JsonEscape(string text) {
        if (text == null) return null;
        var sb = new System.Text.StringBuilder();
        foreach (char c in text) {
            switch (c) {
                case '"': sb.Append("\\\""); break;
                case '\\': sb.Append("\\\\"); break;
                case '\b': sb.Append("\\b"); break;
                case '\f': sb.Append("\\f"); break;
                case '\n': sb.Append("\\n"); break;
                case '\r': sb.Append("\\r"); break;
                case '\t': sb.Append("\\t"); break;
                default:
                    if (c < 0x20)
                        sb.Append("\\u").Append(((int)c).ToString("x4"));
                    else sb.Append(c);
                    break;
            }
        }
        return sb.ToString();
    }
    static string JsonStringOrNull(string text) {
        string escaped = JsonEscape(text);
        return escaped == null ? "null" : "\"" + escaped + "\"";
    }
    static bool Finite(float v) { return !float.IsNaN(v) && !float.IsInfinity(v); }
    static void Release(object comObject) {
        if (comObject == null) return;
        try {
            if (Marshal.IsComObject(comObject))
                Marshal.ReleaseComObject(comObject);
        } catch { }
    }
    // null se qualunque hr secondario fallisce: mai "" spacciato per nome.
    static string FriendlyName(IMMDevice device) {
        IntPtr storePtr = IntPtr.Zero;
        IPropertyStore store = null;
        try {
            // STGM_READ = 0
            if (device.OpenPropertyStore(0, out storePtr) != 0
                    || storePtr == IntPtr.Zero)
                return null;
            store = (IPropertyStore)Marshal.GetObjectForIUnknown(storePtr);
            // PKEY_Device_FriendlyName
            var key = new PropertyKey(
                "a45c254e-df1c-4efd-8020-67d146a850e0", 14);
            PropVariant value;
            if (store.GetValue(ref key, out value) != 0) return null;
            try {
                // VT_LPWSTR = 31
                if (value.vt == 31 && value.pointerValue != IntPtr.Zero)
                    return Marshal.PtrToStringUni(value.pointerValue);
                return null;
            } finally { Ole32.PropVariantClear(ref value); }
        } catch { return null; }
        finally {
            Release(store);
            if (storePtr != IntPtr.Zero) Marshal.Release(storePtr);
        }
    }
    public static string Read() {
        object enumeratorObj = null;
        IMMDevice device = null;
        object meterObj = null;
        object volumeObj = null;
        try {
            enumeratorObj = new MMDeviceEnumeratorComObject();
            var enumerator = (IMMDeviceEnumerator)enumeratorObj;
            int hr = enumerator.GetDefaultAudioEndpoint(0, 0, out device);
            if (hr != 0 || device == null)
                throw new COMException("GetDefaultAudioEndpoint", hr);
            // hr secondari: il campo diventa null, non un default inventato.
            int stateValue;
            int? state = device.GetState(out stateValue) == 0
                ? (int?)stateValue : null;
            string deviceId;
            if (device.GetId(out deviceId) != 0) deviceId = null;
            string deviceName = FriendlyName(device);
            Guid meterIid = typeof(IAudioMeterInformation).GUID;
            hr = device.Activate(ref meterIid, 23, IntPtr.Zero, out meterObj);
            if (hr != 0 || meterObj == null)
                throw new COMException("Activate meter", hr);
            var meter = (IAudioMeterInformation)meterObj;
            int channelsValue;
            int? channels = meter.GetMeteringChannelCount(out channelsValue) == 0
                    && channelsValue > 0 && channelsValue <= 32
                ? (int?)channelsValue : null;
            // Campionamento: il peak istantaneo singolo è quasi sempre 0
            // tra un buffer e l'altro; max su 5 campioni a 10 ms.
            const int sampleCount = 5;
            const int sampleIntervalMs = 10;
            float peak = 0f;
            float[] channelMax = channels.HasValue
                ? new float[channels.Value] : null;
            bool channelPeaksOk = channels.HasValue;
            var watch = System.Diagnostics.Stopwatch.StartNew();
            for (int sample = 0; sample < sampleCount; sample++) {
                if (sample > 0) Thread.Sleep(sampleIntervalMs);
                float samplePeak;
                hr = meter.GetPeakValue(out samplePeak);
                if (hr != 0) throw new COMException("GetPeakValue", hr);
                if (!Finite(samplePeak))
                    throw new InvalidOperationException(
                        "GetPeakValue non finito: " + samplePeak);
                if (samplePeak > peak) peak = samplePeak;
                if (channelPeaksOk) {
                    IntPtr buffer = Marshal.AllocHGlobal(channels.Value * 4);
                    try {
                        if (meter.GetChannelsPeakValues(
                                channels.Value, buffer) != 0) {
                            channelPeaksOk = false;
                        } else {
                            float[] peaks = new float[channels.Value];
                            Marshal.Copy(buffer, peaks, 0, channels.Value);
                            for (int i = 0; i < peaks.Length; i++) {
                                if (!Finite(peaks[i])) {
                                    channelPeaksOk = false; break;
                                }
                                if (peaks[i] > channelMax[i])
                                    channelMax[i] = peaks[i];
                            }
                        }
                    } finally { Marshal.FreeHGlobal(buffer); }
                }
            }
            watch.Stop();
            string channelPeaks = "null";
            if (channelPeaksOk) {
                var parts = new System.Collections.Generic.List<string>();
                foreach (float cp in channelMax)
                    parts.Add(cp.ToString("0.000000",
                        CultureInfo.InvariantCulture));
                channelPeaks = "[" + string.Join(",", parts) + "]";
            }
            Guid volumeIid = typeof(IAudioEndpointVolume).GUID;
            float? scalar = null;
            bool? muted = null;
            if (device.Activate(ref volumeIid, 23, IntPtr.Zero,
                    out volumeObj) == 0 && volumeObj != null) {
                var volume = (IAudioEndpointVolume)volumeObj;
                float scalarValue;
                if (volume.GetMasterVolumeLevelScalar(out scalarValue) == 0
                        && Finite(scalarValue))
                    scalar = scalarValue;
                bool mutedValue;
                if (volume.GetMute(out mutedValue) == 0)
                    muted = mutedValue;
            }
            var inv = CultureInfo.InvariantCulture;
            return "{\"peak\":" + peak.ToString("0.000000", inv)
                + ",\"channels\":" + (channels.HasValue
                    ? channels.Value.ToString(inv) : "null")
                + ",\"channel_peaks\":" + channelPeaks
                + ",\"volume_scalar\":" + (scalar.HasValue
                    ? scalar.Value.ToString("0.000000", inv) : "null")
                + ",\"muted\":" + (muted.HasValue
                    ? (muted.Value ? "true" : "false") : "null")
                + ",\"device_name\":" + JsonStringOrNull(deviceName)
                + ",\"device_id\":" + JsonStringOrNull(deviceId)
                + ",\"device_state\":" + (state.HasValue
                    ? state.Value.ToString(inv) : "null")
                + ",\"sample_count\":" + sampleCount
                + ",\"sample_interval_ms\":" + sampleIntervalMs
                + ",\"sample_window_ms\":" + watch.ElapsedMilliseconds
                + "}";
        } finally {
            Release(volumeObj);
            Release(meterObj);
            Release(device);
            Release(enumeratorObj);
        }
    }
}
"""

# Add-Type -Path <file.cs> compila da solo il sorgente C#: -Language e'
# ammesso solo con -TypeDefinition/-MemberDefinition e insieme a -Path
# Windows PowerShell rifiuta la combinazione (ParameterBindingException).
_AUDIO_SCRIPT = (
    "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; "
    "Add-Type -Path $env:MUSE_CONTROL_AUDIO_CS_FILE; "
    "[MuseControlAudioMeter]::Read()"
)

# WASAPI via ctypes COM diretto in processo dedicato: niente
# marshalling PowerShell/C# (AccessViolation ripetuto in batteria).
# Vtable verificate contro endpointvolume.h/mmdeviceapi.h:
# IMMDeviceEnumerator GetDefaultAudioEndpoint=4, IMMDevice
# Activate=3/OpenPropertyStore=4/GetId=5/GetState=6,
# IAudioMeterInformation GetPeakValue=3/GetMeteringChannelCount=4/
# GetChannelsPeakValues=5/QueryHardwareSupport=6 (NON esiste un
# GetChannelCount su questa interfaccia: e' IAudioEndpointVolume=5;
# gli indici vecchi 4/6 leggevano la maschera hardware come canali
# e scrivevano il conteggio a 0x<mask>, audit v49 AV writing 0x3),
# IAudioEndpointVolume GetMasterVolumeLevelScalar=9/GetMute=15,
# IPropertyStore GetValue=5. Ownership: Release ogni interfaccia
# Activate/CoCreate, CoTaskMemFree per GetId, PropVariantClear
# sempre, buffer picchi di proprieta' ctypes con guard finale.
_AUDIO_CTYPES_SCRIPT = r"""import ctypes, json, math, os, struct, sys, time

# Peak-only di default: gli opzionali (property store, volume,
# channel peaks) stanno in --mode metadata, processo separato il cui
# crash non uccide il peak. Stage su stderr prima di ogni chiamata
# nativa: un AccessViolation dice dove stava. Tipi a larghezza fissa:
# c_long/wintypes cambiano misura fuori Windows e rendevano il layout
# non verificabile in test.
ole32 = ctypes.windll.ole32
HRESULT = ctypes.c_int32

def stage(name):
    os.write(2, ("stage=" + name + "\n").encode())

from muse_win32_types import GUID, PROPERTYKEY  # tipo unico v55

ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
ole32.CoInitializeEx.restype = HRESULT
ole32.CoUninitialize.argtypes = []
ole32.CoUninitialize.restype = None
ole32.CoCreateInstance.argtypes = [ctypes.POINTER(GUID), ctypes.c_void_p,
    ctypes.c_uint32, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
ole32.CoCreateInstance.restype = HRESULT
ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
ole32.CoTaskMemFree.restype = None
ole32.PropVariantClear.argtypes = [ctypes.c_void_p]
ole32.PropVariantClear.restype = HRESULT

def call(ptr, index, argtypes, *args):
    vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p)).contents
    fn_addr = ctypes.cast(vtable, ctypes.POINTER(ctypes.c_void_p))[index]
    proto = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, *argtypes)
    return proto(fn_addr)(ptr, *args)

def release(ptr):
    if ptr:
        try:
            vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p)).contents
            fn_addr = ctypes.cast(vtable, ctypes.POINTER(ctypes.c_void_p))[2]
            ctypes.WINFUNCTYPE(ctypes.c_uint32, ctypes.c_void_p)(fn_addr)(ptr)
        except Exception:
            pass
    return None

def emit(payload):
    # os.write immediato PRIMA del teardown: un AV in Release/
    # CoUninitialize non deve perdere il peak già misurato.
    os.write(1, (json.dumps(payload) + "\n").encode())

def open_device():
    enumerator = ctypes.c_void_p()
    device = ctypes.c_void_p()
    stage("cocreate")
    hr = ole32.CoCreateInstance(
        ctypes.byref(GUID("BCDE0395-E52F-467C-8E3D-C4579291692E")),
        None, 23,
        ctypes.byref(GUID("A95664D2-9614-4F35-A746-DE8DB63617E6")),
        ctypes.byref(enumerator))
    if hr != 0 or not enumerator:
        # Out-param non nullo su failure: riferimento da rilasciare.
        release(enumerator)
        raise OSError("CoCreateInstance MMDeviceEnumerator hr=0x%08X" % (hr & 0xFFFFFFFF))
    try:
        stage("get_default")
        hr = call(enumerator, 4,
                  [ctypes.c_int32, ctypes.c_int32, ctypes.POINTER(ctypes.c_void_p)],
                  0, 0, ctypes.byref(device))
        if hr != 0 or not device:
            release(device)
            raise OSError("GetDefaultAudioEndpoint hr=0x%08X" % (hr & 0xFFFFFFFF))
    except BaseException:
        release(enumerator)
        raise
    return enumerator, device

def activate(device, iid, stage_name):
    iface = ctypes.c_void_p()
    stage(stage_name)
    hr = call(device, 3,
              [ctypes.POINTER(GUID), ctypes.c_uint32, ctypes.c_void_p,
               ctypes.POINTER(ctypes.c_void_p)],
              ctypes.byref(GUID(iid)), 23, None, ctypes.byref(iface))
    if hr != 0 or not iface:
        release(iface)
        raise OSError("Activate %s hr=0x%08X" % (iid, hr & 0xFFFFFFFF))
    return iface

def run_peak():
    enumerator = device = meter = None
    try:
        enumerator, device = open_device()
        meter = activate(device, "C02216F6-8C67-4B5B-9D00-D008E73E0064",
                         "activate_meter")
        peak = 0.0
        started = time.monotonic()
        for sample in range(5):
            if sample: time.sleep(0.01)
            value = ctypes.c_float(0)
            stage("get_peak")
            hr = call(meter, 3, [ctypes.POINTER(ctypes.c_float)],
                      ctypes.byref(value))
            if hr != 0:
                raise OSError("GetPeakValue hr=0x%08X" % (hr & 0xFFFFFFFF))
            if not math.isfinite(value.value):
                raise OSError("GetPeakValue non finito: %r" % value.value)
            peak = max(peak, float(value.value))
        emit({"peak": peak, "sample_count": 5, "sample_interval_ms": 10,
              "sample_window_ms": int((time.monotonic() - started) * 1000),
              "backend": "ctypes-com-peak"})
        return 0
    finally:
        stage("release")
        release(meter); release(device); release(enumerator)

def run_metadata():
    enumerator = device = meter = volume = None
    # c_void_p vero, NON None: ctypes.byref(None) solleva TypeError
    # prima ancora della chiamata COM e il metadata moriva sempre
    # (device_name/channels null con peak valido, batteria v32).
    store = ctypes.c_void_p()
    # Ogni sezione e' indipendente: un errore in property store non
    # deve perdere canali/volume gia' leggibili (e viceversa). Gli
    # errori sono dichiarati in metadata_errors, mai ingoiati.
    errors = []
    warnings = []
    try:
        enumerator, device = open_device()
        state_val = None
        try:
            state = ctypes.c_int32(0)
            stage("get_state")
            hr = call(device, 6, [ctypes.POINTER(ctypes.c_int32)],
                      ctypes.byref(state))
            if hr == 0:
                state_val = state.value
            else:
                errors.append("device_state: GetState hr=0x%08X"
                              % (hr & 0xFFFFFFFF))
        except Exception as exc:
            errors.append("device_state: %s" % exc)
        device_id = None
        try:
            id_ptr = ctypes.c_wchar_p()
            stage("get_id")
            hr = call(device, 5, [ctypes.POINTER(ctypes.c_wchar_p)],
                      ctypes.byref(id_ptr))
            if id_ptr:
                # Stringa allocata anche su failure: sempre liberata.
                if hr == 0:
                    device_id = id_ptr.value
                ole32.CoTaskMemFree(ctypes.cast(id_ptr, ctypes.c_void_p))
            if hr != 0 or not device_id:
                # device_id e' opzionale: warning nominato, non un
                # metadata_ok=False senza motivo.
                warnings.append("device_id: GetId hr=0x%08X"
                                % (hr & 0xFFFFFFFF))
        except Exception as exc:
            warnings.append("device_id: %s" % exc)
        device_name = None
        try:
            stage("open_property_store")
            hr = call(device, 4, [ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)],
                      0, ctypes.byref(store))
            if hr != 0 or not store:
                errors.append(
                    "device_name: OpenPropertyStore hr=0x%08X"
                    % (hr & 0xFFFFFFFF))
            else:
                key = PROPERTYKEY(GUID("a45c254e-df1c-4efd-8020-67d146a850e0"), 14)
                variant = ctypes.create_string_buffer(24)
                stage("get_value")
                hr = call(store, 5, [ctypes.POINTER(PROPERTYKEY), ctypes.c_void_p],
                          ctypes.byref(key),
                          ctypes.cast(variant, ctypes.c_void_p))
                if hr == 0:
                    vt = ctypes.cast(variant, ctypes.POINTER(ctypes.c_uint16)).contents.value
                    ptr = ctypes.cast(ctypes.byref(variant, 8),
                                      ctypes.POINTER(ctypes.c_void_p)).contents.value
                    if vt == 31 and ptr:
                        device_name = ctypes.wstring_at(ptr)
                    else:
                        errors.append(
                            "device_name: FriendlyName vt=%d ptr=%s"
                            % (vt, bool(ptr)))
                else:
                    errors.append(
                        "device_name: GetValue FriendlyName hr=0x%08X"
                        % (hr & 0xFFFFFFFF))
                # Clear anche su failure: la variant può contenere
                # un puntatore allocato da liberare comunque.
                stage("propvariant_clear")
                ole32.PropVariantClear(
                    ctypes.cast(variant, ctypes.c_void_p))
        except Exception as exc:
            errors.append("device_name: %s" % exc)
        channels_val = None
        channel_max = None
        hardware_mask = None
        try:
            meter = activate(device, "C02216F6-8C67-4B5B-9D00-D008E73E0064",
                             "activate_meter")
        except Exception as exc:
            errors.append("channels: Activate IAudioMeterInformation "
                          "exception: %s" % exc)
        if meter:
            # Indice 4 = GetMeteringChannelCount(UINT*): e' l'unico
            # conteggio canali del meter. Indice 6 =
            # QueryHardwareSupport(DWORD*): maschera diagnostica
            # (1=volume, 2=mute, 4=meter hardware), mai un conteggio.
            try:
                channels = ctypes.c_uint32(0)
                stage("channel_count")
                hr = call(meter, 4, [ctypes.POINTER(ctypes.c_uint32)],
                          ctypes.byref(channels))
                if hr != 0 or not 0 < channels.value <= 32:
                    errors.append(
                        "channels: GetMeteringChannelCount "
                        "hr=0x%08X valore=%d"
                        % (hr & 0xFFFFFFFF, channels.value))
                else:
                    channels_val = channels.value
            except Exception as exc:
                errors.append("channels: GetMeteringChannelCount "
                              "exception: %s" % exc)
            try:
                mask = ctypes.c_uint32(0)
                stage("query_hardware_support")
                hr = call(meter, 6, [ctypes.POINTER(ctypes.c_uint32)],
                          ctypes.byref(mask))
                if hr == 0:
                    hardware_mask = mask.value
                else:
                    warnings.append(
                        "hardware_support: QueryHardwareSupport "
                        "hr=0x%08X" % (hr & 0xFFFFFFFF))
            except Exception as exc:
                warnings.append("hardware_support: "
                                "QueryHardwareSupport exception: %s"
                                % exc)
            if channels_val is not None:
                # channel_peaks e' opzionale e isolato: qualunque
                # esito (hr, valori non finiti, AccessViolation
                # catturata da ctypes come eccezione) degrada a
                # warning nominato; channels gia' valido resta.
                # Buffer channels+guard con sentinella: il puntatore
                # passato e' cast esplicito a POINTER(c_float) (mai
                # l'array per valore, mai un intero come puntatore);
                # guard alterata = scrittura oltre il dichiarato,
                # picchi scartati.
                try:
                    guard = 4
                    sentinel = 9.87654321
                    buf = (ctypes.c_float * (channels_val + guard))()
                    for i in range(channels_val + guard):
                        buf[i] = -1.0 if i < channels_val else sentinel
                    stage("channel_peaks")
                    hr = call(meter, 5,
                              [ctypes.c_uint32,
                               ctypes.POINTER(ctypes.c_float)],
                              channels_val,
                              ctypes.cast(buf,
                                          ctypes.POINTER(ctypes.c_float)))
                    guard_intact = all(
                        buf[channels_val + i] == ctypes.c_float(
                            sentinel).value
                        for i in range(guard))
                    values = [float(buf[i])
                              for i in range(channels_val)]
                    if hr == 0 and guard_intact and all(
                            math.isfinite(v) and -0.001 <= v <= 1.001
                            for v in values):
                        channel_max = values
                    else:
                        warnings.append(
                            "channel_peaks: GetChannelsPeakValues "
                            "hr=0x%08X guard_intact=%s valori=%r"
                            % (hr & 0xFFFFFFFF, guard_intact, values))
                except Exception as exc:
                    warnings.append(
                        "channel_peaks: GetChannelsPeakValues "
                        "exception: %s" % exc)
        scalar = None; muted = None
        try:
            volume = activate(device, "5CDF2C82-841E-4546-9722-0CF74078229A",
                              "activate_volume")
            fval = ctypes.c_float(0)
            stage("get_scalar")
            hr = call(volume, 9, [ctypes.POINTER(ctypes.c_float)],
                      ctypes.byref(fval))
            if hr == 0 and math.isfinite(fval.value):
                scalar = float(fval.value)
            else:
                errors.append(
                    "volume_scalar: GetMasterVolumeLevelScalar "
                    "hr=0x%08X" % (hr & 0xFFFFFFFF))
            bval = ctypes.c_int32(0)
            stage("get_mute")
            hr = call(volume, 15, [ctypes.POINTER(ctypes.c_int32)],
                      ctypes.byref(bval))
            if hr == 0:
                muted = bool(bval.value)
            else:
                errors.append("muted: GetMute hr=0x%08X"
                              % (hr & 0xFFFFFFFF))
        except Exception as exc:
            errors.append("volume: %s" % exc)
        emit({"channels": channels_val, "channel_peaks": channel_max,
              "hardware_support_mask": hardware_mask,
              "volume_scalar": scalar, "muted": muted,
              "device_name": device_name, "device_id": device_id,
              "device_state": state_val, "backend": "ctypes-com-metadata",
              "metadata_ok": not errors and all(
                  value is not None for value in (
                      device_name, channels_val, scalar, muted,
                      state_val)),
              "metadata_errors": errors,
              "metadata_warnings": warnings})
        return 0
    finally:
        stage("release")
        release(volume); release(meter); release(store)
        release(device); release(enumerator)

def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "peak"
    os.write(2, ("audio_helper mode=%s bits=%d python=%s\n" % (
        mode, struct.calcsize("P") * 8, sys.version.split()[0])).encode())
    stage("coinit")
    hr = ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
    if hr not in (0, 1):  # S_OK / S_FALSE
        raise OSError("CoInitializeEx hr=0x%08X" % (hr & 0xFFFFFFFF))
    try:
        return run_metadata() if mode == "metadata" else run_peak()
    finally:
        stage("couninit")
        ole32.CoUninitialize()

if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print("WASAPI ctypes error: %s: %s" % (type(exc).__name__, exc),
              file=sys.stderr, flush=True)
        sys.exit(1)
"""

# Circuit breaker: un AccessViolation non si ripete a ogni lettura.
_audio_breaker_until = 0.0
_audio_breaker_reason = ""
_AUDIO_BREAKER_SECONDS = 300.0


def _parse_audio_payload(text: str) -> dict[str, Any] | None:
    """Estrae il JSON WASAPI dall'output helper (ultima riga valida)."""
    for line in reversed(text.strip().splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict) and (
                    "peak" in payload or "device_name" in payload):
                return payload
    return None


def _audio_last_stage(stderr: str) -> str | None:
    stages = [line.split("=", 1)[1].strip()
              for line in (stderr or "").splitlines()
              if line.startswith("stage=")]
    return stages[-1] if stages else None


def audio_level(timeout: float = 15.0) -> dict[str, Any]:
    """Livello audio di uscita Windows via WASAPI IAudioMeterInformation.

    Onestà: fuori da Windows o in caso di errore COM restituisce
    ``available=False`` e ``peak=None`` — mai un valore finto.
    Peak-only in processo dedicato con stage diagnostici; metadata
    (nome/volume/canali) in un secondo processo sacrificabile: il
    suo crash non uccide il peak. Niente fallback PowerShell/C#
    automatico: ripeteva la stessa sequenza e mascherava la causa.
    """
    base = _audio_schema_base()
    # Timestamp di INIZIO misura: la compilazione C# dura 1-2 s e
    # l'età del dato deve includerla, non partire da fine lettura.
    started_wall = time.time()
    started_mono = time.monotonic()
    base["measured_at"] = started_wall
    timeout = _finite_float(timeout, "audio_timeout_invalid", "timeout") \
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) \
        else float(timeout)
    if not math.isfinite(timeout):
        timeout = 15.0
    if platform.system() != "Windows":
        base["error_code"] = "audio_unsupported_platform"
        base["reason"] = ("audio WASAPI non disponibile: indicatore "
                          "disponibile solo su Windows (sistema attuale: "
                          f"{platform.system()})")
        return base
    global _audio_breaker_until, _audio_breaker_reason
    if time.monotonic() < _audio_breaker_until:
        base["error_code"] = "audio_wasapi_access_violation"
        base["circuit_breaker"] = True
        base["retry_after_seconds"] = int(
            _audio_breaker_until - time.monotonic())
        base["reason"] = ("audio WASAPI non disponibile: circuit breaker "
                          "dopo AccessViolation, nessuna nuova lettura "
                          f"per {base['retry_after_seconds']} s "
                          f"({_audio_breaker_reason})")
        return base
    completed = None
    backend_used = "ctypes-com-peak"
    metadata_error = None
    meta_errors: list[str] = []
    meta_warnings: list[str] = []
    meta_stage = None
    meta_exit = None
    # Deadline unica peak+metadata: prima ciascun subprocess aveva
    # l'intero timeout e la lettura poteva durare il doppio del
    # dichiarato (AudioMeter.read rinunciava prima, cache vecchia).
    total_budget = max(2.0, min(30.0, timeout))
    deadline = started_mono + total_budget
    try:
        py_file = _temp_script_file(
            "audio-meter-ctypes", _AUDIO_CTYPES_SCRIPT, ".py")
        completed = subprocess.run(
            [sys.executable, str(py_file), "peak"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=max(0.2, deadline - time.monotonic()), check=False,
            env=_child_env())
    except (MediaError, OSError, subprocess.TimeoutExpired):
        completed = None
    payload = (_parse_audio_payload(completed.stdout)
               if completed is not None else None)
    if payload is not None and "peak" in payload:
        # Metadata separata e sacrificabile: crash qui = campi null
        # dichiarati, peak conservato, nessun breaker sul peak.
        remaining = deadline - time.monotonic()
        if remaining <= 0.2:
            metadata_error = {
                "error_code": "audio_metadata_skipped_deadline",
                "stage": None,
                "detail": "deadline audio esaurita dal peak: "
                          "metadata non avviata, peak conservato",
            }
        try:
            if metadata_error is not None:
                raise subprocess.TimeoutExpired(
                    cmd="metadata", timeout=remaining)
            meta = subprocess.run(
                [sys.executable, str(py_file), "metadata"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=max(0.2, remaining), check=False, env=_child_env())
            meta_payload = _parse_audio_payload(meta.stdout)
            meta_stage = _audio_last_stage(meta.stderr)
            meta_exit = meta.returncode
            if meta_payload:
                payload = {**meta_payload, **payload}
                backend_used = "ctypes-com-peak+metadata"
                # Errori/warning nominati dall'helper: il verdetto
                # metadata_ok si ricalcola a fine lettura dai campi
                # validati (richiesti vs opzionali), non dal bool
                # dell'helper ne' dalla sola presenza di un errore
                # su un campo opzionale.
                meta_errors = [str(e) for e in
                               (meta_payload.get("metadata_errors") or [])
                               if isinstance(e, str) and e.strip()]
                meta_warnings = [str(w) for w in
                                 (meta_payload.get(
                                     "metadata_warnings") or [])
                                 if isinstance(w, str) and w.strip()]
                if meta_exit is not None and \
                        (meta_exit & 0xFFFFFFFF) == 0xC0000005:
                    # Payload gia' emesso, AV nel teardown metadata:
                    # warning nominato, i campi validati decidono
                    # metadata_ok (mai un falso incompleto).
                    meta_warnings.append(
                        "metadata_helper: access violation dopo il "
                        f"payload (stage {meta_stage})")
            else:
                metadata_error = {
                    "error_code": "audio_metadata_failed",
                    "stage": meta_stage,
                    "exit_code": meta_exit,
                    "detail": "processo metadata senza payload JSON",
                }
        except (MediaError, OSError, subprocess.TimeoutExpired,
                NameError) as exc:
            if metadata_error is None:
                metadata_error = {"error_code": "audio_metadata_failed",
                                  "stage": None, "detail": str(exc)}
    base["audio_stage"] = (_audio_last_stage(completed.stderr)
                           if completed is not None else None)
    # Provvisorio per i ritorni anticipati (peak fallito): sul
    # percorso riuscito viene ricalcolato dai campi validati sotto.
    base["metadata_error"] = metadata_error
    base["metadata_errors"] = (
        [str(metadata_error.get("detail")
             or metadata_error.get("error_code"))]
        if isinstance(metadata_error, dict) else list(meta_errors))
    base["metadata_warnings"] = list(meta_warnings)
    base["metadata_ok"] = False if metadata_error else None
    # Forma testuale sempre stringa|null: la pagina non deve mai
    # rendere un dict come [object Object].
    base["metadata_error_text"] = (
        "; ".join(str(metadata_error.get(k)) for k in
                  ("error_code", "stage", "detail")
                  if metadata_error.get(k)) or None
        if isinstance(metadata_error, dict) else None)
    base["audio_backend"] = backend_used
    if completed is None:
        base["error_code"] = "audio_wasapi_failed"
        base["reason"] = "audio WASAPI non disponibile: lettura non riuscita"
        return base
    if payload is not None and "peak" in payload and \
            (completed.returncode & 0xFFFFFFFF) == 0xC0000005:
        # Peak emesso prima del teardown, poi AV in Release/CoUninit:
        # misura valida con warning dichiarato, niente breaker.
        base["warning_code"] = "audio_teardown_access_violation"
        base["warning"] = ("AccessViolation nel teardown dopo la "
                           f"misura (stage {base.get('audio_stage')})")
    elif completed.returncode != 0 or payload is None:
        detail = (completed.stderr or completed.stdout).strip()
        lines = [line.strip() for line in detail.splitlines() if line.strip()]
        tail = " | ".join(lines[-3:])[:600]
        exit_code = completed.returncode
        exit_hex = f"0x{exit_code & 0xFFFFFFFF:08X}"
        is_av = (exit_code & 0xFFFFFFFF) == 0xC0000005 or \
            "AccessViolation" in detail
        base["error_code"] = ("audio_wasapi_access_violation" if is_av
                              else "audio_wasapi_failed")
        base["exit_code"] = exit_code
        base["exit_code_hex"] = exit_hex
        base["reason"] = (
            "audio WASAPI non disponibile: "
            + ("violazione di accesso nell'interop COM (AccessViolation) "
               if is_av else "interop COM/endpoint audio fallito ")
            + f"(exit {exit_code} {exit_hex}, "
            + f"stage {base.get('audio_stage') or 'ignoto'})"
            + (f": {tail}" if tail else ""))
        if is_av:
            _audio_breaker_until = time.monotonic() + _AUDIO_BREAKER_SECONDS
            _audio_breaker_reason = base["reason"]
            base["circuit_breaker"] = True
            base["retry_after_seconds"] = int(_AUDIO_BREAKER_SECONDS)
        return base
    raw_peak = payload.get("peak")
    if isinstance(raw_peak, bool) or not isinstance(raw_peak, (int, float)) \
            or not math.isfinite(float(raw_peak)) \
            or not -0.001 <= float(raw_peak) <= 1.001:
        base["error_code"] = "audio_wasapi_invalid_peak"
        base["reason"] = ("audio WASAPI non disponibile: peak non valido "
                          f"dal meter ({raw_peak!r})")
        base["measured_duration_ms"] = int(
            (time.monotonic() - started_mono) * 1000)
        return base
    peak = max(0.0, min(1.0, float(raw_peak)))

    def _unit_or_none(value: Any) -> float | None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        number = float(value)
        if not math.isfinite(number) or not -0.001 <= number <= 1.001:
            return None
        return round(max(0.0, min(1.0, number)), 6)

    volume_scalar = _unit_or_none(payload.get("volume_scalar"))
    # Solo stringhe vere: un dict/lista qui diventava "[object Object]"
    # (o la sua repr) in pagina. Tipo sbagliato = sconosciuto (None).
    def _text_or_none(value: Any) -> str | None:
        return value.strip() or None if isinstance(value, str) else None
    device_name = _text_or_none(payload.get("device_name"))
    device_id = _text_or_none(payload.get("device_id"))
    raw_state = payload.get("device_state")
    device_state = (int(raw_state) if isinstance(raw_state, int)
                    and not isinstance(raw_state, bool) else None)
    state_flags = _device_state_flags(device_state)
    state_label = ", ".join(state_flags) if state_flags else None
    raw_channels = payload.get("channels")
    channels = (raw_channels if isinstance(raw_channels, int)
                and not isinstance(raw_channels, bool)
                and 1 <= raw_channels <= 32 else None)
    raw_peaks = payload.get("channel_peaks")
    if isinstance(raw_peaks, list) and raw_peaks and all(
            _unit_or_none(v) is not None for v in raw_peaks):
        channel_peaks: list[float] | None = [
            _unit_or_none(v) for v in raw_peaks]  # type: ignore[misc]
    else:
        channel_peaks = None
    # Coerenza canali/peaks: mai channels=2 con 1 peak (o viceversa).
    if channel_peaks is not None and channels is None \
            and 1 <= len(channel_peaks) <= 32:
        channels = len(channel_peaks)
    elif channel_peaks is not None and channels is not None \
            and len(channel_peaks) != channels:
        channel_peaks = None

    def _int_or_none(value: Any) -> int | None:
        return (int(value) if isinstance(value, int)
                and not isinstance(value, bool) and value >= 0 else None)
    muted = payload.get("muted")
    muted = muted if isinstance(muted, bool) else None
    raw_mask = payload.get("hardware_support_mask")
    hardware_support_mask = (
        raw_mask if isinstance(raw_mask, int)
        and not isinstance(raw_mask, bool) and 0 <= raw_mask <= 0xFF
        else None)
    base.update({
        "available": True, "peak": round(peak, 6),
        "level_percent": round(peak * 100, 1),
        "peak_dbfs": (round(20 * math.log10(peak), 2)
                      if peak > 0 else None),
        "muted": muted,
        "volume_scalar": volume_scalar,
        "volume_percent": (round(volume_scalar * 100, 1)
                           if volume_scalar is not None else None),
        "channels": channels,
        "channel_peaks": channel_peaks,
        "hardware_support_mask": hardware_support_mask,
        "source": "wasapi-iaudiometerinformation",
        "device_name": device_name, "device_id": device_id,
        "device_state": device_state,
        "device_state_label": state_label,
        "device_state_flags": state_flags,
        "device": {"name": device_name, "id": device_id,
                   "state": device_state, "state_label": state_label,
                   "state_flags": state_flags},
        "sample_count": _int_or_none(payload.get("sample_count")),
        "sample_interval_ms": _int_or_none(
            payload.get("sample_interval_ms")),
        "sample_window_ms": _int_or_none(payload.get("sample_window_ms")),
        "measured_at": started_wall,
        "measured_duration_ms": int(
            (time.monotonic() - started_mono) * 1000),
        "error_code": None, "reason": None,
    })
    assessment = _audio_metadata_assessment(
        {"device_name": device_name, "channels": channels,
         "volume_scalar": volume_scalar, "muted": muted,
         "device_state": device_state, "device_id": device_id,
         "channel_peaks": channel_peaks},
        helper_errors=meta_errors, helper_warnings=meta_warnings)
    base.update(assessment)
    if assessment["metadata_ok"]:
        base["metadata_error"] = None
        base["metadata_error_text"] = None
    else:
        # Mai metadata_ok=False muto: detail nomina ogni errore/
        # campo mancante (prima reason="" e nessun campo nel report).
        detail = "; ".join(assessment["metadata_errors"]) or (
            "metadata mancante: "
            + ", ".join(assessment["metadata_missing"]))
        base["metadata_error"] = {
            "error_code": (metadata_error or {}).get(
                "error_code", "audio_metadata_partial"),
            "stage": (metadata_error or {}).get("stage", meta_stage),
            "exit_code": (metadata_error or {}).get(
                "exit_code", meta_exit),
            "detail": detail,
        }
        base["metadata_error_text"] = (
            f"{base['metadata_error']['error_code']}; {detail}")
    return base


class AudioMeter:
    """Cache sopra ``audio_level`` con stale-while-revalidate.

    La lettura WASAPI (compilazione C# inclusa) non avviene MAI sotto
    lock: ``status()`` e le letture concorrenti non restano bloccate
    per secondi. Con una cache presente si restituisce subito l'ultimo
    valore (dichiarato ``stale`` oltre la finestra) e si aggiorna in
    background, una sola refresh alla volta. Se la refresh fallisce si
    tiene l'ultimo valore buono (last-good) con l'errore dichiarato,
    invece di azzerare il meter. L'età si misura dall'inizio della
    lettura che ha prodotto il valore.
    """

    def __init__(self, min_interval_seconds: float = 0.5,
                 timeout: float = 15.0) -> None:
        self.min_interval = max(0.1, min(10.0, min_interval_seconds))
        self.timeout = timeout
        self._lock = threading.Lock()
        self._cached: dict[str, Any] | None = None
        self._cached_started_at = 0.0  # monotonic, inizio misura
        self._last_good: dict[str, Any] | None = None
        self._last_good_started_at = 0.0
        self._refreshing = False
        self._refresh_done = threading.Event()
        self._refresh_done.set()
        self._last_refresh_error: dict[str, Any] | None = None

    def status(self) -> dict[str, Any]:
        with self._lock:
            cached = self._cached
            started = self._cached_started_at
            refreshing = self._refreshing
            last_error = self._last_refresh_error
            if cached is None:
                return {"available": None, "last_error": None,
                        "status": "da verificare alla prima lettura",
                        "device_name": None, "refreshing": refreshing}
            age = time.monotonic() - started
            available = bool(cached.get("available"))
            return {"available": available,
                    "last_error": (None if available and not last_error
                                   else (last_error or {}).get("reason")
                                   or cached.get("reason")),
                    "error_code": ((last_error or {}).get("error_code")
                                   if last_error
                                   else cached.get("error_code")),
                    "status": ("disponibile" if available
                               else "non disponibile all'ultima lettura"),
                    "device_name": cached.get("device_name"),
                    "refreshing": refreshing,
                    "stale": age > self.min_interval * 4,
                    "age_ms": int(age * 1000)}

    def _refresh(self) -> None:
        """Eseguita fuori lock (thread dedicato o chiamante sincrono)."""
        try:
            self._refresh_inner()
        finally:
            with self._lock:
                self._refreshing = False
                self._refresh_done.set()

    def _refresh_inner(self) -> None:
        started = time.monotonic()
        try:
            fresh = audio_level(timeout=self.timeout)
        except Exception as exc:  # audio_level non dovrebbe sollevare
            fresh = {**_audio_schema_base(), "available": False,
                     "error_code": "audio_wasapi_failed",
                     "reason": f"lettura audio fallita: {exc}",
                     "measured_at": time.time()}
        with self._lock:
            self._refreshing = False
            if fresh.get("available"):
                self._cached = fresh
                self._cached_started_at = started
                self._last_good = fresh
                self._last_good_started_at = started
                self._last_refresh_error = None
            elif self._last_good is not None:
                # Last-good: il meter resta sul valore noto, stale,
                # con l'errore di refresh dichiarato a parte.
                self._cached = self._last_good
                self._cached_started_at = self._last_good_started_at
                self._last_refresh_error = {
                    "error_code": fresh.get("error_code"),
                    "reason": fresh.get("reason")}
            else:
                self._cached = fresh
                self._cached_started_at = started
                self._last_refresh_error = None
            self._refresh_done.set()

    def _start_refresh_locked(self) -> bool:
        if self._refreshing:
            return False
        self._refreshing = True
        self._refresh_done.clear()
        try:
            threading.Thread(target=self._refresh, daemon=True,
                             name="muse-audio-refresh").start()
        except Exception:
            self._refreshing = False
            self._refresh_done.set()
            raise
        return True

    def read(self, force: bool = False) -> dict[str, Any]:
        with self._lock:
            cached = self._cached
            started = self._cached_started_at
            age = time.monotonic() - started if cached is not None else None
            if not force and cached is not None and age is not None \
                    and age < self.min_interval:
                result = dict(cached)
                result["cached"] = True
                result["refreshing"] = self._refreshing
                result["age_ms"] = int(age * 1000)
                result["stale"] = False
                return result
            if not force and cached is not None and age is not None \
                    and age <= self.min_interval * 4:
                # SWR solo entro finestra dura (2 s): oltre, misura
                # sincrona nuova, mai campione di minuti fa.
                self._start_refresh_locked()
                result = dict(cached)
                result["cached"] = True
                result["refreshing"] = True
                result["age_ms"] = int((age or 0) * 1000)
                result["stale"] = (age or 0) > self.min_interval * 4
                if self._last_refresh_error:
                    result["refresh_error"] = dict(self._last_refresh_error)
                return result
            # Prima lettura o force: refresh sincrona ma fuori lock,
            # single-flight con eventuali lettori concorrenti.
            if force and self._refreshing:
                # Force deve produrre una misura nuova: aspetta quella
                # in corso (fuori lock) e poi riprova da capo.
                done = self._refresh_done
                wait_first = True
            else:
                self._start_refresh_locked()
                done = self._refresh_done
                wait_first = False
        done.wait(timeout=max(5.0, self.timeout + 10.0))
        if wait_first:
            return self.read(force=True)
        with self._lock:
            cached = self._cached
            started = self._cached_started_at
            last_error = self._last_refresh_error
        if cached is None:  # pragma: no cover - timeout estremo
            result = {**_audio_schema_base(), "available": False,
                      "error_code": "audio_refresh_timeout",
                      "reason": "lettura audio non completata in tempo"}
            result["cached"] = False
            result["age_ms"] = 0
            result["stale"] = True
            return result
        age = time.monotonic() - started
        result = dict(cached)
        result["cached"] = age >= self.min_interval
        result["refreshing"] = False
        result["age_ms"] = int(age * 1000)
        result["stale"] = bool(last_error) or age > self.min_interval * 4
        if last_error:
            result["refresh_error"] = dict(last_error)
        return result


if __name__ == "__main__":  # pragma: no cover - smoke manuale
    print(json.dumps(media_capabilities(), indent=2))
    print(json.dumps(audio_level(), indent=2))
